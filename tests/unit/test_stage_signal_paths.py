"""Isolated stage paths and CLI parsing, without models or the live broadcaster."""
from functools import partial
from http.server import ThreadingHTTPServer
import json
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

import pytest

import project_paths
from tools import serve_linux_live2d as renderer


def test_stage_signal_directory_keeps_default_without_creating_it(monkeypatch, tmp_path):
    monkeypatch.delenv('LUNA_STAGE_SIGNAL_DIR', raising=False)
    monkeypatch.setattr(project_paths, 'ROOT', tmp_path)
    assert project_paths.stage_signal_dir() == tmp_path / 'out/songroom'
    assert not (tmp_path / 'out').exists()


def test_stage_signal_directory_accepts_explicit_absolute_path(monkeypatch, tmp_path):
    directory = tmp_path / 'isolated-signals'
    monkeypatch.setenv('LUNA_STAGE_SIGNAL_DIR', str(directory))
    assert project_paths.stage_signal_dir() == directory
    assert not directory.exists()


@pytest.mark.parametrize('value', ['signals', './signals', '../signals'])
def test_stage_signal_directory_rejects_relative_paths(monkeypatch, value):
    monkeypatch.setenv('LUNA_STAGE_SIGNAL_DIR', value)
    with pytest.raises(ValueError, match='LUNA_STAGE_SIGNAL_DIR'):
        project_paths.stage_signal_dir()


def test_renderer_help_exposes_both_configurable_ports():
    result = subprocess.run([sys.executable, str(project_paths.ROOT / 'tools/serve_linux_live2d.py'),
                             '--port', '23001', '--signal-port', '23002', '--help'],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    assert '--port PORT' in result.stdout
    assert '--signal-port SIGNAL_PORT' in result.stdout


@pytest.mark.parametrize('arguments', [
    ['--port', '0'], ['--port', '-1'], ['--port', '65536'],
    ['--signal-port', '0'], ['--signal-port', '-1'], ['--signal-port', '65536'],
    ['--port', '23001', '--signal-port', '23001'],
    ['--port', '5500'],
])
def test_renderer_rejects_invalid_or_duplicate_ports_before_starting(arguments):
    result = subprocess.run([sys.executable, str(project_paths.ROOT / 'tools/serve_linux_live2d.py'), *arguments],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert '画面和信号端口须为有效且不同的端口' in result.stderr
    assert '本地模型测试' not in result.stdout


def test_renderer_reads_only_isolated_mouth_file_at_original_url(monkeypatch, tmp_path):
    root, signals = tmp_path / 'repository', tmp_path / 'isolated-signals'
    (root / 'Live2D').mkdir(parents=True)
    original = root / 'out/songroom/mouth.json'
    original.parent.mkdir(parents=True)
    original.write_text('{"peak":0.99}', encoding='utf-8')
    signals.mkdir()
    mouth = signals / 'mouth.json'
    mouth.write_text('{"peak":0.25,"speaker":"pet"}', encoding='utf-8')
    (signals / 'private.json').write_text('PRIVATE', encoding='utf-8')
    monkeypatch.setattr(renderer, 'ROOT', root)
    monkeypatch.setattr(renderer, 'get_store', lambda: None)
    monkeypatch.setenv('LUNA_STAGE_SIGNAL_DIR', str(signals))
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(renderer.RendererHandler, directory=str(root)))
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    client = build_opener(ProxyHandler({}))
    try:
        with client.open(base + '/out/songroom/mouth.json?t=1', timeout=2) as response:
            assert json.load(response) == {'peak': .25, 'speaker': 'pet'}
            assert response.headers['Content-Type'].startswith('application/json')
            assert response.headers['Cache-Control'] == 'no-store'
        for path in ('/out/songroom/private.json', '/isolated-signals/private.json',
                     '/Live2D/%2e%2e/out/songroom/mouth.json'):
            with pytest.raises(HTTPError) as error:
                client.open(base + path, timeout=2)
            assert error.value.code == 404
        mouth.unlink()
        mouth.symlink_to(signals / 'private.json')
        with pytest.raises(HTTPError) as error:
            client.open(base + '/out/songroom/mouth.json', timeout=2)
        assert error.value.code == 404
        mouth.unlink()
        mouth.write_bytes(b'x' * 16385)
        with pytest.raises(HTTPError) as error:
            client.open(base + '/out/songroom/mouth.json', timeout=2)
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
