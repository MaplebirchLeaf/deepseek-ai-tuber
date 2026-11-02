"""Independent autonomous dialogue yields without committing a late reply."""
from types import SimpleNamespace

from utils.gpt_model.chatgpt import Chatgpt


def test_human_priority_prevents_model_call_and_session_creation():
    model = Chatgpt({}, {'preset': '公开角色人设'})
    model.chat_with_gpt = lambda *_: (_ for _ in ()).throw(AssertionError('must stay local'))
    assert model.get_gpt_resp('自主发言', '自然回应。', should_yield=lambda: True) is None
    assert not model.sessions


def test_late_autonomous_reply_does_not_enter_memory_and_guard_does_not_leak_to_next_turn():
    model = Chatgpt({}, {'preset': '公开角色人设'})
    pending, saved = [], []
    model.memory_store = SimpleNamespace(conversation_history=lambda *_: [], save_turn=lambda *args: saved.append(args))
    def reply(*_):
        pending.append('人工输入')
        return '这句已经过时。'
    model.chat_with_gpt = reply
    assert model.get_gpt_resp('自主发言', '自然回应。', should_yield=lambda: bool(pending)) is None
    assert not saved and len(model.get_chat_session('自主发言')['msg']) == 2
    model.chat_with_gpt = lambda *_: '这是新回复。'
    assert model.get_gpt_resp('观众', '你好') == '这是新回复。'
    assert len(saved) == 1
