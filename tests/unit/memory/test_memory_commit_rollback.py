"""Failed generations discard only their own input, preserving saved history."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from utils.gpt_model import chatgpt
from utils.runtime_store import RuntimeStore


@pytest.fixture
def conversation(monkeypatch, tmp_path):
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    store.save_turn('main', 'live', '观众', '相同问题', '已经保存的回答')
    monkeypatch.setattr(chatgpt, 'get_store', lambda: store)
    model = chatgpt.Chatgpt({}, {'preset': '公开测试角色',
        'memory': {'enabled': True, 'persist': True, 'max_turns': 4}})
    session = model.get_chat_session('观众')
    return model, store, session, deepcopy(session['msg'])


def test_sqlite_write_rejection_preserves_old_turn_and_allows_clean_retry(conversation):
    model, store, session, before = conversation
    model.chat_with_gpt = lambda *_: '本轮回答'
    store.execute('''CREATE TRIGGER reject_new_turn BEFORE INSERT ON conversation_turns
        BEGIN SELECT RAISE(ABORT, 'synthetic write rejection'); END''')

    assert model.get_gpt_resp('观众', '相同问题') is None
    assert session['msg'] == before
    assert store.conversation_history('main', 'live', '观众', 4) == [('相同问题', '已经保存的回答')]

    store.execute('DROP TRIGGER reject_new_turn')
    assert model.get_gpt_resp('观众', '重试问题') == '本轮回答'
    assert [item['content'] for item in session['msg'][2:]] == [
        '相同问题', '已经保存的回答', '重试问题', '本轮回答']
    assert len(store.conversation_history('main', 'live', '观众', 4)) == 2


def test_unexpected_model_exception_preserves_complete_old_history(conversation):
    model, _, session, before = conversation
    def fail(*_):
        raise RuntimeError('synthetic model failure')
    model.chat_with_gpt = fail
    assert model.get_gpt_resp('观众', '相同问题') is None
    assert session['msg'] == before


def test_logging_exception_after_commit_keeps_saved_question_and_answer(conversation, monkeypatch):
    model, store, session, before = conversation
    model.chat_with_gpt = lambda *_: '本轮回答'
    def fail(*_):
        raise RuntimeError('synthetic logger failure')
    monkeypatch.setattr(chatgpt.logger, 'info', fail)

    model.get_gpt_resp('观众', '本轮问题')
    assert session['msg'] == before + [{'role': 'user', 'content': '本轮问题'},
                                    {'role': 'assistant', 'content': '本轮回答'}]
    assert len(store.conversation_history('main', 'live', '观众', 4)) == 2


@pytest.mark.parametrize('missing', ['key', 'model'])
def test_stream_missing_configuration_discards_only_new_question(conversation, missing):
    model, _, session, before = conversation
    model.get_api_keys = lambda: [] if missing == 'key' else ['fake-key']
    if missing != 'model':
        model.data_chatgpt['model'] = 'mock'

    assert model.get_gpt_resp('观众', '相同问题', stream=True) is None
    assert session['msg'] == before


def test_stream_client_exception_preserves_complete_old_history(conversation, monkeypatch):
    model, _, session, before = conversation
    model.data_chatgpt['model'] = 'mock'
    model.data_openai['api'] = 'https://unused.invalid/v1'
    model.get_api_keys = lambda: ['fake-key']
    def fail(**_):
        raise RuntimeError('synthetic client failure')
    monkeypatch.setattr(chatgpt.openai, 'OpenAI', fail)

    assert model.get_gpt_resp('观众', '相同问题', stream=True) is None
    assert session['msg'] == before


def test_valid_stream_hands_pending_question_to_original_completion(conversation, monkeypatch):
    model, store, session, before = conversation
    model.data_chatgpt['model'] = 'mock'
    model.data_openai['api'] = 'https://unused.invalid/v1'
    model.get_api_keys = lambda: ['fake-key']
    chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='本轮回答'))])]
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: iter(chunks))),
                             close=lambda: None)
    monkeypatch.setattr(chatgpt.openai, 'OpenAI', lambda **_: client)

    assert list(model.get_gpt_resp('观众', '本轮问题', stream=True)) == chunks
    assert session['msg'] == before + [{'role': 'user', 'content': '本轮问题'}]
    assert model.add_assistant_msg_to_session('观众', '本轮回答') == {'ret': True}
    assert session['msg'][-1] == {'role': 'assistant', 'content': '本轮回答'}
    assert len(store.conversation_history('main', 'live', '观众', 4)) == 2


def test_stream_memory_write_rejection_removes_only_its_pending_input(conversation):
    model, store, session, before = conversation
    session['msg'].append({'role': 'user', 'content': '相同问题'})
    store.execute('''CREATE TRIGGER reject_new_turn BEFORE INSERT ON conversation_turns
        BEGIN SELECT RAISE(ABORT, 'synthetic write rejection'); END''')

    assert model.add_assistant_msg_to_session('观众', '本轮回答') == {'ret': False}
    assert session['msg'] == before
    assert len(store.conversation_history('main', 'live', '观众', 4)) == 1
