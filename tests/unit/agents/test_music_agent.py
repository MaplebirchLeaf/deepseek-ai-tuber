"""The broadcaster's bounded music tools use Mock completions, never paid APIs."""
import json

import pytest

from utils.gpt_model.chatgpt import Chatgpt
from utils.music_agent import MusicAgent


class Songs:
    def __init__(self, available=True):
        self.calls = []
        self.available = available

    def status(self):
        return {'enabled': True, 'available': self.available, 'playing': False,
                'current_title': '', 'queued_titles': [], 'queued_count': 0,
                'pending_requests': [], 'resolving': '', 'last_error': '',
                'cookie': 'private-token', 'file_path': '/home/private/audio.mp3'}

    def request(self, keyword, username):
        self.calls.append(('request', keyword, username))
        return {**self.status(), 'resolving': keyword}

    def control(self, action):
        self.calls.append(('control', action))
        return self.status()


def tool(name, args=None, identifier='tool-1'):
    return {'id': identifier, 'type': 'function', 'function': {
        'name': name, 'arguments': json.dumps(args or {}, ensure_ascii=False)}}


def assistant(calls=None, text=None):
    return {'role': 'assistant', 'content': text, 'reasoning_content': 'private reasoning',
            **({'tool_calls': calls} if calls else {})}


def adapter(limit=10):
    return Chatgpt({}, {'preset': '大肥鱼独立人设', 'model': 'mock', 'request_limit': limit,
        'memory': {'enabled': True, 'persist': False, 'facts': '只属于大肥鱼的词条'}})


def test_tools_have_only_four_bounded_music_operations():
    agent = MusicAgent({'enable': True}, Songs(), adapter())
    tools = {item['function']['name']: item['function'] for item in agent.tools()}
    assert set(tools) == {'music_status', 'music_request', 'music_skip', 'music_stop'}
    assert tools['music_request']['parameters']['required'] == ['keyword']
    assert all(item['parameters']['additionalProperties'] is False for item in tools.values())


def test_native_tool_round_reuses_persona_history_and_remembers_only_final_text():
    model = adapter()
    songs, messages = Songs(), []
    model.get_chat_session('观众')['msg'].extend([
        {'role': 'user', 'content': '旧问题'}, {'role': 'assistant', 'content': '旧回复'}])
    def complete(history, tools):
        messages.append(history.copy())
        if len(messages) == 1:
            return assistant([tool('music_request', {'keyword': '347230'})])
        return assistant(text='点歌请求排队了，我继续陪你聊。')
    agent = MusicAgent({'enable': True}, songs, model, complete)
    assert agent.respond('观众', '放首歌陪我聊') == '点歌请求排队了，我继续陪你聊。'
    assert songs.calls == [('request', '347230', '观众')]
    assert model.request_count == 2
    assert any('独立人设' in item.get('content', '') for item in messages[0])
    assert any('词条' in item.get('content', '') for item in messages[0])
    assert any(item.get('content') == '旧回复' for item in messages[0])
    state = json.loads(messages[1][-1]['content'])
    assert state['accepted'] is True and state['state']['resolving'] is True
    assert '尚未' in state['note']
    assert all('private' not in item.get('content', '') for item in messages[1] if item['role'] == 'tool')
    saved = model.get_chat_session('观众')['msg']
    assert saved[-2:] == [{'role': 'user', 'content': '放首歌陪我聊'},
                           {'role': 'assistant', 'content': '点歌请求排队了，我继续陪你聊。'}]
    assert not any(item['role'] == 'tool' or item.get('tool_calls') for item in saved)


def test_exhausted_budget_and_missing_followup_budget_execute_no_tools():
    model, songs = adapter(1), Songs()
    model.request_count = 1
    agent = MusicAgent({'enable': True}, songs, model,
        lambda *_: pytest.fail('exhausted budget must not call model'))
    assert agent.respond('观众', '换首歌') is None
    assert not songs.calls
    model.request_count = 0
    agent.complete = lambda *_: assistant([tool('music_skip')])
    assert agent.respond('观众', '换首歌') == '这次没有改动歌曲，我们先继续聊。'
    assert not songs.calls and model.request_count == 1


def test_too_many_tools_and_second_round_tools_cannot_keep_acting():
    songs, model = Songs(), adapter()
    agent = MusicAgent({'enable': True}, songs, model,
        lambda *_: assistant([tool('music_skip', identifier=str(i)) for i in range(4)]))
    assert agent.respond('观众', '切歌') == '这次没有改动歌曲，我们先继续聊。'
    assert not songs.calls and model.request_count == 1
    calls = []
    def complete(*args):
        calls.append(1)
        return assistant([tool('music_skip' if len(calls) == 1 else 'music_stop')])
    agent.complete = complete
    assert agent.respond('观众', '切歌') == '我先不继续改动歌曲了，陪你聊聊。'
    assert songs.calls == [('control', 'skip')]
    assert len(calls) == 2


@pytest.mark.parametrize('call', [tool('shell_exec', {'command': 'anything'}),
    tool('music_request', {'keyword': '/etc/passwd'}),
    tool('music_request', {'keyword': 'https://evil.test/song?id=1'}),
    tool('music_request', {'keyword': '歌名', 'cookie': 'private'}),
    tool('music_stop', {'file_path': '/tmp/anything'})])
def test_tools_reject_paths_accounts_foreign_urls_and_extra_arguments(call):
    songs = Songs()
    agent = MusicAgent({'enable': True}, songs, adapter(), lambda *_: assistant([call]))
    assert agent.respond('观众', '请操作') == '这次没有改动歌曲，我们先继续聊。'
    assert not songs.calls


def test_unavailable_song_channel_returns_clear_tool_error_without_touching_audio():
    songs, messages = Songs(available=False), []
    def complete(history, tools):
        messages.append(history.copy())
        return assistant([tool('music_skip')]) if len(messages) == 1 else assistant(text='歌曲通道没有打开。')
    agent = MusicAgent({'enable': True}, songs, adapter(), complete)
    assert agent.respond('观众', '换首歌') == '歌曲通道没有打开。'
    result = json.loads(messages[1][-1]['content'])
    assert result['ok'] is False and '独立歌曲通道' in result['error']
    assert not songs.calls


def test_disabled_agent_and_quick_reply_never_call_model_or_tools():
    songs, model = Songs(), adapter()
    complete = lambda *_: pytest.fail('no model call')
    assert MusicAgent({}, songs, model, complete).respond('观众', '你好') is None
    model.memory['quick_replies']['晚安'] = '明天见'
    assert MusicAgent({'enable': True}, songs, model, complete).respond('观众', '晚安') == '明天见'
    assert model.request_count == 0 and not songs.calls


@pytest.mark.parametrize('entry,question,action', [('comment_handle', '这首不太喜欢呢', 'skip'),
    ('talk_handle', '这首不太喜欢呢', 'skip'), ('comment_handle', '切歌', 'skip'),
    ('comment_handle', '下一首', 'skip'), ('comment_handle', '取消点歌', 'stop')])
def test_original_chat_path_uses_music_tools_with_stream_selected(configure, monkeypatch, entry, question, action):
    from pathlib import Path
    from types import SimpleNamespace
    from fakes import FakeAudio
    from tools.prepare_linux_local import local_profile
    from utils.my_handle import My_handle
    from utils.song_requests import SongRequests
    config = local_profile(json.loads(Path('configs/default.json').read_text()))
    config['chat_type'] = 'chatgpt'
    config['chatgpt']['stream'] = True
    config['game_agent'] = {'enable': False}
    config['music_agent'] = {'enable': True}
    config['choose_song'].update(enable=True, provider='netease')
    config['talk']['show_chat_log'] = False
    handle = configure(config)
    handle.chat_type_list = ['chatgpt']
    handle.chatgpt = adapter()
    songs = Songs()
    song_audio = SimpleNamespace(song_status=songs.status,
        skip_song=lambda: songs.control('skip'), stop_songs=lambda: songs.control('stop'))
    handle.song_requests = SongRequests(My_handle.config, song_audio,
        resolver=lambda *_: pytest.fail('must not download music'))
    handle.chatgpt.get_gpt_resp = lambda *_: pytest.fail('must use native music tool path')
    replies = iter([assistant([tool('music_skip' if action == 'skip' else 'music_stop')]),
                    assistant(text='音乐处理好了，我接着聊。')])
    handle.chatgpt.get_tool_completion = lambda *_: next(replies)
    My_handle.audio = FakeAudio()
    monkeypatch.setattr(handle, 'set_thinking', lambda *_: None)
    monkeypatch.setattr(handle, 'write_to_comment_log', lambda *_: None)
    monkeypatch.setattr(handle, 'webui_show_chat_log_callback', lambda *_: None)
    result = getattr(handle, entry)({'platform': 'webui', 'username': '观众', 'content': question})
    assert result['content'] == '音乐处理好了，我接着聊。'
    assert songs.calls == [('control', action)]
    assert any(name == 'audio_synthesis' for name, _ in My_handle.audio.calls)
    assert handle.chatgpt.get_chat_session('观众')['msg'][-1]['content'] == result['content']


def test_duplicate_call_identifiers_are_rejected_before_any_song_operation():
    songs, model = Songs(), adapter()
    agent = MusicAgent({'enable': True}, songs, model,
        lambda *_: assistant([tool('music_skip'), tool('music_stop')]))
    assert agent.respond('观众', '操作音乐') == '这次没有改动歌曲，我们先继续聊。'
    assert not songs.calls and model.request_count == 1


def test_tool_reply_is_persisted_under_main_role_and_restores_without_tool_data(monkeypatch, tmp_path):
    from utils.gpt_model import chatgpt as module
    from utils.runtime_store import RuntimeStore
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    monkeypatch.setattr(module, 'get_store', lambda: store)
    settings = {'preset': '主讲人设', 'character_id': 'main', 'channel': 'live',
                'memory': {'enabled': True, 'persist': True}, 'request_limit': 2}
    model = Chatgpt({}, settings)
    replies = iter([assistant([tool('music_status')]), assistant(text='队列现在是空的。')])
    agent = MusicAgent({'enable': True}, Songs(), model, lambda *_: next(replies))
    assert agent.respond('同一观众', '队列里有什么') == '队列现在是空的。'
    restored = Chatgpt({}, settings).get_chat_session('同一观众')['msg']
    assert restored[-2:] == [{'role': 'user', 'content': '队列里有什么'},
                             {'role': 'assistant', 'content': '队列现在是空的。'}]
    pet = Chatgpt({}, {**settings, 'character_id': 'pet'}).get_chat_session('同一观众')['msg']
    assert len(pet) == 2
    assert 'tool_call' not in str(store.conversation_history('main', 'live', '同一观众', 12))


def test_empty_second_model_reply_still_returns_truthful_local_feedback():
    songs = Songs()
    replies = iter([assistant([tool('music_skip')]), assistant()])
    agent = MusicAgent({'enable': True}, songs, adapter(), lambda *_: next(replies))
    assert agent.respond('观众', '切一下') == '歌曲这边卡了一下，我先不继续改动了。'
    assert songs.calls == [('control', 'skip')]


def test_enabling_music_tools_does_not_replace_or_enable_game_agent(configure):
    from pathlib import Path
    from types import SimpleNamespace
    from tools.prepare_linux_local import local_profile
    from utils.game_agent import GameReply
    config = local_profile(json.loads(Path('configs/default.json').read_text()))
    config['game_agent'] = {'enable': True}
    config['music_agent'] = {'enable': True}
    handle = configure(config)
    handle.chatgpt = adapter()
    handle.chatgpt.get_tool_completion = lambda *_: pytest.fail('game retains its own routing')
    handle.game_agent = SimpleNamespace(enabled=True, respond=lambda *a, **kw: GameReply('原游戏代理优先。', 7))
    handle.song_requests = Songs()
    assert handle.llm_handle('chatgpt', {'username': '观众', 'content': '你好'}, webui_show=False) == '原游戏代理优先。'
    assert not handle.song_requests.calls
