"""OBS preview cooling changes only the isolated local browser item."""
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import obs_local


class FakeOBS:
    def __init__(self):
        self.calls = []
        self.profile, self.scene = 'DFYLocal', '本地聊天直播'
        self.settings = {'inputKind': 'browser_source', 'inputSettings': {
            'url': 'http://127.0.0.1:12345/Live2D/stage-portrait.html?local_refresh=existing',
            'width': 1080, 'height': 1920, 'shutdown': False}}
        self.enabled, self.apply_enabled = True, True
        self.outputs = []

    @property
    def writes(self):
        return [(request, data) for request, data in self.calls if request.startswith('Set')]

    async def call(self, request, data=None):
        self.calls.append((request, data))
        if request == 'GetProfileList': return {'currentProfileName': self.profile}
        if request == 'GetCurrentProgramScene': return {'currentProgramSceneName': self.scene}
        if request == 'GetInputSettings': return deepcopy(self.settings)
        if request == 'GetSceneItemId': return {'sceneItemId': 7}
        if request == 'GetSceneItemEnabled': return {'sceneItemEnabled': self.enabled}
        if request == 'GetOutputList': return {'outputs': self.outputs}
        if request == 'GetRecordStatus': return {'outputActive': False}
        if request == 'SetInputSettings': self.settings['inputSettings'].update(data['inputSettings'])
        elif request == 'SetSceneItemEnabled':
            if self.apply_enabled: self.enabled = data['sceneItemEnabled']
        else: raise AssertionError(request)
        return {}


def test_pause_unloads_only_existing_browser_and_repeated_pause_does_not_reload():
    obs = FakeOBS()
    before = deepcopy(obs.settings['inputSettings'])
    assert asyncio.run(obs_local.set_preview(obs, False)) is False
    assert obs.writes == [
        ('SetInputSettings', {'inputName': '主播画面', 'inputSettings': {'shutdown': True}, 'overlay': True}),
        ('SetSceneItemEnabled', {'sceneName': '本地聊天直播', 'sceneItemId': 7, 'sceneItemEnabled': False}),
    ]
    assert obs.settings['inputSettings'] == {**before, 'shutdown': True}
    writes = list(obs.writes)
    assert asyncio.run(obs_local.set_preview(obs, False)) is False
    assert obs.writes == writes
    requests = [request for request, _ in obs.calls]
    assert requests.index('GetOutputList') < requests.index('SetInputSettings')


def test_resume_only_enables_same_item_and_does_not_change_url_geometry_or_audio():
    obs = FakeOBS()
    obs.enabled, obs.settings['inputSettings']['shutdown'] = False, True
    before = deepcopy(obs.settings)
    assert asyncio.run(obs_local.set_preview(obs, True)) is True
    assert obs.writes == [('SetSceneItemEnabled', {
        'sceneName': '本地聊天直播', 'sceneItemId': 7, 'sceneItemEnabled': True})]
    assert obs.settings == before
    assert asyncio.run(obs_local.set_preview(obs, True)) is True
    assert len(obs.writes) == 1


@pytest.mark.parametrize('output', ['stream', 'record', 'virtualcam', 'replay_buffer'])
@pytest.mark.parametrize('enabled', [False, True])
def test_any_active_output_blocks_changes(output, enabled):
    obs = FakeOBS()
    obs.outputs = [{'outputName': output, 'outputActive': True}]
    with pytest.raises(RuntimeError, match='输出'):
        asyncio.run(obs_local.set_preview(obs, enabled))
    assert not obs.writes


@pytest.mark.parametrize('invalid', ['profile', 'scene', 'kind', 'remote_url', 'other_page', 'unknown_output'])
def test_wrong_context_or_unknown_output_state_fails_without_any_mutation(invalid):
    obs = FakeOBS()
    if invalid == 'profile': obs.profile = 'Other'
    elif invalid == 'scene': obs.scene = 'Other'
    elif invalid == 'kind': obs.settings['inputKind'] = 'image_source'
    elif invalid == 'remote_url': obs.settings['inputSettings']['url'] = 'https://example.test/Live2D/stage-portrait.html'
    elif invalid == 'other_page': obs.settings['inputSettings']['url'] = 'http://127.0.0.1:12345/other.html'
    elif invalid == 'unknown_output': obs.outputs = [{'outputName': 'unknown'}]
    with pytest.raises(RuntimeError):
        asyncio.run(obs_local.set_preview(obs, False))
    assert not obs.writes


def test_preview_reports_readback_failure_instead_of_claiming_success():
    obs = FakeOBS()
    obs.enabled, obs.apply_enabled = False, False
    with pytest.raises(RuntimeError, match='状态'):
        asyncio.run(obs_local.set_preview(obs, True))


def test_preview_state_must_be_boolean():
    obs = FakeOBS()
    with pytest.raises(ValueError):
        asyncio.run(obs_local.set_preview(obs, 'false'))
    assert not obs.calls


def test_verify_refuses_hidden_stage_before_audio_http_or_recording(monkeypatch):
    obs = FakeOBS()
    obs.enabled = False
    effects = []

    def forbidden(*a, **kw):
        effects.append('unexpected side effect')
        pytest.fail('Hidden-stage verification must stop before audio or HTTP')

    monkeypatch.setattr(obs_local, 'audio_settings', forbidden)
    monkeypatch.setattr(obs_local, 'enable_quiet', forbidden)
    monkeypatch.setattr(obs_local, 'requests', SimpleNamespace(get=forbidden, post=forbidden))
    args = SimpleNamespace(audio=Path('/not-read.wav'), text='existing reply')
    with pytest.raises(RuntimeError, match='已隐藏.*恢复'):
        asyncio.run(obs_local.verify(obs, args))
    assert not effects and not obs.writes
    assert all(request.startswith('Get') for request, _ in obs.calls)


@pytest.mark.parametrize('active', [False, True])
def test_panel_buttons_use_existing_obs_helper_and_restore_buttons_without_polling(monkeypatch, active):
    from webui_app import runtime_controls
    obs = FakeOBS()
    if active: obs.outputs = [{'outputName': 'record', 'outputActive': True}]

    class Element:
        def __init__(self, text='', on_click=None):
            self.text, self.on_click, self.enabled = text, on_click, True
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def style(self, *a): return self
        def classes(self, *a): return self
        def props(self, *a): return self
        def set_text(self, text): self.text = text
        def disable(self): self.enabled = False
        def enable(self): self.enabled = True

    class UI:
        def __init__(self): self.buttons, self.labels = [], []
        def card(self): return Element()
        def row(self): return Element()
        def label(self, text):
            value = Element(text); self.labels.append(value); return value
        def button(self, text, on_click):
            value = Element(text, on_click); self.buttons.append(value); return value

    ui = UI()  # No timer method: the preview card must not install a poller.

    class Connection:
        async def __aenter__(self):
            assert all(not button.enabled for button in ui.buttons)
            return obs
        async def __aexit__(self, *a): pass

    monkeypatch.setattr(obs_local, 'OBS', Connection)
    monkeypatch.setattr(runtime_controls, 'ui', ui)
    runtime_controls.build_obs_preview_controls('existing-card-style')
    assert [button.text for button in ui.buttons] == ['暂停舞台绘制', '恢复舞台绘制']
    assert '隐藏 OBS 中的主播画面' in ui.labels[1].text
    asyncio.run(ui.buttons[0].on_click())
    if active:
        assert '输出未停止' in ui.labels[-1].text and not obs.writes
    else:
        assert '已隐藏' in ui.labels[-1].text and '录制' in ui.labels[-1].text and '恢复' in ui.labels[-1].text
        assert obs.enabled is False
        asyncio.run(ui.buttons[1].on_click())
        assert '已恢复' in ui.labels[-1].text and obs.enabled is True
    assert all(button.enabled for button in ui.buttons)
