"""Stage comparisons stay local, preserve geometry, and restore on failure."""
import asyncio
import base64
from copy import deepcopy
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from tools import profile_stage_cpu as profile


class FakeOBS:
    def __init__(self):
        self.calls, self.outputs = [], []
        self.profile = 'DFYLocal'
        self.settings = {'url': 'http://127.0.0.1:12345/Live2D/stage-landscape.html?local_refresh=kept&render_fps=24',
                         'width': 1920, 'height': 1080, 'fps': 30, 'shutdown': True}
        self.transform = {'positionX': 10, 'positionY': 20, 'rotation': 0, 'scaleX': 1,
                          'scaleY': 1, 'alignment': 5, 'width': 1920, 'height': 1080,
                          'sourceWidth': 1920, 'sourceHeight': 1080, 'boundsType': 'OBS_BOUNDS_NONE'}
        self.screenshot_error = False

    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass

    async def call(self, request, data=None):
        self.calls.append((request, deepcopy(data)))
        if request == 'GetProfileList': return {'currentProfileName': self.profile}
        if request == 'GetOutputList': return {'outputs': self.outputs}
        if request in ('GetStreamStatus', 'GetRecordStatus'): return {'outputActive': False}
        if request == 'GetInputSettings': return {'inputKind': 'browser_source', 'inputSettings': deepcopy(self.settings)}
        if request == 'GetVideoSettings': return {'outputWidth': 1280, 'outputHeight': 720}
        if request == 'GetCurrentProgramScene': return {'currentProgramSceneName': '本地聊天直播'}
        if request == 'GetSceneItemId': return {'sceneItemId': 7}
        if request == 'GetSceneItemTransform': return {'sceneItemTransform': deepcopy(self.transform)}
        if request == 'SetInputSettings':
            if data.get('overlay') is False: self.settings = deepcopy(data['inputSettings'])
            else: self.settings.update(data['inputSettings'])
        elif request == 'SetSceneItemTransform': self.transform.update(data['sceneItemTransform'])
        elif request == 'GetSourceScreenshot':
            if self.screenshot_error: raise RuntimeError('capture failed')
            return {'imageData': 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\nfixture').decode()}
        else: raise AssertionError(request)
        return {}


def prepare(monkeypatch):
    obs = FakeOBS()
    monkeypatch.setattr(profile, 'OBS', lambda: obs)
    monkeypatch.setattr(profile, 'snapshot', lambda: {})
    monkeypatch.setattr(profile, 'memory_snapshot', lambda: {'groups': {}, 'processes': [], 'unreadable_pids': []}, raising=False)
    async def no_wait(_): pass
    monkeypatch.setattr(profile.asyncio, 'sleep', no_wait)
    return obs


def test_texture_abba_preserves_fps_geometry_and_saves_pngs(monkeypatch, tmp_path):
    obs = prepare(monkeypatch)
    original, transform = deepcopy(obs.settings), deepcopy(obs.transform)
    output = tmp_path / 'textures.json'
    asyncio.run(profile.compare(12, 10, output, 'textures'))
    report = json.loads(output.read_text())
    assert [row['mode'] for row in report['runs']] == ['original', '2048', '2048', 'original']
    changes = [data['inputSettings'] for request, data in obs.calls if request == 'SetInputSettings']
    for index, settings in enumerate(changes[:-1]):
        assert set(settings) == {'url'}
        query = parse_qs(urlsplit(settings['url']).query)
        assert query['texture_limit'] == [report['runs'][index]['mode']]
        assert query['render_fps'] == ['24'] and query['local_refresh'] == ['kept']
    assert obs.settings == original and obs.transform == transform
    assert report['restoration'] == {'input_settings': True, 'scene_item_transform': True, 'errors': []}
    for row in report['runs']:
        assert (tmp_path / row['screenshot']).read_bytes().startswith(b'\x89PNG')
        assert row['memory_before']['groups'] == row['memory_after']['groups'] == {}
    assert all(not request.startswith(('Start', 'Stop')) for request, _ in obs.calls)


def test_texture_capture_failure_still_restores_original(monkeypatch, tmp_path):
    obs = prepare(monkeypatch)
    original = deepcopy(obs.settings)
    obs.screenshot_error = True
    output = tmp_path / 'failed.json'
    with pytest.raises(RuntimeError, match='capture failed'):
        asyncio.run(profile.compare(12, 10, output, 'textures'))
    assert obs.settings == original
    assert json.loads(output.read_text())['restoration']['input_settings'] is True


@pytest.mark.parametrize('comparison,modes', [('fps', ['dual30', 'balanced', 'balanced', 'dual30']),
                                             ('resolution', ['source_native', 'output_matched', 'output_matched', 'source_native'])])
def test_existing_comparisons_keep_their_modes_and_restore(monkeypatch, tmp_path, comparison, modes):
    obs = prepare(monkeypatch)
    original, transform = deepcopy(obs.settings), deepcopy(obs.transform)
    output = tmp_path / f'{comparison}.json'
    asyncio.run(profile.compare(12, 5, output, comparison))
    report = json.loads(output.read_text())
    assert [row['mode'] for row in report['runs']] == modes
    changes = [data['inputSettings'] for request, data in obs.calls if request == 'SetInputSettings']
    for index, settings in enumerate(changes[:-1]):
        query = parse_qs(urlsplit(settings['url']).query)
        assert query['local_refresh'] == ['kept'] and 'texture_limit' not in query
        if comparison == 'fps':
            assert query.get('render_fps') == (['30'] if modes[index] == 'dual30' else None)
            assert set(settings) == {'url'}
        else:
            assert query['render_fps'] == ['24']
            assert (settings['width'], settings['height']) == ((1920, 1080) if modes[index] == 'source_native' else (1280, 720))
    assert obs.settings == original and obs.transform == transform
    assert not list(tmp_path.glob('*.png'))


@pytest.mark.parametrize('active', [True, None])
def test_active_or_unknown_output_refuses_source_change(monkeypatch, tmp_path, active):
    obs = prepare(monkeypatch)
    obs.outputs = [{'outputName': 'virtualcam', 'outputActive': active}]
    with pytest.raises(RuntimeError, match='输出'):
        asyncio.run(profile.compare(12, 10, tmp_path / 'blocked.json', 'textures'))
    assert not any(request.startswith('Set') for request, _ in obs.calls)


@pytest.mark.parametrize('name', ['DFYLocal', '伴侣本地采集'])
def test_known_local_profiles_are_accepted(name):
    obs = FakeOBS()
    obs.profile = name
    asyncio.run(profile.require_idle(obs))


def test_unknown_profile_is_rejected_before_reading_outputs():
    obs = FakeOBS()
    obs.profile = 'unrelated'
    with pytest.raises(RuntimeError, match='本地配置'):
        asyncio.run(profile.require_idle(obs))
    assert [request for request, _ in obs.calls] == ['GetProfileList']


def test_memory_groups_distinguish_cef_gpu_from_renderer_without_command_data(monkeypatch, tmp_path):
    entries = {(101, '1'): ('obs', 0), (102, '2'): ('obs-browser-pag', 0),
               (103, '3'): ('obs-browser-pag', 0), (104, '4'): ('obs-browser-pag', 0)}
    monkeypatch.setattr(profile, 'snapshot', lambda: entries)
    for pid, role, rss, pss in [(101, '', 100, 80), (102, 'renderer', 600, 500),
                               (103, 'gpu-process', 700, 300)]:
        folder = tmp_path / str(pid)
        folder.mkdir()
        (folder / 'cmdline').write_bytes(b'obs-browser-page\0--type=' + role.encode() + b'\0--private=never-report\0')
        (folder / 'smaps_rollup').write_text(f'0000-ffff ---p 0\nRss: {rss} kB\nPss: {pss} kB\nPss_Anon: 5 kB\n')
    measured = profile.memory_snapshot(tmp_path)
    assert measured['groups']['obs']['rss_kib'] == 100
    assert measured['groups']['cef_renderer']['pss_kib'] == 500
    assert measured['groups']['cef_gpu']['pss_kib'] == 300
    assert measured['unreadable_pids'] == [104]
    assert 'never-report' not in json.dumps(measured)


@pytest.mark.parametrize('arguments,role', [
    (b'obs-browser-page --type=renderer --private=never-report\0', 'cef_renderer'),
    (b'obs-browser-page --type=gpu-process --private=never-report\0', 'cef_gpu'),
    (b'obs-browser-page --type=utility --private=never-report\0', 'cef_utility'),
    (b'obs-browser-page --type=renderer --type=renderer\0', 'cef_renderer'),
    (b'obs-browser-page --type=renderer --type=gpu-process\0', 'cef_other'),
    (b'obs-browser-page\0--type=renderer\0--type=unknown\0', 'cef_other'),
    (b'obs-browser-page --private=--type=renderer\0', 'cef_other'),
])
def test_flatpak_flattened_cef_argv_and_conflicting_types(monkeypatch, tmp_path, arguments, role):
    monkeypatch.setattr(profile, 'snapshot', lambda: {(1, '1'): ('obs-browser-pag', 0)})
    folder = tmp_path / '1'
    folder.mkdir()
    (folder / 'cmdline').write_bytes(arguments)
    (folder / 'smaps_rollup').write_text('Rss: 20 kB\nPss: 10 kB\n')
    result = profile.memory_snapshot(tmp_path)
    assert list(result['groups']) == [role]
    assert result['groups'][role]['pss_kib'] == 10
    assert 'never-report' not in json.dumps(result)
