"""Offline validation only: never starts Wine or calls the companion."""
from copy import deepcopy
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.companion_local import client


def fake_main(proc_root, pid=10, *, prefix='/fixture/prefix', image=None,
              display=':7', wayland='wayland-fixture', start=100):
    process = proc_root / str(pid)
    process.mkdir()
    image = image or '/fixture/webcast_mate/13.2.4.542841385/直播伴侣.exe'
    (process / 'cmdline').write_bytes(('z:' + image + '\0--disable-gpu\0').encode())
    environment = {'WINEPREFIX': prefix, 'DISPLAY': display,
                   'XAUTHORITY': '/fixture/auth.current-boot',
                   'WAYLAND_DISPLAY': wayland, 'XDG_RUNTIME_DIR': '/run/user/1000',
                   'OPENAI_API_KEY': 'PROCESS_SECRET_CANARY'}
    (process / 'environ').write_bytes(b'\0'.join(
        key.encode() + b'=' + value.encode() for key, value in environment.items()))
    (process / 'stat').write_text(f'{pid} (fixture) ' + ' '.join(['S'] + ['0'] * 18 + [str(start)]))
    return process


def test_sdk_uses_current_main_display_and_does_not_inherit_secrets(tmp_path, monkeypatch):
    transport = tmp_path / 'pipe_client.exe'
    transport.write_text('not executed')
    runtime = tmp_path / 'runtime.json'
    runtime.write_text(json.dumps({'WINEPREFIX': '/fixture/prefix',
        'WINELOADER': str(transport), 'WINESERVER': str(transport),
        'DISPLAY': '', 'XAUTHORITY': '/stale/auth', 'WAYLAND_DISPLAY': 'stale-wayland',
        'PULSE_SINK': 'dafeiyu_stream'}))
    current = {'DISPLAY': ':7', 'XAUTHORITY': '/fixture/auth.current-boot',
               'WAYLAND_DISPLAY': 'wayland-fixture', 'XDG_RUNTIME_DIR': '/run/user/1000'}
    monkeypatch.setattr(client, 'app_running', lambda _: True)
    monkeypatch.setattr(client, 'display_environment', lambda _: current, raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'ENV_SECRET_CANARY')
    monkeypatch.setenv('HTTPS_PROXY', 'PROXY_SECRET_CANARY')
    monkeypatch.setenv('LD_PRELOAD', 'PRELOAD_CANARY')
    monkeypatch.setattr('sys.argv', ['client.py', '--transport', str(transport), '--runtime-env', str(runtime)])
    monkeypatch.setattr('sys.stdin', SimpleNamespace(buffer=io.BytesIO(b'{"method":"getVideoFormats","args":[]}')))
    seen = []
    def transport_call(*_, **kwargs):
        seen.append(kwargs['env'])
        request = json.loads(kwargs['input'])
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            'type': 'invoke-res', 'channel': request['channel'],
            'callId': request['callId'], 'data': []}).encode())
    monkeypatch.setattr(client.subprocess, 'run', transport_call)
    assert client.main() == 0
    assert {key: seen[0].get(key) for key in current} == current
    assert seen[0]['PULSE_SINK'] == 'dafeiyu_stream'
    assert all(secret not in repr(seen[0]) for secret in
               ('ENV_SECRET_CANARY', 'PROXY_SECRET_CANARY', 'PRELOAD_CANARY'))


def test_display_environment_uses_one_exact_owned_main_only(tmp_path):
    fake_main(tmp_path)
    unrelated = tmp_path / '11'
    unrelated.mkdir()
    (unrelated / 'cmdline').write_bytes(b'')  # Unrelated zombies have no command line.
    (unrelated / 'stat').write_text('unrelated zombie; not a candidate')
    value = client.display_environment('/fixture/prefix', proc_root=tmp_path)
    assert value == {'DISPLAY': ':7', 'XAUTHORITY': '/fixture/auth.current-boot',
                     'WAYLAND_DISPLAY': 'wayland-fixture', 'XDG_RUNTIME_DIR': '/run/user/1000'}
    assert 'PROCESS_SECRET_CANARY' not in repr(value)


def test_sdk_rejects_missing_display_before_starting_wine(tmp_path, monkeypatch):
    transport = tmp_path / 'pipe_client.exe'
    transport.write_text('not executed')
    runtime = tmp_path / 'runtime.json'
    runtime.write_text(json.dumps({'WINEPREFIX': '/fixture/prefix',
        'WINELOADER': str(transport), 'WINESERVER': str(transport)}))
    monkeypatch.setattr(client, 'app_running', lambda _: True)
    def unavailable(_):
        raise ValueError('no unique current display')
    monkeypatch.setattr(client, 'display_environment', unavailable)
    monkeypatch.setattr('sys.argv', ['client.py', '--transport', str(transport), '--runtime-env', str(runtime)])
    monkeypatch.setattr('sys.stdin', SimpleNamespace(buffer=io.BytesIO(b'{"method":"getVideoFormats","args":[]}')))
    def forbidden(*_, **__):
        raise AssertionError('Wine must not start')
    monkeypatch.setattr(client.subprocess, 'run', forbidden)
    with pytest.raises(ValueError, match='no unique current display'):
        client.main()


@pytest.mark.parametrize('case', ['zero', 'multiple', 'wrong_prefix', 'wrong_image',
                                  'child_process', 'bad_display', 'bad_auth', 'no_display'])
def test_display_environment_rejects_missing_ambiguous_or_invalid_main(tmp_path, case):
    if case != 'zero':
        process = fake_main(tmp_path, prefix='/other' if case == 'wrong_prefix' else '/fixture/prefix',
                            image='/fixture/webcast_mate/13.2.4/other.exe' if case == 'wrong_image' else None,
                            display='remote.example:0' if case == 'bad_display' else ':7')
        if case == 'multiple':
            fake_main(tmp_path, pid=11)
        elif case == 'child_process':
            with (process / 'cmdline').open('ab') as stream:
                stream.write(b'--type=renderer\0')
        elif case in ('bad_auth', 'no_display'):
            path = process / 'environ'
            raw = path.read_bytes()
            raw = raw.replace(b'/fixture/auth.current-boot', b'bad\nauth') if case == 'bad_auth' else raw.replace(b'DISPLAY=:7', b'DISPLAY=').replace(b'WAYLAND_DISPLAY=wayland-fixture', b'WAYLAND_DISPLAY=')
            path.write_bytes(raw)
    with pytest.raises(ValueError):
        client.display_environment('/fixture/prefix', proc_root=tmp_path)


def test_display_environment_rejects_wrong_uid_and_pid_reuse(tmp_path, monkeypatch):
    process = fake_main(tmp_path)
    with monkeypatch.context() as patcher:
        patcher.setattr(client.os, 'getuid', lambda: process.stat().st_uid + 1)
        with pytest.raises(ValueError):
            client.display_environment('/fixture/prefix', proc_root=tmp_path)
    original = Path.read_text
    def reused(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path == process / 'stat' and text.endswith('100'):
            path.write_text(text[:-3] + '101')
        return text
    monkeypatch.setattr(Path, 'read_text', reused)
    with pytest.raises(ValueError):
        client.display_environment('/fixture/prefix', proc_root=tmp_path)


def reload_request():
    return {'method': 'updateSource', 'args': [
        'onlineMedia', '5eca679b-ec78-462a-9186-17d2fa119c90',
        {'url': client.UDP, 'hardwareDecode': False, 'bufferSize': 2,
         'timeout': 10, 'activeRestartPlay': False, 'playEndNoDisplay': False,
         'linearAlpha': False, 'ffmpegOptions': '', 'colorRange': 3},
    ]}


def test_fixed_loopback_source_reload_is_accepted_without_changing_the_request():
    request = reload_request()
    before = deepcopy(request)
    assert client.validate(request) == ('updateSource', request['args'])
    assert request == before


def test_existing_fixed_source_creation_remains_valid():
    request = {'method': 'addSource', 'args': [{
        'name': '主播画面与声音', 'type': 'onlineMedia', 'viewIndex': 0,
        'secondSource': False, 'liveScene': '', 'payload': reload_request()['args'][2],
    }]}
    assert client.validate(request) == ('addSource', request['args'])


@pytest.mark.parametrize('change', ['external_url', 'extra_field', 'wrong_type',
                                    'invalid_id', 'numeric_toggle', 'float_buffer'])
def test_source_reload_rejects_any_expansion_of_the_fixed_preset(change):
    request = reload_request()
    if change == 'external_url':
        request['args'][2]['url'] = 'https://example.test/live'
    elif change == 'extra_field':
        request['args'][2]['headers'] = {}
    elif change == 'wrong_type':
        request['args'][0] = 'window'
    elif change == 'invalid_id':
        request['args'][1] = 'not-a-source-uuid'
    elif change == 'numeric_toggle':
        request['args'][2]['hardwareDecode'] = 0
    else:
        request['args'][2]['bufferSize'] = 2.0
    with pytest.raises(ValueError):
        client.validate(request)


def test_public_stream_operations_remain_rejected():
    for method in ('startStream', 'startTransmitStream', 'setSourceData', 'restartSource'):
        with pytest.raises(ValueError):
            client.validate({'method': method, 'args': []})


SOURCE_ID = '5eca679b-ec78-462a-9186-17d2fa119c90'


def test_audio_read_and_output_only_patch_preserve_the_request():
    for request in (
        {'method': 'getAudioData', 'args': [SOURCE_ID]},
        {'method': 'updateSourceAudio', 'args': [SOURCE_ID, {'monitorType': 1}, True]},
    ):
        before = deepcopy(request)
        assert client.validate(request) == (request['method'], request['args'])
        assert request == before


@pytest.mark.parametrize('args', [
    [SOURCE_ID, {'monitorType': 0}, True],
    [SOURCE_ID, {'monitorType': 2}, True],
    [SOURCE_ID, {'monitorType': 3}, True],
    [SOURCE_ID, {'monitorType': True}, True],
    [SOURCE_ID, {'monitorType': 1.0}, True],
    [SOURCE_ID, {'monitorType': 1, 'syncOffset': 3000}, True],
    [SOURCE_ID, {'monitorType': 1, 'outputDeviceId': 'device'}, True],
    [SOURCE_ID, {'monitorType': 1}, False],
    [SOURCE_ID, {'monitorType': 1}, 1],
    [SOURCE_ID, {'monitorType': 1}, True, False],
    ['not-a-source-uuid', {'monitorType': 1}, True],
])
def test_audio_route_patch_cannot_expand_fields_or_target_non_sources(args):
    with pytest.raises(ValueError):
        client.validate({'method': 'updateSourceAudio', 'args': args})


@pytest.mark.parametrize('args', [[], ['bad'], [SOURCE_ID, True]])
def test_audio_read_requires_exactly_one_source_uuid(args):
    with pytest.raises(ValueError):
        client.validate({'method': 'getAudioData', 'args': args})


def test_audio_readback_projects_only_public_scalar_properties():
    setting = {'volume': 1, 'balancing': 0.5, 'monitorType': 1,
               'syncOffset': 0, 'isDownmixMono': False}
    raw = {**setting, 'setting': {**setting, 'renderId': 'private-device'},
           'outputDeviceId': 'private-device', 'unknown': 'do-not-return'}
    assert client.filtered('getAudioData', [SOURCE_ID], raw) == {
        **setting, 'setting': setting,
    }
    assert client.filtered('getAudioData', [SOURCE_ID], None) is None


@pytest.mark.parametrize('raw', [
    'unexpected raw reply', {'monitorType': 'private-device'},
    {'setting': {'volume': float('nan')}}, {'isDownmixMono': 'false'},
])
def test_audio_readback_rejects_non_scalar_or_non_finite_values(raw):
    with pytest.raises(ValueError):
        client.filtered('getAudioData', [SOURCE_ID], raw)


@pytest.mark.parametrize('offset', [0, 390, 900])
def test_source_audio_delay_accepts_integer_milliseconds_with_rollback(offset):
    request = {'method': 'updateSourceAudio',
               'args': [SOURCE_ID, {'syncOffset': offset}, True]}
    before = deepcopy(request)
    assert client.validate(request) == ('updateSourceAudio', request['args'])
    assert request == before


@pytest.mark.parametrize('patch', [
    {'syncOffset': -1}, {'syncOffset': 901},
    {'syncOffset': False}, {'syncOffset': True}, {'syncOffset': 390.0},
    {'syncOffset': '390'}, {'syncOffset': None},
    {'syncOffset': 390, 'monitorType': 1},
    {'syncOffset': 390, 'volume': 1},
    {'syncOffset': 390, 'outputDeviceId': 'device'},
])
def test_source_audio_delay_cannot_expand_the_finite_patch(patch):
    with pytest.raises(ValueError):
        client.validate({'method': 'updateSourceAudio', 'args': [SOURCE_ID, patch, True]})


def tuning_request(resolution=None):
    resolution = [1920, 1080] if resolution is None else resolution
    settings = {'resolution': resolution, 'fps': 30}
    return {'method': 'updateSettings', 'args': [{
        **settings, 'smartRecommendTuningPatchJson': json.dumps(settings),
    }]}


@pytest.mark.parametrize('resolution', [[1920, 1080], [1080, 1920]])
def test_manual_1080p_tuning_override_requires_matching_outer_settings(resolution):
    request = tuning_request(resolution)
    before = deepcopy(request)
    assert client.validate(request) == ('updateSettings', request['args'])
    assert request == before


@pytest.mark.parametrize('serialized', [
    None, True, 30, {'resolution': [1920, 1080], 'fps': 30},
    '', 'not json', 'null', '[]', '"settings"',
    '{"resolution":[1920,1080]}', '{"fps":30}',
    '{"resolution":[1280,720],"fps":30}',
    '{"resolution":[1080,1920],"fps":30}',
    '{"resolution":[1920.0,1080],"fps":30}',
    '{"resolution":[true,1080],"fps":30}',
    '{"resolution":[1920,1080,1],"fps":30}',
    '{"resolution":[1920,1080],"fps":60}',
    '{"resolution":[1920,1080],"fps":30.0}',
    '{"resolution":[1920,1080],"fps":"30"}',
    '{"resolution":[1920,1080],"fps":true}',
    '{"resolution":[1920,1080],"fps":NaN}',
    '{"resolution":[1920,1080],"fps":30,"level":0}',
    '{"resolution":[1920,1080],"fps":30,"bitrate":9000}',
    '{"resolution":[1280,720],"resolution":[1920,1080],"fps":30}',
    '{"resolution":[1920,1080],"fps":60,"fps":30}',
])
def test_manual_tuning_json_cannot_expand_fields_types_or_mismatch_the_patch(serialized):
    request = tuning_request()
    request['args'][0]['smartRecommendTuningPatchJson'] = serialized
    with pytest.raises(ValueError):
        client.validate(request)


@pytest.mark.parametrize('change', [
    'missing_resolution', 'missing_fps', 'bad_resolution', 'bad_fps', 'extra_level',
])
def test_manual_tuning_override_cannot_omit_or_expand_outer_settings(change):
    request = tuning_request()
    settings = request['args'][0]
    if change.startswith('missing_'):
        del settings[change.removeprefix('missing_')]
    elif change == 'bad_resolution':
        settings['resolution'] = [1280, 720]
    elif change == 'bad_fps':
        settings['fps'] = 60
    else:
        settings['level'] = 0
    with pytest.raises(ValueError):
        client.validate(request)
