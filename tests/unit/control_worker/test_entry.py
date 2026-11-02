"""The private worker exits when its controller pipe closes."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize('inherit_listener', [False, pytest.param(True,
    marks=pytest.mark.skipif(os.name == 'nt', reason='Inherited listener FDs are used by the Linux controller.'))])
def test_worker_parent_eof_stops_without_loading_the_original_ui(tmp_path, inherit_listener):
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'database': {'path': str(tmp_path / 'not-created.db')}}))
    token = 'fixture-controller-pipe-token-not-a-real-key'
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    if inherit_listener:
        listener.listen(128)  # Keep the port reserved; the child cannot bind it again.
    else:
        listener.close()
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src') + os.pathsep + str(ROOT),
           'DAFEIYU_WORKER_TOKEN': token}
    command = [sys.executable, '-m', 'control_worker', '--config', str(config),
               '--port', str(port), '--watch-stdin']
    options = {}
    if inherit_listener:
        command += ['--fd', str(listener.fileno())]
        options['pass_fds'] = (listener.fileno(),)
    child = subprocess.Popen(command, env=env, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                request = Request(f'http://127.0.0.1:{port}/api/health',
                                  headers={'X-Dafeiyu-Worker-Token': token})
                with build_opener(ProxyHandler({})).open(request, timeout=.3) as response:
                    assert json.load(response)['data']['service'] == 'dafeiyu-python-worker'
                break
            except OSError:
                if child.poll() is not None:
                    raise AssertionError('worker exited before becoming ready')
                time.sleep(.05)
        else:
            raise AssertionError('worker did not become ready')
        child.stdin.close()
        assert child.wait(timeout=5) == 0
        assert not (tmp_path / 'not-created.db').exists()
        assert token not in child.stderr.read().decode('utf-8', errors='replace')
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        listener.close()


def test_worker_import_does_not_load_nicegui_audio_or_a_model():
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src') + os.pathsep + str(ROOT)}
    result = subprocess.run([sys.executable, '-c',
        "import sys; import control_worker.app; "
        "assert 'nicegui' not in sys.modules; assert 'utils.audio' not in sys.modules; "
        "assert 'utils.gpt_model.chatgpt' not in sys.modules"],
        env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
