"""The real adapter uses local fixtures and a fake completion, never a network model."""
import json
import hashlib
from pathlib import Path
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


def test_fixed_right_click_targets_only_the_owned_gamescope_backend(backend):
    backend.state['backend'] = 'isolated_gamescope'
    result = backend.execute('game_right_click', {'x': 4, 'y': 5})
    assert backend.requests[-1] == ('right_click', {'state_dir': None, 'x': 4, 'y': 5})
    assert result['operation'] == 'game_right_click' and result['game_result'] == 'unverified'
    backend.state['backend'] = 'isolated_xephyr'
    with pytest.raises(RuntimeError, match='Gamescope'):
        backend.execute('game_right_click', {'x': 4, 'y': 5})
    assert [op for op, _ in backend.requests].count('right_click') == 1
    with pytest.raises(ValueError):
        backend.execute('game_right_click', {'x': 4, 'y': 5, 'button': 'left'})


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


def test_validated_game_frames_get_private_hash_sequence_without_changing_action_arguments(backend):
    backend.execute('game_observe', {})
    expected = hashlib.sha256((Path(backend.state['state_dir'])/'view-0.png').read_bytes()).hexdigest()
    assert backend.frame_sha256 == expected and backend.frame_sequence == 1
    arguments = {'fromX': 1, 'fromY': 2, 'toX': 7, 'toY': 8}
    backend.execute('game_drag', arguments)
    assert backend.frame_sha256 == expected and backend.frame_sequence == 2
    assert backend.requests[-1] == ('drag', {'state_dir': None, **arguments})
    assert arguments == {'fromX': 1, 'fromY': 2, 'toX': 7, 'toY': 8}
    with pytest.raises(ValueError):
        backend.execute('game_click', {'x': 16, 'y': 0})
    assert backend.frame_sequence == 2  # Invalid coordinates never authorize a new action/frame.


def test_replaced_game_session_cannot_receive_an_action_planned_from_the_previous_frame(backend,tmp_path):
    backend.execute('game_observe',{})
    previous=backend.frame_session_id
    backend.state['state_dir']=str(tmp_path/'new-private-session')
    assert module.game_session_id(backend.state)!=previous
    operations=len(backend.requests)
    with pytest.raises(RuntimeError,match='会话已更换'):
        backend.execute('game_click',{'x':4,'y':5})
    assert backend.requests[operations:]==[('status',{'state_dir':None})]
    assert backend.frame_session_id==previous and backend.frame_sequence==1
