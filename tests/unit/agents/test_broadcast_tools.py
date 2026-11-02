from types import SimpleNamespace
import json

import pytest

from utils.audio_handle.playback_stream import PlaybackStream
from utils.broadcast_guard import BroadcastGuard
from utils.broadcast_tools import BroadcastTools
from utils.game_agent import GameAgent


@pytest.fixture
def controls():
    streams = [PlaybackStream(0), PlaybackStream(3)]
    audio = SimpleNamespace(mixer_normal=streams[0], mixer_song=streams[1],
        broadcast_guard=BroadcastGuard(), get_audio_info=lambda: {'wait_play_audio_num': 0})
    calls = []
    songs = SimpleNamespace(status=lambda: {'available': True, 'enabled': True, 'queued_count': 0},
                            control=lambda action: calls.append(action) or {},
                            request=lambda keyword, username: calls.append(keyword) or {})
    config = SimpleNamespace(get=lambda *keys: True if keys[-1]=='enable' else 'http://127.0.0.1:5500')
    common = SimpleNamespace(notify_stage=lambda *args: calls.append(args) or True)
    result = BroadcastTools(songs, audio, common, config, SimpleNamespace(get_tool_completion=lambda *_: None))
    return result, streams, calls


def test_live_gain_survives_music_ducking_and_changes_only_its_stream(controls):
    live, (voice, music), _ = controls
    levels = []
    music._channel = SimpleNamespace(set_volume=levels.append)
    assert live.execute('broadcast_mix', {'channel':'music','percent':50}, '鲸鱼')['ok']
    music.set_volume(.35); music.set_volume(.1); music.set_volume(.35)
    assert levels[-3:] == [.175, .05, .175]
    assert voice.gain_status()['percent'] == 100


@pytest.mark.parametrize('args', [
    {'channel':'system','percent':50}, {'channel':'music','percent':True},
    {'channel':'speech','percent':101}, {'channel':'music','percent':50,'unmute':True}])
def test_mix_cannot_address_system_outputs_or_unmute_controls(controls, args):
    live, _, calls = controls
    with pytest.raises(ValueError):live.execute('broadcast_mix', args, '观众')
    assert calls == []


def test_live_status_only_has_actual_accepted_interactions(controls):
    live, _, _ = controls
    live.record_interaction('gift', {'username':'模拟观众','gift_name':'小心心','num':2,'simulated':True})
    live.record_interaction('gift', {'username':'观众','gift_name':'DeepSeek-chan','num':1})
    assert live.status()['interactions'] == [{'kind':'gift','username':'模拟观众',
                                            'text':'小心心 × 2','simulated':True}]
    live.execute('broadcast_react', {'actor':'main','reaction':'nod'}, '观众')
    assert len(live.status()['interactions']) == 1  # An animation never invents a gift.


def test_live_context_is_public_content_including_stopped_music_state(controls):
    live, _, _ = controls
    public = json.dumps(live.context_snapshot(), ensure_ascii=False)
    assert live.audio.broadcast_guard.check(public).allowed
    assert 'stopping' not in public


def test_actual_adapter_accepts_live_context_before_any_native_request(controls, monkeypatch):
    from utils.gpt_model import chatgpt as module
    sent = []
    class Client:
        def __init__(self, **kwargs):self.chat=SimpleNamespace(completions=self)
        def create(self, **kwargs):
            sent.append(kwargs)
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(finish_reason='stop',
                message=SimpleNamespace(model_dump=lambda **_: {'role':'assistant','content':'我们继续看看店里。'}))])
        def close(self):pass
    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    adapter=module.Chatgpt({'api':'https://mock.invalid/v1','api_key':['FAKE_TEST_KEY']},
        {'preset':'公开人设','model':'mock','max_tokens':8192})
    agent=GameAgent({'enable':True,'provider':'chatgpt','allow_network_llm':True}, adapter.get_tool_completion)
    agent.live_tools=controls[0];agent.control('resume')
    assert agent.respond('自主游戏','自己观察并继续经营。').text=='我们继续看看店里。'
    assert len(sent)==1 and sent[0]['tools']
    assert not any(e['event']=='turn_failed' for e in agent.status()['events'])


def test_original_game_turn_can_use_live_tools_without_a_second_model(controls):
    live, _, calls = controls
    replies = iter([{'role':'assistant','tool_calls':[{'id':'skip-1','type':'function','function':{
        'name':'music_skip','arguments':'{}'}}]}, {'role':'assistant','content':'换个音乐，我们继续。'}])
    agent = GameAgent({'enable':True}, lambda *_: next(replies))
    agent.live_tools = live; agent.control('resume')
    result = agent.respond('观众','根据现在的播放情况决定是否换歌')
    assert result.text == '换个音乐，我们继续。' and calls == ['skip']
    assert agent.status()['model_requests'] == 2


def test_yield_callback_discards_late_tool_before_any_side_effect(controls):
    live, _, calls = controls
    yielding = []
    def complete(*_):
        yielding.append(True)
        return {'role':'assistant','tool_calls':[{'id':'late','type':'function','function':{
            'name':'music_skip','arguments':json.dumps({})}}]}
    agent = GameAgent({'enable':True}, complete);agent.live_tools=live;agent.control('resume')
    assert agent.respond('观众','继续', should_yield=lambda: bool(yielding)) is None
    assert calls == []
    before=agent.status()['epoch']; control=agent.status()['control_epoch'];agent.cancel_current_turn()
    assert agent.status()['epoch']==before+1 and agent.status()['mode']=='auto'
    assert agent.status()['control_epoch']==control
    agent.control('pause')
    assert agent.status()['control_epoch']==control+1
