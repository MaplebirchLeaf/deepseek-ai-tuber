"""Rejected text never becomes a model turn, durable memory, or agent reply."""
from types import SimpleNamespace

import pytest

from utils.game_agent import GameAgent
from utils.gpt_model.chatgpt import Chatgpt
from utils.music_agent import MusicAgent
from utils.runtime_store import RuntimeStore


PRIVATE = 'FAKE_PRIVATE_BROADCAST_SENTINEL'


class SentinelGuard:
    def check(self, text):
        return SimpleNamespace(allowed=isinstance(text, str) and PRIVATE not in text,
                               reason='private' if PRIVATE in str(text) else 'allowed')

    def filter(self, text):
        return text if self.check(text).allowed else None


@pytest.fixture
def guarded(monkeypatch, tmp_path):
    from utils.gpt_model import chatgpt
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    monkeypatch.setattr(chatgpt, 'get_store', lambda: store)
    adapter = Chatgpt({}, {'preset': '公开主播人设', 'memory': {'persist': True}})
    adapter.broadcast_guard = SentinelGuard()
    return adapter, store


@pytest.mark.parametrize('source', ['model', 'quick'])
def test_blocked_answer_is_not_returned_or_saved_and_drops_pending_question(guarded, source):
    model, store = guarded
    calls = []
    model.chat_with_gpt = lambda messages: calls.append(messages) or PRIVATE
    if source == 'quick':
        model.memory['quick_replies']['你好'] = PRIVATE
    assert model.get_gpt_resp('观众', '你好') is None
    assert model.broadcast_blocked
    assert len(calls) == (source == 'model')
    assert len(model.get_chat_session('观众')['msg']) == 2
    assert not store.conversation_history('main', 'live', '观众', 12)


@pytest.mark.parametrize('stream', [False, True])
def test_blocked_input_never_calls_model_or_enters_a_session(guarded, stream):
    model, store = guarded
    model.chat_with_gpt = lambda *_: pytest.fail('blocked input must stay local')
    assert model.get_gpt_resp('观众', PRIVATE, stream=stream) is None
    assert model.broadcast_blocked
    assert model.request_count == 0
    assert not model.sessions
    assert not store.conversation_history('main', 'live', '观众', 12)


def test_history_restore_and_existing_cache_remove_whole_rejected_turns(guarded):
    model, store = guarded
    store.save_turn('main', 'live', '观众', '旧问题', PRIVATE)
    store.save_turn('main', 'live', '观众', '正常问题', '正常回答')
    session = model.get_chat_session('观众')
    assert [item['content'] for item in session['msg'][2:]] == ['正常问题', '正常回答']
    session['msg'].extend([{'role': 'user', 'content': PRIVATE},
                           {'role': 'assistant', 'content': '不应孤立保留的回答'}])
    context = model.get_tool_context('观众')
    assert [item['content'] for item in context[2:]] == ['正常问题', '正常回答']
    assert PRIVATE not in str(session)


def test_tool_memory_rejects_input_or_output_and_returns_explicit_false(guarded):
    model, store = guarded
    assert model.remember_tool_turn('观众', '问题', PRIVATE) is False
    assert model.remember_tool_turn('观众', PRIVATE, '回答') is False
    assert not model.sessions
    assert not store.conversation_history('main', 'live', '观众', 12)
    assert model.remember_tool_turn('观众', '正常问题', '正常回答') is True


def test_safe_nickname_and_public_provider_name_still_work_after_rejection(guarded):
    model, store = guarded
    model.chat_with_gpt = lambda *_: PRIVATE
    assert model.get_gpt_resp('大肥鱼', '你好') is None
    model.chat_with_gpt = lambda *_: '我叫大肥鱼，可以聊聊 DeepSeek。'
    assert model.get_gpt_resp('大肥鱼', '聊聊 DeepSeek') == '我叫大肥鱼，可以聊聊 DeepSeek。'
    assert not model.broadcast_blocked
    assert len(store.conversation_history('main', 'live', '大肥鱼', 12)) == 1


@pytest.mark.parametrize('input_text,output_text', [(PRIVATE, '正常回答'), ('正常问题', PRIVATE)])
def test_game_agent_rejects_before_model_or_before_final_memory(guarded, input_text, output_text):
    model, store = guarded
    calls = []
    def complete(self, *_):
        calls.append(1)
        return {'role': 'assistant', 'content': output_text}
    agent = GameAgent({'enable': True}, complete.__get__(model, Chatgpt))
    agent.control('resume')
    assert agent.respond('观众', input_text) is None
    assert len(calls) == (input_text != PRIVATE)
    assert not store.conversation_history('main', 'live', '观众', 12)
    assert PRIVATE not in str(model.sessions)


def test_game_agent_honors_memory_commit_refusal(guarded):
    model, _ = guarded
    model.remember_tool_turn = lambda *_: False
    def complete(self, *_):
        return {'role': 'assistant', 'content': '原本正常的回答'}
    agent = GameAgent({'enable': True}, complete.__get__(model, Chatgpt))
    agent.control('resume')
    assert agent.respond('观众', '问题') is None


def test_plain_chat_honors_memory_commit_refusal(guarded):
    model, _ = guarded
    model.chat_with_gpt = lambda *_: '正常回复'
    model._save_turn = lambda *_: False
    assert model.get_gpt_resp('观众', '问题') is None
    assert len(model.get_chat_session('观众')['msg']) == 2


@pytest.mark.parametrize('source', ['input', 'model', 'quick'])
def test_music_agent_rejects_without_persisting_or_returning_text(guarded, source):
    model, store = guarded
    calls = []
    if source == 'quick':
        model.memory['quick_replies']['你好'] = PRIVATE
    agent = MusicAgent({'enable': True}, SimpleNamespace(), model,
        lambda *_: calls.append(1) or {'role': 'assistant', 'content': PRIVATE})
    assert agent.respond('观众', PRIVATE if source == 'input' else '你好') is None
    assert len(calls) == (source == 'model')
    assert not store.conversation_history('main', 'live', '观众', 12)
    assert PRIVATE not in str(model.sessions)


def test_music_agent_honors_memory_commit_refusal(guarded):
    model, _ = guarded
    model.remember_tool_turn = lambda *_: False
    agent = MusicAgent({'enable': True}, SimpleNamespace(), model,
        lambda *_: {'role': 'assistant', 'content': '正常回复'})
    assert agent.respond('观众', '问题') is None


def test_stream_checks_the_complete_text_before_returning_any_chunks(guarded, monkeypatch):
    from utils.gpt_model import chatgpt
    model, store = guarded
    model.data_chatgpt['model'] = 'mock'
    model.data_openai['api'] = 'https://mock.invalid/v1'
    model.get_api_keys = lambda: ['fake-local-key']
    chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part))])
              for part in (PRIVATE[:12], PRIVATE[12:])]
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: iter(chunks))),
                             close=lambda: None)
    monkeypatch.setattr(chatgpt.openai, 'OpenAI', lambda **_: client)
    assert model.get_gpt_resp('观众', '正常问题', stream=True) is None
    assert model.broadcast_blocked and model.request_count == 1
    assert len(model.get_chat_session('观众')['msg']) == 2
    assert not store.conversation_history('main', 'live', '观众', 12)


def test_game_tool_error_is_sanitized_before_followup_context_or_operator_events():
    messages = []
    def complete(history, _):
        messages.append(str(history))
        if len(messages) == 1:
            return {'role': 'assistant', 'tool_calls': [{'id': 'observe', 'type': 'function',
                'function': {'name': 'game_observe', 'arguments': '{}'}}]}
        return {'role': 'assistant', 'content': '这一步没有完成。'}
    agent = GameAgent({'enable': True}, complete)
    agent.broadcast_guard = SentinelGuard()
    agent._execute = lambda *_a, **_k: {'ok': False, 'error': PRIVATE}
    agent.control('resume')
    assert agent.respond('观众', '观察一下').text == '这一步没有完成。'
    assert PRIVATE not in str(messages) + str(agent.status())


@pytest.mark.parametrize('method', ['chat_with_gpt', 'get_tool_completion', 'create_completion'])
def test_low_level_completion_entry_cannot_send_private_user_text(guarded, method):
    model, _ = guarded
    messages = [{'role': 'system', 'content': '保留系统提示词作为内部约束。'},
                {'role': 'user', 'content': PRIVATE}]
    if method == 'create_completion':
        result = model.create_completion(SimpleNamespace(), messages=messages)
    elif method == 'get_tool_completion':
        result = model.get_tool_completion(messages, [])
    else:
        result = model.chat_with_gpt(messages)
    assert result is None and model.broadcast_blocked
    assert model.request_count == 0


@pytest.mark.parametrize('answer', ['DeepSeek-chan', 'temperature: 0.6', '后台配置内容'])
def test_default_policy_rejects_private_alias_and_internal_answers_before_memory(answer):
    model = Chatgpt({}, {'preset': '公开主播人设'})
    model.chat_with_gpt = lambda *_: answer
    assert model.get_gpt_resp('大鲸鱼', '你好') is None
    assert model.broadcast_blocked
    assert len(model.get_chat_session('大鲸鱼')['msg']) == 2
