"""Real Engine.IO transport handshakes, with no viewer events or suppliers."""
import ast
import importlib
import json
from pathlib import Path

from fastapi.testclient import TestClient
from nicegui import core
from nicegui.nicegui import SocketIoApp
import pytest
from starlette.websockets import WebSocketDisconnect

from fakes import FakeConfig
from utils import local_api


POLLING = '/socket.io/?EIO=4&transport=polling'
WEBSOCKET = '/socket.io/?EIO=4&transport=websocket'


@pytest.fixture
def transport_app():
    # The same server type and ASGI wrapper used by NiceGUI's existing mount.
    # Disable only idle-client monitoring in this isolated in-memory server.
    sio = type(core.sio)(async_mode='asgi', cors_allowed_origins='*', monitor_clients=False)
    config = FakeConfig({'api_ip': '127.0.0.1', 'api_port': 8082,
                         'webui': {'ip': '127.0.0.1', 'port': 8081}})
    local_api.configure_socket_origins(config, sio.eio)
    return SocketIoApp(socketio_server=sio, socketio_path='/socket.io'), sio


@pytest.mark.parametrize('origin', ['https://evil.test', 'null', 'http://127.0.0.1:9999'])
def test_socket_polling_rejects_unconfigured_browser_origins(transport_app, origin):
    app, sio = transport_app
    with TestClient(app) as client:
        response = client.get(POLLING, headers={'Origin': origin})
    assert response.status_code == 400
    assert not sio.eio.sockets


@pytest.mark.parametrize('origin', ['https://evil.test', 'null', 'http://127.0.0.1:9999'])
def test_socket_websocket_rejects_unconfigured_browser_origins(transport_app, origin):
    app, sio = transport_app
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect(WEBSOCKET, headers={'Origin': origin, 'Upgrade': 'websocket'}):
                pytest.fail('An unconfigured browser origin connected')
        assert 'not an accepted origin' in rejected.value.reason
    assert not sio.eio.sockets


@pytest.mark.parametrize('origin', [None, 'http://127.0.0.1:8081'])
def test_configured_panel_and_non_browser_clients_can_use_both_transports(transport_app, origin):
    app, _ = transport_app
    headers = {'Origin': origin} if origin else {}
    with TestClient(app) as client:
        response = client.get(POLLING, headers=headers)
        assert response.status_code == 200 and response.text.startswith('0')
        sid = json.loads(response.text[1:])['sid']
        assert client.post(POLLING + '&sid=' + sid, content='1', headers=headers).status_code == 200
        with client.websocket_connect(WEBSOCKET, headers={**headers, 'Upgrade': 'websocket'}) as socket:
            assert socket.receive_text().startswith('0')


def test_empty_configured_origins_do_not_disable_engineio_origin_validation(transport_app):
    app, sio = transport_app
    config = FakeConfig({'api_ip': '192.0.2.10', 'api_port': 8082,
                         'webui': {'ip': '192.0.2.10', 'port': 8081}})
    local_api.configure_socket_origins(config, sio.eio)
    with TestClient(app) as client:
        assert client.get(POLLING, headers={'Origin': 'https://evil.test'}).status_code == 400


def test_webui_sets_existing_engineio_after_config_load_and_before_ui_run():
    source = ast.parse(Path('src/webui.py').read_text())
    statements = [node for node in source.body if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)]
    init = next(node for node in statements if isinstance(node.value.func, ast.Name) and node.value.func.id == 'init')
    setup = next(node for node in statements if isinstance(node.value.func, ast.Name)
                 and node.value.func.id == 'configure_socket_origins')
    run = next(node for node in statements if isinstance(node.value.func, ast.Attribute)
               and isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == 'ui'
               and node.value.func.attr == 'run')
    assert init.lineno < setup.lineno < run.lineno
    assert ast.unparse(setup.value.args[1]) == 'core.sio.eio'


def test_installed_ui_run_keeps_existing_engineio_origin_policy(monkeypatch):
    from nicegui import helpers, ui
    from nicegui.app.app import App
    module = importlib.import_module('nicegui.ui_run')
    monkeypatch.setattr(core, 'app', App())
    monkeypatch.setattr(core, 'script_mode', False)
    monkeypatch.setattr(core, 'root', None)
    monkeypatch.setattr(helpers, 'is_user_simulation', lambda: True)
    monkeypatch.setattr(module, 'set_storage_secret', lambda *a: None)
    engineio = core.sio.eio
    monkeypatch.setattr(engineio, 'cors_allowed_origins', '*')
    config = FakeConfig({'webui': {'ip': '127.0.0.1', 'port': 8081}})
    local_api.configure_socket_origins(config, engineio)
    before = engineio.cors_allowed_origins
    ui.run(reload=False, show=False)
    assert core.sio.eio is engineio and engineio.cors_allowed_origins == before
