import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from fakes import FakeAudio
from tools.prepare_linux_local import local_profile
from utils.game_agent import GameAgent
from utils.game_agent import MockGameModel
from utils.game_agent_api import register_game_agent_api
from utils.gpt_model.chatgpt import Chatgpt
from utils.my_handle import My_handle


def test_original_comment_path_uses_runtime_tools_even_with_stream_selected(configure, monkeypatch):
    from pathlib import Path
    config = local_profile(json.loads(Path('configs/default.json').read_text()))
    config['chat_type'] = 'chatgpt'
    config['talk']['show_chat_log'] = False  # Unit tests must not POST into a user's running WebUI.
    config['chatgpt']['stream'] = True
    config['game_agent'] = {'enable': True, 'provider': 'mock', 'step_seconds': .001}
    handle = configure(config)
    handle.game_agent = GameAgent(config['game_agent'])
    handle.game_agent.control('resume')
    handle.chat_type_list = ['chatgpt']
    handle.chatgpt = SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('must use tool calling'))
    My_handle.audio = FakeAudio()
    monkeypatch.setattr(handle, 'set_thinking', lambda *_: None)
    monkeypatch.setattr(handle, 'write_to_comment_log', lambda *_: None)
    monkeypatch.setattr(handle, 'webui_show_chat_log_callback', lambda *_: None)
    result = handle.comment_handle({'platform': 'webui', 'username': '观众', 'content': '演练 1-7'})
    assert result is not None
    assert '模拟' in result['content']
    assert result['game_epoch'] == handle.game_agent.status()['epoch']
    assert handle.game_agent.status()['runs_used'] == 1
    assert any(name == 'audio_synthesis' for name, _ in My_handle.audio.calls)
    previous_epoch = result['game_epoch']
    handle.game_agent.control('takeover')
    handle.game_agent.control('resume')
    assert handle.comment_handle({'platform': 'webui', 'username': '观众', 'content': '演练 1-7',
                                  '_game_ingest_epoch': previous_epoch}) is None
    assert handle.game_agent.status()['runs_used'] == 1


def test_ingestion_overwrites_viewer_supplied_control_marker(configure):
    handle = configure({'filter': {'comment_forget_duration': 300}})
    handle.game_agent = GameAgent({'enable': True})
    handle.game_agent.control('resume')
    handle.process_data({'content': '演练 1-7', '_game_ingest_epoch': 999}, 'comment')
    buffered = handle.timers['comment'].last_data[0]
    assert buffered['_game_ingest_epoch'] == handle.game_agent.status()['epoch']


def test_current_manual_game_comment_reaches_chat_but_old_epoch_stays_cancelled(configure, monkeypatch):
    from pathlib import Path
    config = local_profile(json.loads(Path('configs/default.json').read_text()))
    config.update(chat_type='chatgpt', game_agent={'enable': True}, music_agent={'enable': False})
    config['talk']['show_chat_log'] = False
    handle = configure(config)
    handle.game_agent = GameAgent(config['game_agent'])
    handle.chat_type_list = ['chatgpt']
    calls = []
    handle.chatgpt = SimpleNamespace(get_gpt_resp=lambda *_: calls.append(1) or '我在，我们继续聊。')
    My_handle.audio = FakeAudio()
    for method in ('set_thinking', 'write_to_comment_log', 'webui_show_chat_log_callback'):
        monkeypatch.setattr(handle, method, lambda *_: None)
    data = {'platform': 'webui', 'username': '观众', 'content': '今天怎么样',
            '_game_ingest_epoch': handle.game_agent.status()['epoch']}
    result = handle.comment_handle(data)
    assert result is not None and result['content'] == '我在，我们继续聊。'
    assert calls == [1] and handle.game_agent.status()['mode'] == 'manual'
    handle.game_agent.control('takeover')
    assert handle.comment_handle(data) is None
    assert calls == [1]


@pytest.mark.parametrize('entry', ['comment_handle', 'talk_handle'])
def test_pet_only_original_chat_uses_small_brain_and_small_voice(configure, monkeypatch, entry):
    from pathlib import Path
    config = local_profile(json.loads(Path('configs/default.json').read_text()))
    config.update(chat_type='chatgpt', game_agent={'enable': False}, music_agent={'enable': False},
        stage={'cast': 'pet'}, small_character={'name': '小鲸鱼',
            'speech': {'provider': 'edge-tts', 'voice': 'public-pet-voice'}})
    config['talk']['show_chat_log'] = False
    config['chatgpt']['stream'] = True
    handle = configure(config)
    handle.chat_type_list = ['chatgpt']
    handle.chatgpt = SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('hidden main must stay silent'))
    handle.small_chatgpt = SimpleNamespace(get_gpt_resp=lambda *_: '我是小鲸鱼，我们聊聊。')
    My_handle.audio = FakeAudio()
    for method in ('set_thinking', 'write_to_comment_log', 'webui_show_chat_log_callback'):
        monkeypatch.setattr(handle, method, lambda *_: None)
    result = getattr(handle, entry)({'platform': 'webui', 'username': '观众', 'content': '你是谁'})
    assert result is not None and result['content'] == '我是小鲸鱼，我们聊聊。'
    assert result['speaker'] == 'pet' and result['data']['voice'] == 'public-pet-voice'
    assert result['tts_type'] == 'edge-tts'


def test_original_chatgpt_adapter_preserves_native_tool_message_without_secret_logging(monkeypatch):
    from utils.gpt_model import chatgpt as module
    calls = []
    message = {'role': 'assistant', 'content': None, 'reasoning_content': 'private reasoning',
               'tool_calls': [{'id': 'native-call', 'type': 'function',
                               'function': {'name': 'game_observe', 'arguments': '{}'}}]}
    class Client:
        def __init__(self, **kwargs):
            calls.append(kwargs)
            self.chat = SimpleNamespace(completions=self)

        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                model_dump=lambda **_: message))])

        def close(self):
            pass

    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    adapter = Chatgpt({'api': 'http://127.0.0.1:9999/v1', 'api_key': ['local-test-placeholder']},
                      {'preset': '', 'model': 'mock-model', 'max_tokens': 9999})
    messages = [{'role': 'user', 'content': '演练'}]
    result = adapter.get_tool_completion(messages, [])
    assert result == message
    assert calls[0]['max_retries'] == 0 and calls[0]['timeout'] == 60
    assert calls[1]['max_tokens'] == 9999 and calls[1]['stream'] is False


def test_control_api_is_operator_only_and_keeps_estop_latched():
    app = FastAPI()
    handle = SimpleNamespace(game_agent=GameAgent({'enable': True}), clear_queue=lambda *_: True,
                             stop_audio=lambda: True)
    register_game_agent_api(app, handle)
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        assert client.post('/game/control', json={'action': 'resume'}).status_code == 403
        headers = {'X-Dafeiyu-Operator': '1'}
        assert client.post('/game/control', headers={**headers, 'Origin': 'https://evil.test'},
                           json={'action': 'resume'}).status_code == 403
        assert client.post('/game/control', headers=headers, json={'action': 'resume'}).status_code == 200
        assert client.get('/game/status').json()['data']['mode'] == 'auto'
        assert client.post('/game/control', headers=headers, json={'action': 'estop'}).status_code == 200
        assert client.post('/game/control', headers=headers, json={'action': 'resume'}).status_code == 409
        assert client.post('/game/control', headers=headers, json={'action': 'reset'}).status_code == 200
        assert client.get('/game/status').json()['data']['mode'] == 'manual'


def test_tts_finishing_after_takeover_cannot_repopulate_playback_queue(monkeypatch):
    import asyncio
    from pathlib import Path
    from fakes import FakeConfig
    from utils.audio import Audio
    from utils.common import Common
    agent = GameAgent({'enable': True})
    agent.control('resume')
    epoch = agent.status()['epoch']
    audio = Audio.__new__(Audio)
    audio.config = FakeConfig(local_profile(json.loads(Path('configs/default.json').read_text())))
    audio.common = Common()
    audio.game_epoch_valid = agent.accepts
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue', [])
    async def delayed_tts(message):
        agent.control('takeover')
        agent.control('resume')
        return {'result': {'code': 200, 'audio_path': '/tmp/mock-stale.wav'}}
    async def identity(path):
        return path
    audio.tts_handle = delayed_tts
    audio.voice_change = identity
    asyncio.run(audio.my_play_voice({'type': 'comment', 'tts_type': 'test_tone',
        'content': '已过期的解说', 'config': {'max_len': 100, 'max_char_len': 100}, 'game_epoch': epoch}))
    assert Audio.voice_tmp_path_queue == []


def test_playback_messages_keep_operator_generation_marker():
    from utils.message import build_playback
    message = {'type': 'comment', 'content': 'mock', 'game_epoch': 7}
    assert build_playback(message, '/tmp/mock.wav')['game_epoch'] == 7


def test_original_sdk_speaks_native_tool_protocol_to_local_mock_server(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    received = []
    model = MockGameModel()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append(body)
            message = model.complete(body['messages'], body['tools'])
            result = {'id': 'mock-native', 'object': 'chat.completion', 'created': 1,
                      'model': 'mock-model', 'choices': [{'index': 0, 'message': message,
                      'finish_reason': 'tool_calls' if message.get('tool_calls') else 'stop'}]}
            data = json.dumps(result).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        adapter = Chatgpt({'api': f'http://127.0.0.1:{server.server_port}/v1',
                           'api_key': ['local-mock-only']}, {'preset': '', 'model': 'mock-model'})
        agent = GameAgent({'enable': True, 'provider': 'chatgpt', 'allow_network_llm': True,
                           'step_seconds': .001}, adapter.get_tool_completion)
        agent.control('resume')
        reply = agent.respond('本地测试员', '演练 1-7')
        assert '模拟' in reply.text
        assert len(received) == 3
        messages = received[-1]['messages']
        assert sum(m['role'] == 'tool' for m in messages) == 2
        assert all(m['reasoning_content'] == 'mock reasoning' for m in messages if m.get('tool_calls'))
        assert agent.status()['runs_used'] == 1
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
