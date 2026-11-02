"""Tool adapters validate real protocol shapes with offline substitutes."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from control_worker.config_service import ConfigService
from control_worker.local_tools import LocalTools


def service(tmp_path):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'database': {'path': str(tmp_path / 'events.db')},
        'web_captions_printer': {'api_ip_port': 'http://127.0.0.1:15500'}}))
    return LocalTools(ConfigService(path))


def test_stage_commands_validate_catalog_and_reuse_original_effect_protocol(tmp_path, monkeypatch):
    from control_worker import local_tools
    tools = service(tmp_path)
    monkeypatch.setattr(tools, 'catalog', lambda: {'main': {'expressions': [{'name': '脸红'}],
        'motions': [{'name': '自拍'}]}, 'pet': {'error': 'absent', 'expressions': [], 'motions': []}})
    requests = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, _limit): return b'{}'
    class Opener:
        def open(self, request, timeout):
            requests.append(request.full_url)
            assert timeout == 3
            return Response()
    monkeypatch.setattr(local_tools, 'build_opener', lambda *_: Opener())
    result = tools.stage_control('main', 'expression', '脸红')
    assert result['sent'] is True
    assert parse_qs(urlsplit(requests[0]).query) == {'actor': ['main'], 'name': ['live2d:expression:脸红']}
    tools.stage_control('main', 'reset', '')
    assert parse_qs(urlsplit(requests[-1]).query)['name'] == ['live2d:reset']
    for actor, kind, name in [('pet', 'reset', ''), ('main', 'motion', 'unknown'), ('main', 'performance', 'unknown')]:
        with pytest.raises(ValueError): tools.stage_control(actor, kind, name)
    assert len(requests) == 2


def test_model_catalog_marks_missing_assets_without_claiming_success(tmp_path, monkeypatch):
    from control_worker import local_tools
    def missing(): raise FileNotFoundError('not present')
    monkeypatch.setattr(local_tools, 'model_profile', missing)
    monkeypatch.setattr(local_tools, 'whale_profile', lambda: {'LocalControls': {'expressions': [], 'motions': []}})
    result = service(tmp_path).catalog()
    assert result['main']['error']
    assert 'error' not in result['pet']


def test_model_query_uses_saved_values_and_only_lists_models(tmp_path, monkeypatch):
    from utils.common import Common
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'database': {'path': 'events.db'},
        'openai': {'api': 'https://api.example.test/v1', 'api_key': ['fixture-only-key']}}))
    seen = []
    monkeypatch.setattr(Common, 'get_openai_models', lambda self, url, keys: seen.append((url, keys)) or
                        {'code': 200, 'models': ['mock-model']})
    result = LocalTools(ConfigService(path)).provider_models()
    assert result == {'models': ['mock-model']}
    assert seen == [('https://api.example.test/v1', 'fixture-only-key')]
    assert 'fixture-only-key' not in json.dumps(result)


def test_model_query_without_saved_url_does_not_call_a_provider(tmp_path, monkeypatch):
    from utils.common import Common
    def unexpected(*_args):
        raise AssertionError('A missing URL must not trigger a provider request.')
    monkeypatch.setattr(Common, 'get_openai_models', unexpected)
    with pytest.raises(ValueError, match='请先保存'):
        service(tmp_path).provider_models()


def test_quiet_audio_reuses_route_and_updates_only_owned_obs_input(tmp_path, monkeypatch):
    import asyncio
    from tools import obs_local, stream_audio
    monkeypatch.setenv('PULSE_SINK', 'before-test')
    monkeypatch.setattr(stream_audio, 'enable', lambda: {'enabled': True})
    calls = []
    class FakeOBS:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def call(self, name, data=None):
            calls.append((name, data))
            return {'currentProfileName': 'DFYLocal'} if name == 'GetProfileList' else {}
    monkeypatch.setattr(obs_local, 'OBS', FakeOBS)
    result = asyncio.run(service(tmp_path).audio_control('quiet'))
    assert result == {'enabled': True, 'obs_synced': True}
    assert calls[1] == ('SetInputSettings', {'inputName': '主播声音',
        'inputSettings': {'device_id': 'dafeiyu_stream.monitor'}})
    assert calls[2][1]['monitorType'] == 'OBS_MONITORING_TYPE_NONE'


def test_audio_reports_partial_success_if_obs_is_unavailable(tmp_path, monkeypatch):
    import asyncio
    from tools import obs_local, stream_audio
    monkeypatch.setenv('PULSE_SINK', 'before-test')
    monkeypatch.setattr(stream_audio, 'restore', lambda: {'enabled': False})
    class MissingOBS:
        async def __aenter__(self): raise OSError('fixture unavailable')
        async def __aexit__(self, *args): pass
    monkeypatch.setattr(obs_local, 'OBS', MissingOBS)
    result = asyncio.run(service(tmp_path).audio_control('restore'))
    assert result['enabled'] is False and result['obs_synced'] is False and result['warning']


def test_audio_leaves_other_obs_profiles_untouched(tmp_path, monkeypatch):
    import asyncio
    from tools import obs_local, stream_audio
    monkeypatch.setenv('PULSE_SINK', 'before-test')
    monkeypatch.setattr(stream_audio, 'enable', lambda: {'enabled': True})
    calls = []
    class OtherProfile:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def call(self, name, data=None):
            calls.append((name, data))
            assert name == 'GetProfileList'
            return {'currentProfileName': 'Other'}
    monkeypatch.setattr(obs_local, 'OBS', OtherProfile)
    result = asyncio.run(service(tmp_path).audio_control('quiet'))
    assert result['enabled'] is True and result['obs_synced'] is False and result['warning']
    assert calls == [('GetProfileList', None)]
