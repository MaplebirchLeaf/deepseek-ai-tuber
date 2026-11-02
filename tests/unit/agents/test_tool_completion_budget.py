"""Native tool requests respect configured tokens and expose only safe metadata."""
from types import SimpleNamespace

import pytest

from utils.game_agent import GameAgent
from utils.gpt_model import chatgpt as module


def adapter(monkeypatch, *, max_tokens=8192, finish_reason='length', content=None):
    calls, logs = [], []
    message = {'role': 'assistant', 'content': content, 'reasoning_content': 'FAKE_PRIVATE_REASONING'}
    response = SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish_reason,
        message=SimpleNamespace(model_dump=lambda **_: message))],
        usage=SimpleNamespace(prompt_tokens=50, completion_tokens=8192, total_tokens=8242,
                              completion_tokens_details=SimpleNamespace(reasoning_tokens=8000)))
    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=self)
        def create(self, **kwargs):
            calls.append(kwargs)
            return response
        def close(self):
            pass
    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    monkeypatch.setattr(module, 'get_store', lambda: None)
    monkeypatch.setattr(module, 'logger', SimpleNamespace(info=lambda value: logs.append(value)))
    settings = {'preset': '公开主播人设', 'model': 'mock', 'max_tokens': max_tokens}
    result = module.Chatgpt({'api': 'https://mock.invalid/v1', 'api_key': ['FAKE_TEST_KEY']}, settings)
    result.get_api_keys = lambda: ['FAKE_TEST_KEY']
    return result, calls, logs


@pytest.mark.parametrize('limit', [512, 8192, 32768])
def test_tool_request_uses_configured_token_limit_without_retry(monkeypatch, limit):
    model, calls, _ = adapter(monkeypatch, max_tokens=limit)
    model.get_tool_completion([{'role': 'user', 'content': '正常问题'}], [])
    assert len(calls) == 1 and calls[0]['max_tokens'] == limit


def test_missing_token_limit_keeps_existing_default(monkeypatch):
    model, calls, _ = adapter(monkeypatch)
    del model.data_chatgpt['max_tokens']
    model.get_tool_completion([{'role': 'user', 'content': '正常问题'}], [])
    assert calls[0]['max_tokens'] == 512


@pytest.mark.parametrize('limit', [0, -1, True, '8192', 32769, None])
def test_invalid_tool_token_limit_is_rejected_before_client_request(monkeypatch, limit):
    model, calls, _ = adapter(monkeypatch, max_tokens=limit)
    with pytest.raises(ValueError):
        model.get_tool_completion([{'role': 'user', 'content': '正常问题'}], [])
    assert not calls


def test_finish_and_usage_metadata_never_logs_reply_reasoning_or_credentials(monkeypatch):
    model, _, logs = adapter(monkeypatch, content='FAKE_PRIVATE_BODY')
    model.get_tool_completion([{'role': 'user', 'content': '正常问题'}], [])
    meta = model.last_tool_completion
    assert meta['finish_reason'] == 'length'
    assert meta['usage'] == {'prompt_tokens': 50, 'completion_tokens': 8192,
                             'total_tokens': 8242, 'reasoning_tokens': 8000}
    assert meta['content_length'] == len('FAKE_PRIVATE_BODY')
    assert all(value not in str(logs) + str(meta)
               for value in ('FAKE_PRIVATE_BODY', 'FAKE_PRIVATE_REASONING', 'FAKE_TEST_KEY'))


def test_empty_length_result_is_failed_in_game_status_instead_of_ready(monkeypatch):
    model, calls, _ = adapter(monkeypatch)
    game = GameAgent({'enable': True, 'provider': 'chatgpt', 'allow_network_llm': True}, model.get_tool_completion)
    game.control('resume')
    reply = game.respond('观众', '观察一下')
    events = game.status()['events']
    assert len(calls) == 1 and game.status()['actions_used'] == 0
    assert not any(item['event'] == 'reply_ready' for item in events)
    assert any(item['event'] == 'empty_reply' for item in events)
    assert any(item['event'] == 'turn_failed' for item in events)
    meta = next(item for item in events if item['event'] == 'model_result')
    assert meta['finish_reason'] == 'length' and meta['content_length'] == 0
    assert reply is not None and reply.text == '我这里卡了一下，先暂停游戏操作，稍后再继续。'
    assert len(model.get_chat_session('观众')['msg']) == 2
