"""Keep chat routing priority and cancellation separate from response handling."""
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.chat_dispatch import SKIP_CHAT_REPLY, dispatch_chatgpt


def handle_for(config=None, **fields):
    return SimpleNamespace(config=FakeConfig(config or {}), **fields)


@pytest.mark.parametrize('reply', ['  原样回复\n', None])
def test_plain_chat_returns_adapter_result_without_filtering(reply):
    received = []
    adapter = SimpleNamespace(get_gpt_resp=lambda *args: received.append(args) or reply)
    handle = handle_for(chatgpt=adapter)
    data = {'username': '观众', 'content': '你好'}

    assert dispatch_chatgpt(handle, data) == reply
    assert received == [('观众', '你好')]
    assert data == {'username': '观众', 'content': '你好'}


def test_invalid_game_configuration_does_not_fall_back_to_music_or_plain_chat():
    handle = handle_for({'game_agent': {'enable': True}, 'music_agent': {'enable': True}},
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('unexpected model call')),
        music_agent=SimpleNamespace(respond=lambda *_: pytest.fail('unexpected music call')))

    assert dispatch_chatgpt(handle, {'username': '观众', 'content': '演练'}) is SKIP_CHAT_REPLY


@pytest.mark.parametrize('configured', [True, False])
def test_enabled_game_keeps_priority_and_passes_ingest_epoch(configured):
    received = []

    def respond(*args, **kwargs):
        received.append((args, kwargs))
        return SimpleNamespace(text='模拟结果', epoch=7)

    handle = handle_for({'game_agent': {'enable': configured}, 'music_agent': {'enable': True},
                         'chatgpt': {'preset': '原人设'}},
        game_agent=SimpleNamespace(enabled=True, respond=respond),
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('unexpected model call')))
    data = {'username': '观众', 'content': '演练', '_game_ingest_epoch': 7}
    runtime = SimpleNamespace(accepts=lambda _: True)

    assert dispatch_chatgpt(handle, data, runtime=runtime, runtime_epoch=11) == '模拟结果'
    assert data['_game_epoch'] == 7
    assert received == [(('观众', '演练', '原人设'), {
        'expected_epoch': 7, 'runtime': runtime, 'runtime_epoch': 11})]


def test_cancelled_game_reply_is_skipped_without_creating_playback_epoch():
    handle = handle_for(game_agent=SimpleNamespace(enabled=True, respond=lambda *args, **kwargs: None))
    data = {'username': '观众', 'content': '演练'}

    assert dispatch_chatgpt(handle, data) is SKIP_CHAT_REPLY
    assert '_game_epoch' not in data


def test_disabled_game_allows_plain_chat():
    handle = handle_for({'game_agent': {'enable': True}},
        game_agent=SimpleNamespace(enabled=False),
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: '普通回复'))

    assert dispatch_chatgpt(handle, {'username': '观众', 'content': '你好'}) == '普通回复'


def test_pet_only_routes_ordinary_chat_to_independent_small_brain():
    calls = []
    handle = handle_for({'stage': {'cast': 'pet'}, 'game_agent': {'enable': True},
                         'music_agent': {'enable': True}},
        game_agent=SimpleNamespace(enabled=True, respond=lambda *_a, **_k: pytest.fail('hidden main game')),
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('hidden main brain')),
        small_chatgpt=SimpleNamespace(get_gpt_resp=lambda *args: calls.append(args) or '我是小鲸鱼。'))
    data = {'username': '观众', 'content': '你是谁'}
    assert dispatch_chatgpt(handle, data) == '我是小鲸鱼。'
    assert data['_reply_speaker'] == 'pet' and calls == [('观众', '你是谁')]


def test_pet_only_does_not_substitute_a_hidden_main_when_small_brain_is_missing():
    handle = handle_for({'stage': {'cast': 'pet'}},
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('hidden main brain')))
    assert dispatch_chatgpt(handle, {'username': '观众', 'content': '你好'}) is SKIP_CHAT_REPLY


@pytest.mark.parametrize('reply', ['<silent/>', ' \n<silent/>\n '])
def test_pet_exact_silence_marker_is_skipped_before_audio(reply):
    handle = handle_for({'stage': {'cast': 'pet'}},
        small_chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: reply))
    assert dispatch_chatgpt(handle, {'username': '观众', 'content': '你好'}) is SKIP_CHAT_REPLY


def test_pet_silence_marker_mentioned_inside_normal_text_is_not_a_command():
    reply = '你提到的<silent/>是一个标记。'
    handle = handle_for({'stage': {'cast': 'pet'}},
        small_chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: reply))
    assert dispatch_chatgpt(handle, {'username': '观众', 'content': '这个符号是什么'}) == reply


@pytest.mark.parametrize('action,mode', [(None, 'manual'), ('pause', 'paused'), ('estop', 'estopped')])
@pytest.mark.parametrize('music_enabled', [False, True])
def test_non_auto_game_keeps_mode_and_allows_original_chat_or_music(action, mode, music_enabled):
    from utils.game_agent import GameAgent
    from utils.gpt_model.chatgpt import Chatgpt
    game = GameAgent({'enable': True}, lambda *_: pytest.fail('manual game cannot call model'))
    if action:
        game.control(action)
    adapter = Chatgpt({}, {'preset': '公开主播人设'})
    adapter.chat_with_gpt = lambda *_: '我们继续聊。'
    adapter.get_tool_completion = lambda *_: {'role': 'assistant', 'content': '我们继续聊。'}
    handle = handle_for({'game_agent': {'enable': True}, 'music_agent': {'enable': music_enabled}},
        game_agent=game, chatgpt=adapter, song_requests=SimpleNamespace())
    data = {'username': '观众', 'content': '今天怎么样', '_game_ingest_epoch': game.status()['epoch']}
    assert dispatch_chatgpt(handle, data) == '我们继续聊。'
    assert game.status()['mode'] == mode and game.status()['model_requests'] == 0
    assert '_game_epoch' not in data


@pytest.mark.parametrize('action', ['pause', 'estop'])
@pytest.mark.parametrize('music_enabled', [False, True])
def test_global_pause_or_estop_still_rejects_non_auto_game_fallback(action, music_enabled):
    from utils.game_agent import GameAgent
    from utils.runtime_control import RuntimeControl
    runtime = RuntimeControl({})
    runtime.control(action)
    handle = handle_for({'game_agent': {'enable': True}, 'music_agent': {'enable': music_enabled}},
        game_agent=GameAgent({'enable': True}),
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('global control blocks plain chat')),
        song_requests=SimpleNamespace())
    assert dispatch_chatgpt(handle, {'username': '观众', 'content': '你好'},
                            runtime=runtime, runtime_epoch=0) is SKIP_CHAT_REPLY


@pytest.mark.parametrize('command,action', [('下一首', 'skip'), ('切歌', 'skip'),
    ('取消点歌', 'stop'), ('关闭歌曲', 'stop'), ('取消歌曲', 'stop'), ('别唱了', 'stop')])
@pytest.mark.parametrize('cast', ['both', 'pet'])
def test_explicit_music_control_uses_real_music_agent_without_calling_game(command, action, cast):
    from utils.gpt_model.chatgpt import Chatgpt
    from utils.music_agent import MusicAgent
    calls, model_calls = [], []
    songs = SimpleNamespace(status=lambda: {'available': True, 'enabled': True},
        control=lambda value: calls.append(value) or {'available': True, 'enabled': True})
    adapter = Chatgpt({}, {'preset': '公开主播人设', 'request_limit': 2})
    def complete(messages, tools):
        model_calls.append(1)
        if len(model_calls) == 1:
            assert {item['function']['name'] for item in tools} == {
                'music_status', 'music_request', 'music_skip', 'music_stop'}
            return {'role': 'assistant', 'tool_calls': [{'id': 'music-control', 'type': 'function',
                'function': {'name': 'music_' + action, 'arguments': '{}'}}]}
        return {'role': 'assistant', 'content': '已经处理歌曲，继续聊。'}
    adapter.get_tool_completion = complete
    handle = handle_for({'game_agent': {'enable': True}, 'music_agent': {'enable': True}, 'stage': {'cast': cast}},
        game_agent=SimpleNamespace(enabled=True, respond=lambda *_a, **_k: pytest.fail('game must not receive music controls')),
        song_requests=songs, chatgpt=adapter if cast == 'both' else SimpleNamespace(),
        small_chatgpt=adapter if cast == 'pet' else None)
    data = {'username': '观众', 'content': f'观众说：{command}', 'ori_content': command}
    assert dispatch_chatgpt(handle, data) == '已经处理歌曲，继续聊。'
    assert isinstance(handle.music_agent, MusicAgent)
    assert calls == [action] and len(model_calls) == 2
    assert '_game_epoch' not in data
    if cast == 'pet':
        assert data['_reply_speaker'] == 'pet'


@pytest.mark.parametrize('text', ['聊聊下一首歌', '切歌然后买东西', '别唱了以后再唱', '点歌 普通歌曲'])
def test_music_words_inside_other_text_do_not_override_game_priority(text):
    handle = handle_for({'game_agent': {'enable': True}, 'music_agent': {'enable': True}},
        game_agent=SimpleNamespace(enabled=True, respond=lambda *_a, **_k: SimpleNamespace(text='游戏回复', epoch=1)),
        chatgpt=SimpleNamespace(get_gpt_resp=lambda *_: pytest.fail('no extra model')))
    assert dispatch_chatgpt(handle, {'username': '观众', 'content': text}) == '游戏回复'


def test_music_instance_is_reused_and_receives_runtime_generation(monkeypatch):
    from utils import music_agent
    created, received = [], []

    class Music:
        def __init__(self, config, songs, adapter):
            self.songs, self.adapter = songs, adapter
            created.append(config)

        def respond(self, *args, **kwargs):
            received.append((args, kwargs))
            return '音乐回复'

    monkeypatch.setattr(music_agent, 'MusicAgent', Music)
    settings = {'enable': True}
    handle = handle_for({'music_agent': settings}, chatgpt=object(), song_requests=object())
    runtime = SimpleNamespace(accepts=lambda _: True)
    data = {'username': '观众', 'content': '换首歌'}

    assert dispatch_chatgpt(handle, data, runtime=runtime, runtime_epoch=3) == '音乐回复'
    first = handle.music_agent
    assert dispatch_chatgpt(handle, data, runtime=runtime, runtime_epoch=4) == '音乐回复'
    assert handle.music_agent is first
    assert created == [settings]
    assert received == [(('观众', '换首歌'), {'runtime': runtime, 'epoch': 3}),
                        (('观众', '换首歌'), {'runtime': runtime, 'epoch': 4})]


@pytest.mark.parametrize('changed', ['chatgpt', 'song_requests'])
def test_music_instance_is_rebuilt_when_its_adapter_or_song_channel_changes(monkeypatch, changed):
    from utils import music_agent

    class Music:
        def __init__(self, config, songs, adapter):
            self.songs, self.adapter = songs, adapter

        def respond(self, *args, **kwargs):
            return '音乐回复'

    monkeypatch.setattr(music_agent, 'MusicAgent', Music)
    handle = handle_for({'music_agent': {'enable': True}}, chatgpt=object(), song_requests=object())
    data = {'username': '观众', 'content': '换首歌'}
    assert dispatch_chatgpt(handle, data) == '音乐回复'
    first = handle.music_agent

    setattr(handle, changed, object())
    assert dispatch_chatgpt(handle, data) == '音乐回复'
    assert handle.music_agent is not first
    assert handle.music_agent.adapter is handle.chatgpt
    assert handle.music_agent.songs is handle.song_requests
