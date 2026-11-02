"""The original idle owner starts low priority model turns only while quiet."""
from types import SimpleNamespace
import asyncio
import ast
import copy
from pathlib import Path
import random
import threading

import pytest

from utils.my_handle import My_handle
from utils.runtime_control import RuntimeControl
from fakes import FakeConfig


@pytest.fixture
def autonomous(configure, monkeypatch):
    handle = configure({'game_agent': {'autonomy': {'enabled': True, 'interval_seconds': 5,
                                                   'goal': '自己观察画面并继续经营。'}},
                        'talk': {'username': '大鲸鱼'}})
    handle.runtime_control = RuntimeControl({})
    handle._last_input_at = 0
    handle._input_revision = 0
    calls, spoken = [], []
    state = {'enabled': True, 'mode': 'auto', 'epoch': 0, 'busy': False,
             'actions_used': 0, 'stalled_actions': 0, 'control_epoch': 0}
    def respond(*args, **kwargs):
        calls.append((args, kwargs))
        assert not kwargs['should_yield']()
        return SimpleNamespace(text='我看看店里的情况。', epoch=0)
    handle.game_agent = SimpleNamespace(enabled=True, status=lambda: dict(state), respond=respond)
    audio = SimpleNamespace(is_voice_busy=lambda: False)
    monkeypatch.setattr(My_handle, 'audio', audio)
    monkeypatch.setattr(handle, 'audio_synthesis_handle', spoken.append)
    return handle, calls, spoken, state


def test_quiet_tick_reuses_original_agent_memory_and_audio_path(autonomous):
    handle, calls, spoken, state = autonomous
    assert handle.maybe_autonomous_game_turn(now=10)
    assert len(calls) == len(spoken) == 1
    assert calls[0][0] == ('自主游戏', '自己观察画面并继续经营。')
    assert spoken[0]['game_epoch'] == state['epoch']
    assert spoken[0]['runtime_epoch'] == handle.runtime_control.epoch
    assert not handle.maybe_autonomous_game_turn(now=12)
    assert handle.maybe_autonomous_game_turn(now=16)
    assert calls[0][0][0] == calls[1][0][0]


@pytest.mark.parametrize('reason', ['disabled', 'interval', 'pending', 'voice', 'handler',
                                   'game_busy', 'manual', 'paused', 'estopped'])
def test_busy_or_ineligible_tick_never_calls_model(autonomous, monkeypatch, reason):
    handle, calls, spoken, state = autonomous
    if reason == 'disabled':
        handle.config.config['game_agent']['autonomy']['enabled'] = False
    elif reason == 'interval':
        handle._last_input_at = 9
    elif reason == 'pending':
        handle.runtime_control.admit({'content': '观众来了'})
    elif reason == 'voice':
        monkeypatch.setattr(My_handle.audio, 'is_voice_busy', lambda: True)
    elif reason == 'handler':
        handle.handle_lock.acquire()
    elif reason == 'game_busy':
        state['busy'] = True
    else:
        state['mode'] = reason
    try:
        assert not handle.maybe_autonomous_game_turn(now=10)
        assert not calls and not spoken
    finally:
        if reason == 'handler':
            handle.handle_lock.release()


@pytest.mark.parametrize('action', ['pause', 'estop'])
def test_global_control_blocks_autonomy_without_resuming_game(autonomous, action):
    handle, calls, spoken, state = autonomous
    handle.runtime_control.control(action)
    assert not handle.maybe_autonomous_game_turn(now=10)
    assert not calls and not spoken and state['mode'] == 'auto'


def test_new_human_input_yields_before_late_reply_enters_audio(autonomous):
    handle, calls, spoken, _ = autonomous
    def respond(*args, **kwargs):
        calls.append(1)
        handle._input_revision += 1
        assert kwargs['should_yield']()
        return SimpleNamespace(text='这句已经过时。', epoch=0)
    handle.game_agent.respond = respond
    assert handle.maybe_autonomous_game_turn(now=10)
    assert calls == [1] and not spoken


def test_repeated_stall_allows_one_model_diagnosis_then_waits_for_human_activity(autonomous):
    handle, calls, spoken, state = autonomous
    state['stalled_actions'] = 2
    assert handle.maybe_autonomous_game_turn(now=10)
    assert handle.maybe_autonomous_game_turn(now=20)
    assert '画面变化很小' in calls[1][0][1]
    assert not handle.maybe_autonomous_game_turn(now=30)
    handle._input_revision += 1
    assert handle.maybe_autonomous_game_turn(now=40)
    assert len(calls) == len(spoken) == 3
    assert calls[2][0][1] == calls[0][0][1]


def test_external_input_cancels_autonomous_epoch_before_stamping_human_message(autonomous):
    handle, _, _, state = autonomous
    handle.config.config['filter'] = {'comment_forget_duration': 300, 'comment_forget_reserve_num': 8}
    handle._autonomy_thread = -1
    handle._autonomy_cancel = threading.Event()
    def cancel():
        state['epoch'] += 1
    handle.game_agent.cancel_current_turn = cancel
    handle.runtime_control.min_interval = 0
    assert handle.process_data({'username': '观众', 'content': '我来了'}, 'comment')
    assert handle._autonomy_cancel.is_set()
    assert handle.timers['comment'].last_data[0]['_game_ingest_epoch'] == 1
    assert handle.process_data({'username': '另一观众', 'content': '我也来了'}, 'comment')
    assert handle.timers['comment'].last_data[1]['_game_ingest_epoch'] == 1
    assert state['mode'] == 'auto'


@pytest.mark.parametrize('section', ['game_agent', 'small_character'])
def test_original_idle_owner_runs_autonomy_when_legacy_copywriting_is_disabled(section):
    source = ast.parse(Path('src/main.py').read_text(encoding='utf-8'))
    target = next(node for node in ast.walk(source)
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == 'idle_time_task')
    calls = []
    async def sleep(delay):
        assert delay == 1
    def turn():
        calls.append('autonomy')
        raise asyncio.CancelledError
    namespace = {'config': FakeConfig({section: {'autonomy': {'enabled': True}},
                                       'idle_time_task': {'enable': False}}),
        'common': None, 'copy': copy, 'random': random,
        'logger': SimpleNamespace(info=lambda *_: None, debug=lambda *_: None),
        'asyncio': SimpleNamespace(sleep=sleep),
        'my_handle': SimpleNamespace(maybe_autonomous_game_turn=turn)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[target], type_ignores=[])),
                 'src/main.py', 'exec'), namespace)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(namespace['idle_time_task']())
    assert calls == ['autonomy']


def test_quiet_tick_runs_original_game_agent_without_a_viewer_step_command(autonomous):
    from utils.game_agent import GameAgent
    handle, _, spoken, _ = autonomous
    handle.config.config['game_agent']['autonomy']['goal'] = '自主规划一次本地演练。'
    game = handle.game_agent = GameAgent({'enable': True, 'step_seconds': .001})
    game.control('resume')
    assert handle.maybe_autonomous_game_turn(now=10)
    assert game.status()['runs_used'] == 1 and game.status()['model_requests'] == 3
    assert len(spoken) == 1 and spoken[0]['type'] == 'comment'
    assert spoken[0]['game_epoch'] == game.status()['epoch']


def test_human_arrival_interrupts_real_agent_before_late_autonomous_tool_executes(autonomous):
    from utils.game_agent import GameAgent
    handle, _, spoken, _ = autonomous
    handle.config.config['filter'] = {'comment_forget_duration': 300, 'comment_forget_reserve_num': 8}
    def complete(*_):
        visitor = threading.Thread(target=lambda: handle.process_data(
            {'username': '观众', 'content': '我来了'}, 'comment'))
        visitor.start()
        visitor.join(1)
        assert not visitor.is_alive()
        return {'role': 'assistant', 'tool_calls': [{'id': 'late-action', 'type': 'function',
            'function': {'name': 'game_play_stage', 'arguments': '{"stage":"1-7","runs":1}'}}]}
    game = handle.game_agent = GameAgent({'enable': True, 'step_seconds': .001}, complete)
    game.control('resume')
    assert handle.maybe_autonomous_game_turn(now=10)
    assert not spoken and game.status()['runs_used'] == 0
    assert game.status()['mode'] == 'auto' and game.status()['model_requests'] == 1
    assert handle.timers['comment'].last_data[0]['_game_ingest_epoch'] == game.status()['epoch']


def test_two_brains_share_idle_owner_and_use_separate_speaker_voice(autonomous):
    handle, calls, spoken, _ = autonomous
    small_calls = []
    handle.small_chatgpt = SimpleNamespace(get_gpt_resp=lambda *args, **kwargs: small_calls.append((args, kwargs)) or '我来补充一句。')
    handle.config.config['small_character'] = {'name': '小鲸鱼', 'autonomy': {'enabled': True},
        'speech': {'provider': 'edge-tts', 'voice': 'public-pet-voice', 'rate': '+8%'}}
    assert handle.maybe_autonomous_game_turn(now=10)
    assert handle.maybe_autonomous_game_turn(now=16)
    assert handle.maybe_autonomous_game_turn(now=22)
    assert len(calls) == 2 and len(small_calls) == 1
    assert [item.get('speaker', 'main') for item in spoken] == ['main', 'pet', 'main']
    assert spoken[1]['data']['voice'] == 'public-pet-voice'
    assert spoken[1]['tts_type'] == 'edge-tts' and 'game_epoch' not in spoken[1]
    assert small_calls[0][0][0] == '自主发言'
    assert '搭档最近说' in small_calls[0][0][1]


def test_small_brain_can_speak_during_game_takeover_without_game_actions(autonomous):
    handle, calls, spoken, state = autonomous
    state['mode'] = 'manual'
    handle.config.config['small_character'] = {'autonomy': {'enabled': True}}
    handle.small_chatgpt = SimpleNamespace(get_gpt_resp=lambda *_a, **_k: '我们聊聊刚才的话题。')
    assert handle.maybe_autonomous_game_turn(now=10)
    assert not calls and spoken[0]['speaker'] == 'pet' and state['mode'] == 'manual'


def test_pet_respects_45_second_interval_while_main_can_continue_every_15(autonomous):
    handle, calls, spoken, _ = autonomous
    handle.config.config['game_agent']['autonomy']['interval_seconds'] = 15
    handle.config.config['small_character'] = {'autonomy': {'enabled': True, 'interval_seconds': 45}}
    small_calls = []
    handle.small_chatgpt = SimpleNamespace(get_gpt_resp=lambda *_a, **_k: small_calls.append(1) or '我来补充。')
    for now in (15, 30, 45, 60, 75, 90):
        assert handle.maybe_autonomous_game_turn(now=now)
    assert [item.get('speaker', 'main') for item in spoken] == ['main', 'main', 'pet', 'main', 'main', 'pet']
    assert len(calls) == 4 and len(small_calls) == 2


def test_late_small_brain_reply_yields_without_speech_or_memory(autonomous):
    from utils.gpt_model.chatgpt import Chatgpt
    handle, calls, spoken, state = autonomous
    state['mode'] = 'manual'
    handle.config.config['small_character'] = {'autonomy': {'enabled': True}}
    handle.config.config['filter'] = {'comment_forget_duration': 300, 'comment_forget_reserve_num': 8}
    brain = handle.small_chatgpt = Chatgpt({}, {'preset': '公开小角色人设', 'character_id': 'pet'})
    brain.runtime_control = handle.runtime_control
    def cancel():
        state['epoch'] += 1
    handle.game_agent.cancel_current_turn = cancel
    def reply(*_):
        visitor = threading.Thread(target=lambda: handle.process_data({'username': '观众', 'content': '你好'}, 'comment'))
        visitor.start()
        visitor.join(1)
        assert not visitor.is_alive()
        return '这句已经过时。'
    brain.chat_with_gpt = reply
    assert handle.maybe_autonomous_game_turn(now=10)
    assert not calls and not spoken
    assert len(brain.get_chat_session('自主发言')['msg']) == 2


@pytest.mark.parametrize('cast,expected', [('main', ['main', 'main']), ('pet', ['pet', 'pet']),
                                         ('both', ['main', 'pet'])])
def test_autonomous_candidates_respect_visible_cast(autonomous, cast, expected):
    handle, calls, spoken, _ = autonomous
    handle.config.config['stage'] = {'cast': cast}
    handle.config.config['small_character'] = {'autonomy': {'enabled': True}}
    handle.small_chatgpt = SimpleNamespace(get_gpt_resp=lambda *_a, **_k: '我来聊聊。')
    assert handle.maybe_autonomous_game_turn(now=10)
    assert handle.maybe_autonomous_game_turn(now=16)
    assert [item.get('speaker', 'main') for item in spoken] == expected
    if cast == 'pet':
        assert not calls


@pytest.mark.parametrize('failure', ['turn_failed', 'missing_result'])
def test_automatic_failure_never_speaks_or_retries_on_viewer_activity(autonomous, failure):
    handle, calls, spoken, state = autonomous
    state['events'] = []
    def fail(*args, **kwargs):
        calls.append(1)
        state['events'].append({'event': 'model_request', 'at': len(calls) * 2})
        if failure == 'turn_failed':
            state['events'].append({'event': 'turn_failed', 'at': len(calls) * 2 + 1, 'error': 'ValueError'})
            return SimpleNamespace(text='我这里卡了一下，稍后再继续。', epoch=state['epoch'])
        return None
    handle.game_agent.respond = fail
    assert handle.maybe_autonomous_game_turn(now=10)
    assert not spoken and handle._autonomy_state['last_reason'] == 'failed'
    assert not handle.maybe_autonomous_game_turn(now=30)
    handle._input_revision += 1  # Viewer comments and gifts cannot clear a technical failure.
    state['epoch'] += 1  # Cancelling another automatic turn also is not operator authorization.
    assert not handle.maybe_autonomous_game_turn(now=50)
    assert calls == [1]
    state['epoch'] += 1  # Explicit operator control opens a new context.
    state['control_epoch'] += 1
    assert handle.maybe_autonomous_game_turn(now=70)
    assert calls == [1, 1] and not spoken
    handle.config.config['game_agent']['autonomy']['goal'] = '换一个经营目标。'
    handle.game_agent.respond = lambda *_a, **_k: SimpleNamespace(text='现在可以继续了。', epoch=state['epoch'])
    assert handle.maybe_autonomous_game_turn(now=90)
    assert len(spoken) == 1 and handle._autonomy_state['last_reason'] == 'completed'


def test_small_automatic_error_is_quiet_and_does_not_repeat(autonomous):
    handle, _, spoken, _ = autonomous
    handle.config.config['stage'] = {'cast': 'pet'}
    handle.config.config['small_character'] = {'autonomy': {'enabled': True}}
    calls = []
    handle.small_chatgpt = SimpleNamespace(get_gpt_resp=lambda *_a, **_k: calls.append(1))
    assert handle.maybe_autonomous_game_turn(now=10)
    assert handle._autonomy_state['last_reason'] == 'failed' and not spoken
    handle._input_revision += 1
    assert not handle.maybe_autonomous_game_turn(now=30)
    assert calls == [1]


def test_diagnosis_fresh_frame_progress_does_not_inherit_an_old_stall_lock(autonomous):
    handle, calls, spoken, state = autonomous
    state.update(stalled_actions=2, observation_signature='old-frame', latest_frame_change=0.0)
    assert handle.maybe_autonomous_game_turn(now=10)
    assert handle._autonomy_state['needs_diagnosis']
    def inspect(*args, **kwargs):
        calls.append((args, kwargs))
        state.update(observation_signature='new-frame', latest_frame_change=.2)
        return SimpleNamespace(text='现在画面有变化了。', epoch=state['epoch'])
    handle.game_agent.respond = inspect
    assert handle.maybe_autonomous_game_turn(now=20)
    assert handle._autonomy_state['blocked_at'] is None
    assert not handle._autonomy_state['needs_diagnosis']
    assert handle.maybe_autonomous_game_turn(now=30)
