"""Exercise real HTTP registrations with offline supplier and process doubles."""
import ast
import asyncio
import json
import os
from pathlib import Path
from types import MethodType, SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from fakes import FakeConfig
from utils.local_api import control_origins
from utils.broadcast_guard import BroadcastGuard
from utils.my_handle import My_handle
from utils.runtime_control import RuntimeControl


@pytest.fixture
def local_config():
    return FakeConfig({'api_ip': '127.0.0.1', 'api_port': 8082,
                       'webui': {'ip': '127.0.0.1', 'port': 8081},
                       'live2d': {'enable': True, 'port': 12345},
                       'content_safety': {'private_terms': ['PRIVATE_SENTINEL']}})


@pytest.fixture
def core_api(monkeypatch, local_config):
    # The upstream HTTP factory is nested in start_server. Compile that factory
    # alone so no audio, keyboard, subprocess, credentials or platform is loaded.
    tree = ast.parse(Path('src/main.py').read_text())
    factory = next(node for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef) and node.name == 'http_api_thread')
    calls = []

    async def synthesize(data):
        calls.append('tts')
        return {'result': {'code': 200, 'msg': 'PRIVATE_SENTINEL', 'content': 'PRIVATE_SENTINEL'},
                'config': {'api_key': 'PRIVATE_SENTINEL'}}

    handle = SimpleNamespace(
        broadcast_guard=BroadcastGuard.from_config(local_config),
        runtime_control=RuntimeControl({'min_interval_seconds': 0}),
        process_data=lambda *a: calls.append('send') or True,
        llm_handle=lambda *a, **kw: calls.append('llm') or 'offline reply',
        game_agent=SimpleNamespace(status=lambda: {'epoch': 0}),
        get_audio_info=lambda: {},
        song_requests=SimpleNamespace(status=lambda: {'playing': False},
            request=lambda *a: calls.append('music') or {},
            control=lambda *a: calls.append('music') or {}),
    )
    handle._broadcast_filter = MethodType(My_handle._broadcast_filter, handle)
    handle._broadcast_data_ok = MethodType(My_handle._broadcast_data_ok, handle)
    logs = []
    captured = []
    monkeypatch.setattr('uvicorn.run', lambda app, **kw: captured.append(app))
    namespace = dict(config=local_config, my_handle=handle, asyncio=asyncio, os=os,
                     logger=SimpleNamespace(info=lambda text: logs.append(text), error=lambda text: logs.append(text)),
                     My_handle=SimpleNamespace(audio=SimpleNamespace(tts_handle=synthesize)),
                     my_global=SimpleNamespace(wait_play_audio_num=0, wait_synthesis_msg_num=0))
    exec(compile(ast.Module(body=[factory], type_ignores=[]), 'src/main.py', 'exec'), namespace)
    namespace['http_api_thread']()
    captured[0].state.api_logs = logs
    captured[0].state.core_handle = handle
    return captured[0], calls


CORE_PAYLOADS = [
    ('/send', {'type': 'comment', 'data': {'type': 'comment', 'username': 'viewer', 'content': 'hi'}}),
    ('/llm', {'type': 'chatgpt', 'username': 'viewer', 'content': 'hi'}),
    ('/tts', {'content': 'hi'}),
]


@pytest.mark.parametrize('path,payload', CORE_PAYLOADS)
@pytest.mark.parametrize('origin', ['https://evil.test', 'null', 'http://127.0.0.1:9999'])
def test_core_rejects_cross_origin_before_any_supplier_call(core_api, path, payload, origin):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.post(path, json=payload, headers={
            'Origin': origin, 'Host': '127.0.0.1:8081', 'X-Dafeiyu-Operator': '1'})
    assert response.status_code == 403
    assert not calls


@pytest.mark.parametrize('path,payload', CORE_PAYLOADS)
def test_core_does_not_trust_headers_from_a_remote_peer(core_api, path, payload):
    app, calls = core_api
    with TestClient(app, client=('192.0.2.10', 50000)) as client:
        response = client.post(path, json=payload, headers={
            'Origin': 'http://127.0.0.1:8081', 'X-Forwarded-For': '127.0.0.1',
            'X-Dafeiyu-Operator': '1'})
    assert response.status_code == 403
    assert not calls


@pytest.mark.parametrize('origin', [None, 'http://127.0.0.1:8081'])
def test_original_server_side_and_configured_local_panel_can_call_core(core_api, origin):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        for path, payload in CORE_PAYLOADS:
            response = client.post(path, json=payload, headers={'Origin': origin} if origin else {})
            assert response.status_code == 200 and response.json()['code'] == 200
    assert calls == ['send', 'llm', 'tts']


def test_core_cors_uses_exact_configured_loopback_origins(core_api):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        for origin, status in [('https://evil.test', 400), ('null', 400),
                               ('http://127.0.0.1:8081', 200)]:
            response = client.options('/tts', headers={'Origin': origin,
                'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type'})
            assert response.status_code == status
            assert response.headers.get('access-control-allow-origin') == (origin if status == 200 else None)
            assert response.headers.get('access-control-allow-credentials') is None
    assert not calls


def test_configured_stage_origin_can_read_music_status_and_preflight_get(core_api):
    app, calls = core_api
    origin = 'http://127.0.0.1:12345'
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.get('/music/status', headers={'Origin': origin})
        assert response.status_code == 200
        assert response.json()['data'] == {'playing': False}
        assert response.headers.get('access-control-allow-origin') == origin
        assert response.headers.get('access-control-allow-credentials') is None
        response = client.options('/music/status', headers={'Origin': origin,
            'Access-Control-Request-Method': 'GET'})
        assert response.status_code == 200
        assert response.headers.get('access-control-allow-origin') == origin
        assert response.headers.get('access-control-allow-methods') == 'GET'
    assert not calls


def test_stage_origin_does_not_gain_cross_origin_write_access(core_api):
    app, calls = core_api
    origin = 'http://127.0.0.1:12345'
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        for path, payload in CORE_PAYLOADS + [('/music/control', {'action': 'skip'}),
                                              ('/runtime/control', {'action': 'pause'})]:
            response = client.post(path, json=payload, headers={'Origin': origin, 'X-Dafeiyu-Operator': '1'})
            assert response.status_code == 403
            assert response.headers.get('access-control-allow-origin') is None
            response = client.options(path, headers={'Origin': origin,
                'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type'})
            assert response.status_code == 400
            assert response.headers.get('access-control-allow-origin') is None
        response = client.options('/music/status', headers={'Origin': origin,
            'Access-Control-Request-Method': 'POST'})
        assert response.status_code == 400
    assert not calls


@pytest.mark.parametrize('origin', ['https://evil.test', 'null', 'http://127.0.0.1:12346'])
def test_other_origins_cannot_read_music_status(core_api, origin):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.get('/music/status', headers={'Origin': origin})
    assert response.status_code == 403
    assert response.headers.get('access-control-allow-origin') is None
    assert not calls


def test_stage_music_status_still_rejects_remote_peers(core_api):
    app, calls = core_api
    with TestClient(app, client=('192.0.2.10', 50000)) as client:
        response = client.get('/music/status', headers={'Origin': 'http://127.0.0.1:12345'})
    assert response.status_code == 403
    assert not calls


def test_origins_follow_configuration_not_arbitrary_hosts_or_default_ports():
    config = FakeConfig({'api_ip': '::1', 'api_port': 9002,
                         'webui': {'ip': 'localhost', 'port': 80}})
    assert control_origins(config) == ['http://[::1]:9002', 'http://localhost']
    config.config.update(api_ip='0.0.0.0')
    config.config['webui'].update(ip='192.0.2.10', port=9001)
    assert control_origins(config) == ['http://127.0.0.1:9002']


def test_paused_core_still_refuses_generation_from_an_allowed_local_caller(core_api):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        result = client.post('/runtime/control', headers={'X-Dafeiyu-Operator': '1'},
                             json={'action': 'pause'})
        assert result.status_code == 200
        for path, payload in CORE_PAYLOADS[1:]:
            assert client.post(path, json=payload).status_code in (409, 429)
    assert not calls


@pytest.mark.parametrize('path,payload', CORE_PAYLOADS)
@pytest.mark.parametrize('field', ['content', 'username'])
@pytest.mark.parametrize('forbidden', ['PRIVATE_SENTINEL', 'DeepSeek-chan', 'sk-fixture-only-123456789012'])
def test_core_content_gate_precedes_handlers_and_never_echoes_forbidden_text(core_api, path, payload, field, forbidden, caplog):
    app, calls = core_api
    body = json.loads(json.dumps(payload))
    data = body['data'] if path == '/send' else body
    data[field] = forbidden
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.post(path, json=body)
    assert response.status_code == 422
    assert not calls
    assert forbidden not in response.text
    assert forbidden not in '\n'.join(app.state.api_logs) + caplog.text


@pytest.mark.parametrize('kind', ['replay', 'reread', 'reread_top_priority', 'tuning', 'gift', 'entrance'])
def test_send_other_public_event_paths_are_checked_before_side_effects(core_api, kind):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.post('/send', json={'type': kind,
            'data': {'username': 'viewer', 'content': 'hi', 'gift_name': 'PRIVATE_SENTINEL'}})
    assert response.status_code == 422 and not calls
    assert 'PRIVATE_SENTINEL' not in response.text + '\n'.join(app.state.api_logs)


def test_llm_response_is_checked_before_returning_public_content(core_api):
    app, calls = core_api
    app.state.core_handle.llm_handle = lambda *a, **kw: 'PRIVATE_SENTINEL'
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.post('/llm', json=CORE_PAYLOADS[1][1])
    assert response.status_code == 422
    assert 'PRIVATE_SENTINEL' not in response.text + '\n'.join(app.state.api_logs)


def test_tts_response_does_not_return_supplier_text_or_configuration(core_api):
    app, calls = core_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.post('/tts', json=CORE_PAYLOADS[2][1])
    assert calls == ['tts']
    assert response.json()['data'] == {'result': {'code': 200, 'msg': '合成成功', 'audio_path': None}}
    assert 'PRIVATE_SENTINEL' not in response.text + '\n'.join(app.state.api_logs)


@pytest.mark.parametrize('path,payload,method', [
    ('/send', CORE_PAYLOADS[0][1], 'process_data'),
    ('/llm', CORE_PAYLOADS[1][1], 'llm_handle'),
])
def test_core_handler_exception_does_not_return_or_log_raw_payload(core_api, path, payload, method):
    app, calls = core_api
    def fail(*a, **kw):
        raise ValueError('PRIVATE_SENTINEL')
    setattr(app.state.core_handle, method, fail)
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        response = client.post(path, json=payload)
    assert response.json()['code'] == -1
    assert 'PRIVATE_SENTINEL' not in response.text + '\n'.join(app.state.api_logs)


@pytest.fixture
def webui_api(monkeypatch, local_config, tmp_path):
    from webui_app import api
    app = FastAPI()
    calls = []

    async def send(*a, **kw):
        calls.append('forward')
        return {'code': 200}

    async def synthesize(data):
        calls.append('tts')
        return {}

    monkeypatch.setattr(api, 'app', app)
    monkeypatch.setattr(api, 'run_external_program', lambda *a, **kw: calls.append('run') or {'code': 200})
    monkeypatch.setattr(api, 'chat_log', SimpleNamespace(add=lambda *a: calls.append('callback')))
    api.register_api(local_config, SimpleNamespace(send_async_request=send),
                     SimpleNamespace(tts_handle=synthesize))
    config_path = tmp_path / 'settings.json'
    config_path.write_text('{"original": true}')
    return app, calls, config_path


def webui_payloads(config_path):
    return CORE_PAYLOADS + [
        ('/sys_cmd', {'type': 'run', 'api_type': 'api', 'data': {'config_path': ''}}),
        ('/set_config', {'config_path': str(config_path), 'data': {'changed': True}}),
        ('/callback', {'type': 'llm', 'data': {}}),
    ]


@pytest.mark.parametrize('origin', ['https://evil.test', 'null', 'http://127.0.0.1:9999'])
def test_webui_proxy_and_control_routes_cannot_bypass_core_origin_guard(webui_api, origin):
    app, calls, config_path = webui_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        for path, payload in webui_payloads(config_path):
            response = client.post(path, json=payload, headers={'Origin': origin})
            assert response.status_code == 403
    assert not calls and json.loads(config_path.read_text()) == {'original': True}


def test_webui_rejects_remote_clients_even_without_browser_origin(webui_api):
    app, calls, config_path = webui_api
    with TestClient(app, client=('192.0.2.10', 50000)) as client:
        for path, payload in webui_payloads(config_path):
            assert client.post(path, json=payload).status_code == 403
    assert not calls and json.loads(config_path.read_text()) == {'original': True}


@pytest.mark.parametrize('origin', [None, 'http://127.0.0.1:8081'])
def test_original_local_webui_rest_flow_still_forwards_and_saves(webui_api, origin):
    app, calls, config_path = webui_api
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        for path, payload in webui_payloads(config_path):
            response = client.post(path, json=payload, headers={'Origin': origin} if origin else {})
            assert response.status_code == 200 and response.json()['code'] == 200
    assert calls == ['forward', 'forward', 'tts', 'run', 'callback']
    assert json.loads(config_path.read_text()) == {'original': True, 'changed': True}
