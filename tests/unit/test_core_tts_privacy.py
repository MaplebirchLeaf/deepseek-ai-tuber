"""Run the original core TTS route without constructing a provider or player."""
import ast
from pathlib import Path
from types import MethodType, SimpleNamespace
import traceback

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest

from utils.models import CommonResult
from utils.runtime_control import RuntimeControl
from utils.broadcast_guard import BroadcastGuard
from utils.my_handle import My_handle
from fakes import FakeConfig


@pytest.fixture
def core_tts():
    logs = []
    runtime = RuntimeControl({})
    state = {'calls': 0, 'success': True, 'cancel': False, 'raise': False}

    async def synthesize(message):
        state['calls'] += 1
        if state['raise']:
            raise RuntimeError('provider rejected FAKE_PRIVATE_KEY')
        if state['cancel']:
            runtime.control('pause')
            runtime.control('resume')
        return {**message, 'result': {
            'code': 200 if state['success'] else -1,
            'msg': '成功' if state['success'] else 'provider rejected FAKE_PRIVATE_KEY',
            'audio_path': '/tmp/generated-voice.wav' if state['success'] else None}}

    # Execute exactly the shipped nested route, not a hand-written imitation.
    source = ast.parse(Path('src/main.py').read_text(encoding='utf-8'))
    route = next(node for node in ast.walk(source)
                 if isinstance(node, ast.AsyncFunctionDef) and node.name == 'tts')
    app = FastAPI()
    handle = SimpleNamespace(runtime_control=runtime, broadcast_guard=BroadcastGuard.from_config(
        FakeConfig({'content_safety': {'private_terms': ['PRIVATE_SENTINEL']}})))
    handle._broadcast_filter = MethodType(My_handle._broadcast_filter, handle)
    handle._broadcast_data_ok = MethodType(My_handle._broadcast_data_ok, handle)
    namespace = {'app': app, 'Request': Request, 'HTTPException': HTTPException,
        'my_handle': handle,
        'My_handle': SimpleNamespace(audio=SimpleNamespace(tts_handle=synthesize)),
        'logger': SimpleNamespace(info=logs.append, error=logs.append),
        'traceback': traceback, 'CommonResult': CommonResult}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[route], type_ignores=[])),
                 'src/main.py', 'exec'), namespace)
    with TestClient(app) as client:
        yield client, logs, runtime, state


def payload():
    return {'type': 'reread', 'tts_type': 'fish_audio', 'username': '本机用户',
        'content': '只有长度进入日志', 'data': {'api_key': 'FAKE_PRIVATE_KEY'},
        'config': {'secret': 'FAKE_CONFIG_SECRET'}}


def test_success_keeps_audio_result_without_returning_or_logging_credentials(core_tts):
    client, logs, _, state = core_tts
    response = client.post('/tts', json=payload())
    assert response.status_code == 200
    assert response.json()['data']['result']['audio_path'] == '/tmp/generated-voice.wav'
    assert state['calls'] == 1
    assert 'FAKE_PRIVATE_KEY' not in response.text + str(logs)
    assert 'FAKE_CONFIG_SECRET' not in response.text + str(logs)
    assert '只有长度进入日志' not in str(logs)
    assert 'content_length' in str(logs)


def test_provider_failure_does_not_echo_secret_in_exception_message(core_tts):
    client, logs, _, state = core_tts
    state['success'] = False
    response = client.post('/tts', json=payload())
    assert response.status_code == 200
    result = response.json()['data']['result']
    assert result['code'] == -1 and result['audio_path'] is None
    assert 'FAKE_PRIVATE_KEY' not in response.text + str(logs)


def test_pause_and_late_result_still_refuse_tts(core_tts):
    client, _, runtime, state = core_tts
    runtime.control('pause')
    assert client.post('/tts', json=payload()).status_code == 409
    assert state['calls'] == 0
    runtime.control('resume')
    state['cancel'] = True
    assert client.post('/tts', json=payload()).status_code == 409
    assert state['calls'] == 1


def test_unhandled_provider_exception_is_not_logged_or_returned_verbatim(core_tts):
    client, logs, _, state = core_tts
    state['raise'] = True
    response = client.post('/tts', json=payload())
    assert response.json()['code'] == -1
    assert 'FAKE_PRIVATE_KEY' not in response.text + str(logs)
    assert 'RuntimeError' in str(logs)


@pytest.mark.parametrize('forbidden', ['PRIVATE_SENTINEL', 'DeepSeek-chan'])
def test_forbidden_public_text_is_rejected_before_provider_and_never_echoed(core_tts, caplog, forbidden):
    client, logs, _, state = core_tts
    message = payload()
    message['content'] = forbidden
    response = client.post('/tts', json=message)
    assert response.status_code == 422
    assert state['calls'] == 0
    assert forbidden not in response.text + str(logs) + caplog.text
