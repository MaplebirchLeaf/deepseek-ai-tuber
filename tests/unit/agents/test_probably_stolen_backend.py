"""The real adapter uses local fixtures and a fake completion, never a network model."""
import json
import struct
import threading
import zlib

import pytest

from utils import probably_stolen_backend as module
from utils.game_agent import GameAgent


@pytest.fixture
def backend(tmp_path):
    image = tmp_path / 'view-0.png'
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    image.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 16, 16, 8, 2, 0, 0, 0))
        + chunk(b'IDAT', zlib.compress((b'\0' + b'\xff' * 48) * 16)) + chunk(b'IEND', b''))
    requests = []
    state = {'app_id': 4348910, 'simulated': False, 'running': True, 'mode': 'running',
             'state_dir': str(tmp_path), 'width': 16, 'height': 16}
    def client(op, **parameters):
        requests.append((op, parameters))
        if op == 'status':
            return state
        if op == 'estop':
            state['running'] = False
            return {'stopped': True}
        return {'image_path': str(image), 'width': 16, 'height': 16,
                'delivery': {'effect': 'Unverifiable'}}
    instance = module.ProbablyStolenBackend(client=client)
    instance.requests, instance.state = requests, state
    return instance


def test_real_frame_is_attached_to_user_only_and_only_latest_is_kept(backend):
    result = backend.execute('game_observe', {})
    assert result['simulated'] is False and result['game_result'] == 'unverified'
    assert 'image_path' not in result
    messages = [{'role': 'system', 'content': 'persona'}]
    backend.attach_image(messages)
    moved = backend.execute('game_move', {'x': 4, 'y': 5})
    assert moved['parameters'] == {'x': 4, 'y': 5}
    backend.attach_image(messages)
    images = [(m['role'], part) for m in messages if isinstance(m.get('content'), list)
              for part in m['content'] if part['type'] == 'image_url']
    assert len(images) == 1 and images[0][0] == 'user'
    assert images[0][1]['image_url']['url'].startswith('data:image/png;base64,')


def test_inspection_is_read_only_and_retains_global_coordinate_origin(backend):
    backend.execute('game_observe', {})
    signature = backend.observation_signature
    result = backend.execute('game_inspect', {'x': 2, 'y': 3, 'width': 8, 'height': 6})
    assert backend.requests[-1] == ('observe', {'state_dir': None})
    assert result['view_origin'] == {'x': 2, 'y': 3, 'width': 8, 'height': 6}
    assert result['visual_change'] == 0 and backend.observation_signature == signature
    messages = []
    backend.attach_image(messages)
    assert '全图' in messages[-1]['content'][0]['text']
    assert 'image_path' not in json.dumps(result)


@pytest.mark.parametrize('region', [
    {'x': 12, 'y': 0, 'width': 8, 'height': 6},
    {'x': 0, 'y': 12, 'width': 8, 'height': 6},
    {'x': 0, 'y': 0, 'width': 0, 'height': 6},
    {'x': True, 'y': 0, 'width': 8, 'height': 6},
])
def test_inspection_rejects_outside_regions_before_reading_pixels(backend, region):
    with pytest.raises(ValueError):
        backend.execute('game_inspect', region)
    assert [op for op, _ in backend.requests] == ['status']


@pytest.mark.parametrize('name,args', [
    ('shell', {'command': 'anything'}), ('game_click', {'x': True, 'y': 1}),
    ('game_click', {'x': 16, 'y': 0}), ('game_move', {'x': 1, 'y': 1, 'display': ':0'}),
    ('game_drag', {'fromX': 1, 'fromY': 1, 'toX': -1, 'toY': 1}),
])
def test_invalid_action_never_reaches_driver(backend, name, args):
    with pytest.raises(ValueError):
        backend.execute(name, args)
    assert all(op == 'status' for op, _ in backend.requests)


def test_wrong_app_or_foreign_screenshot_is_not_sent(backend, tmp_path):
    backend.state['app_id'] = 1
    with pytest.raises(RuntimeError, match='会话未运行'):
        backend.execute('game_observe', {})
    backend.state['app_id'] = 4348910
    backend.state['state_dir'] = str(tmp_path / 'other-session')
    with pytest.raises(RuntimeError, match='不属于'):
        backend.execute('game_observe', {})


def make_agent(monkeypatch, backend, complete, **changes):
    monkeypatch.setattr(module, 'ProbablyStolenBackend', lambda *_: backend)
    config = dict(enable=True, backend='probably_stolen', provider='chatgpt',
                  allow_network_llm=True, allow_vision=True, session_action_limit=1)
    config.update(changes)
    return GameAgent(config, complete)


def tool(identifier, name='game_click'):
    return {'role': 'assistant', 'reasoning_content': 'fixture', 'tool_calls': [
        {'id': identifier, 'type': 'function', 'function': {
            'name': name, 'arguments': json.dumps({'x': 4, 'y': 5})}}]}


def test_original_agent_sends_frame_executes_once_and_preserves_tool_protocol(monkeypatch, backend):
    calls = []
    answers = iter([tool('one'), tool('two'), {'role': 'assistant', 'content': '需要检查结果。'}])
    def complete(messages, tools):
        calls.append(json.loads(json.dumps(messages)))
        return next(answers)
    agent = make_agent(monkeypatch, backend, complete)
    assert not backend.requests  # Configuration does not connect or activate an Agent.
    agent.control('resume')
    reply = agent.respond('主人', '尝试一下')
    assert reply.text == '需要检查结果。'
    assert [op for op, _ in backend.requests].count('click') == 1
    assert agent.status()['actions_used'] == 1 and agent.status()['simulated'] is False
    assert all(sum(part['type'] == 'image_url' for m in turn if isinstance(m.get('content'), list)
                   for part in m['content']) == 1 for turn in calls)
    assert [json.loads(m['content'])['ok'] for m in calls[-1] if m['role'] == 'tool'] == [True, False]
    assert 'base64' not in json.dumps(agent.status())
    agent.control('reset')
    assert agent.status()['actions_used'] == 1
    agent.control('estop')
    assert backend.requests[-1][0] == 'estop' and not backend.state['running']


def test_takeover_discards_late_vision_action_and_speech(monkeypatch, backend):
    entered, release = threading.Event(), threading.Event()
    def complete(*_):
        entered.set()
        assert release.wait(2)
        return tool('late')
    agent = make_agent(monkeypatch, backend, complete)
    agent.control('resume')
    replies = []
    worker = threading.Thread(target=lambda: replies.append(agent.respond('主人', '看看')))
    worker.start()
    assert entered.wait(1)
    agent.control('takeover')
    release.set()
    worker.join(2)
    assert replies == [None]
    assert 'click' not in [op for op, _ in backend.requests]


def test_real_game_requires_explicit_network_and_vision_authorization(monkeypatch, backend):
    with pytest.raises(ValueError, match='视觉模型'):
        make_agent(monkeypatch, backend, lambda *_: None, allow_vision=False)
    with pytest.raises(ValueError, match='尚未授权'):
        make_agent(monkeypatch, backend, lambda *_: None, allow_network_llm=False)


def test_real_game_requires_a_new_frame_before_deciding_each_action(monkeypatch, backend):
    response = tool('one')
    response['tool_calls'] += tool('two')['tool_calls']
    agent = make_agent(monkeypatch, backend, lambda *_: response)
    agent.control('resume')
    reply = agent.respond('主人', '试一下')
    assert reply.text == '' and reply.speak is False
    assert any(event['event'] == 'turn_limit' for event in agent.status()['events'])
    assert [op for op, _ in backend.requests] == ['status', 'observe']


def test_control_changed_during_local_status_prevents_input(monkeypatch, backend):
    client = backend.client
    current = True
    def change(op, **kwargs):
        nonlocal current
        result = client(op, **kwargs)
        current = False
        return result
    backend.client = change
    with pytest.raises(ValueError, match='人工控制已改变'):
        backend.execute('game_click', {'x': 4, 'y': 5}, is_current=lambda: current)
    assert [op for op, _ in backend.requests] == ['status']


def test_unmapped_game_stops_before_model_or_input(monkeypatch, backend):
    client = backend.client
    backend.client = lambda op, **kwargs: client(op, **kwargs) if op == 'status' else {'ready': False}
    def complete(*_):
        pytest.fail('An unready game frame must never reach a network model')
    agent = make_agent(monkeypatch, backend, complete)
    agent.control('resume')
    reply = agent.respond('主人', '开始')
    assert reply.text == '我这里卡了一下，先暂停游戏操作，稍后再继续。'
    assert any(event['event'] == 'turn_failed' for event in agent.status()['events'])
    assert agent.status()['model_requests'] == 0
    assert backend.latest_image is None


class BudgetAdapter:
    def __init__(self, limit):
        self.limit, self.reservations, self.requests = limit, 0, 0

    def reserve_request(self):
        self.reservations += 1
        if self.limit <= 0:
            return False
        self.limit -= 1
        return True

    def complete(self, *_):
        self.requests += 1
        return {'role': 'assistant', 'content': '画面已读取，等待下一步。'}


def test_shared_adapter_budget_denial_never_calls_completion(monkeypatch, backend):
    adapter = BudgetAdapter(0)
    agent = make_agent(monkeypatch, backend, adapter.complete)
    agent.control('resume')
    agent.respond('主人', '观察一下')
    assert adapter.reservations == 1 and adapter.requests == 0
    assert agent.status()['model_requests'] == 0


def test_shared_budget_is_retained_across_agent_reset_and_own_cap_still_applies(monkeypatch, backend):
    adapter = BudgetAdapter(1)
    agent = make_agent(monkeypatch, backend, adapter.complete)
    agent.control('resume')
    agent.respond('主人', '先看看')
    agent.control('reset')
    agent.control('resume')
    agent.respond('主人', '再看看')
    assert adapter.requests == 1 and adapter.reservations == 2
    assert agent.status()['model_requests'] == 1
    agent.MAX_MODEL_REQUESTS = 1
    agent.respond('主人', '达到工具侧上限后也别再请求')
    assert adapter.requests == 1 and adapter.reservations == 2


@pytest.fixture
def memory_adapter(monkeypatch, tmp_path):
    from copy import deepcopy
    from utils.gpt_model import chatgpt
    from utils.runtime_store import RuntimeStore

    store = RuntimeStore(tmp_path / 'memory.db', tmp_path)
    monkeypatch.setattr(chatgpt, 'get_store', lambda: store)
    def complete(self, messages, _tools):
        self.received.append(deepcopy(messages))
        answer = self.answers.pop(0)
        return answer() if callable(answer) else answer
    monkeypatch.setattr(chatgpt.Chatgpt, 'get_tool_completion', complete)
    adapter = chatgpt.Chatgpt({}, {
        'preset': '原角色人设', 'character_id': 'original-role', 'channel': 'original-channel',
        'memory': {'enabled': True, 'persist': True, 'facts': '人工长期事实', 'max_turns': 2}})
    adapter.received, adapter.answers = [], []
    return adapter, store


def test_game_reuses_role_facts_history_and_persists_only_final_text(monkeypatch, backend, memory_adapter):
    from utils.gpt_model.chatgpt import Chatgpt
    from utils.common import Common

    monkeypatch.setattr(Common, 'get_bj_time', lambda self, *args: '2026-11-02 12:00:00')

    adapter, store = memory_adapter
    store.save_turn('original-role', 'original-channel', '同一观众', '原问题', '原回答')
    adapter.answers = [tool('memory-click'), {
        'role': 'assistant', 'content': '已观察结果，仍需核实。', 'reasoning_content': '不能入库的推理'}]
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    reply = agent.respond('同一观众', '看看这件商品', preset='调用方旧预设')

    sent = json.dumps(adapter.received[0], ensure_ascii=False)
    assert all(value in sent for value in ('原角色人设', '人工长期事实', '原问题', '原回答'))
    history = store.conversation_history('original-role', 'original-channel', '同一观众', 12)
    assert history == [('原问题', '原回答'), ('看看这件商品', reply.text)]
    restored = Chatgpt({}, adapter.data_chatgpt).get_chat_session('同一观众')['msg']
    assert restored[-2:] == [{'role': 'user', 'content': '看看这件商品'},
                             {'role': 'assistant', 'content': reply.text}]
    assert not any(value in json.dumps(restored) for value in ('base64', 'tool_call', 'reasoning_content'))
    assert adapter.get_chat_session('同一观众')['msg'] == restored
    assert not store.conversation_history('pet', 'original-channel', '同一观众', 12)
    assert not store.conversation_history('original-role', 'another-channel', '同一观众', 12)
    assert not store.conversation_history('original-role', 'original-channel', '另一观众', 12)


@pytest.mark.parametrize('action', ['pause', 'estop'])
def test_game_cancellation_never_saves_late_reply(monkeypatch, backend, memory_adapter, action):
    adapter, store = memory_adapter
    entered, release = threading.Event(), threading.Event()
    def delayed():
        entered.set()
        assert release.wait(2)
        return {'role': 'assistant', 'content': '迟到解说'}
    adapter.answers = [delayed]
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    replies = []
    worker = threading.Thread(target=lambda: replies.append(agent.respond('同一观众', '旧游戏问题')))
    worker.start()
    assert entered.wait(1)
    try:
        agent.control(action)
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive() and replies == [None]
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)
    assert len(adapter.get_chat_session('同一观众')['msg']) == 2


@pytest.mark.parametrize('action', ['pause', 'estop'])
def test_runtime_generation_cancels_game_memory_even_when_game_epoch_is_unchanged(
        monkeypatch, backend, memory_adapter, action):
    from utils.runtime_control import RuntimeControl

    adapter, store = memory_adapter
    runtime = adapter.runtime_control = RuntimeControl({})
    entered, release = threading.Event(), threading.Event()
    def delayed():
        entered.set()
        assert release.wait(2)
        return {'role': 'assistant', 'content': '旧聊天代次回复'}
    adapter.answers = [delayed]
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    epoch, replies = runtime.capture({}), []
    worker = threading.Thread(target=lambda: replies.append(agent.respond(
        '同一观众', '旧聊天问题', runtime=runtime, runtime_epoch=epoch)))
    worker.start()
    assert entered.wait(1)
    try:
        runtime.control(action)  # Deliberately no handle: test the independent runtime guard.
        if action == 'estop':
            runtime.control('reset')
        runtime.control('resume')
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive() and replies == [None]
    assert agent.status()['mode'] == 'auto'
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)


def test_game_memory_obeys_disabled_memory_and_persistence(monkeypatch, backend, memory_adapter):
    from utils.gpt_model.chatgpt import Chatgpt

    adapter, store = memory_adapter
    adapter.memory['persist'] = False
    adapter.memory_store = None
    adapter.answers = [{'role': 'assistant', 'content': '本机临时记忆'}] * 2
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    agent.respond('同一观众', '临时问题')
    agent.respond('同一观众', '继续')
    assert '临时问题' in json.dumps(adapter.received[1], ensure_ascii=False)
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)
    assert len(Chatgpt({}, adapter.data_chatgpt).get_chat_session('同一观众')['msg']) == 2

    adapter.memory['enabled'] = False
    adapter.sessions.clear()
    adapter.answers = [{'role': 'assistant', 'content': '不留会话'}]
    agent.respond('同一观众', '不保留的问题')
    assert not adapter.sessions
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)


def test_game_never_recaptures_a_stale_runtime_generation(monkeypatch, backend, memory_adapter):
    from utils.runtime_control import RuntimeControl

    adapter, store = memory_adapter
    runtime = RuntimeControl({})
    epoch = runtime.capture({})
    runtime.control('pause')
    runtime.control('resume')
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    assert agent.respond('同一观众', '已过期的问题', runtime=runtime, runtime_epoch=epoch) is None
    assert not adapter.received and not backend.requests
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)


def test_runtime_guard_checks_again_at_memory_commit(monkeypatch, backend, memory_adapter):
    from utils.runtime_control import RuntimeControl

    adapter, store = memory_adapter
    runtime = RuntimeControl({})
    guard = runtime.guard_generation
    def cancel_at_commit(epoch, save):
        runtime.control('pause')
        return guard(epoch, save)
    monkeypatch.setattr(runtime, 'guard_generation', cancel_at_commit)
    adapter.answers = [{'role': 'assistant', 'content': '即将入库的旧回复'}]
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    assert agent.respond('同一观众', '提交前暂停', runtime=runtime) is None
    assert len(adapter.received) == 1
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)


def test_waiting_for_original_conversation_lock_does_not_revive_old_game_epoch(
        monkeypatch, backend, memory_adapter):
    adapter, store = memory_adapter
    lock, waiting = threading.RLock(), threading.Event()
    class ConversationLock:
        def __enter__(self):
            waiting.set()
            return lock.__enter__()

        def __exit__(self, *args):
            return lock.__exit__(*args)
    adapter.turn_lock = ConversationLock()
    adapter.answers = [{'role': 'assistant', 'content': '不应生成的回复'}]
    agent = make_agent(monkeypatch, backend, adapter.get_tool_completion)
    agent.control('resume')
    replies = []
    with lock:
        worker = threading.Thread(target=lambda: replies.append(agent.respond('同一观众', '等待会话的问题')))
        worker.start()
        assert waiting.wait(1)
        agent.control('takeover')
        agent.control('resume')
    worker.join(2)
    assert not worker.is_alive() and replies == [None]
    assert not adapter.received and not backend.requests
    assert not store.conversation_history('original-role', 'original-channel', '同一观众', 12)
