"""Operator runtime controls use offline doubles, never LLM/TTS or host audio."""
import asyncio
import json
from pathlib import Path
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from utils.runtime_control import RuntimeControl, RuntimeRejected, register_runtime_api


def test_pause_clear_and_latched_estop_are_distinct():
    calls = []
    handle = SimpleNamespace(_runtime_clear_inputs=lambda: calls.append('inputs'),
        _runtime_clear_chat=lambda: calls.append('chat'), _runtime_estop=lambda: calls.append('all'))
    control = RuntimeControl({}, handle)
    old = control.admit({'_runtime_epoch': 999, '_runtime_ticket': 999})
    playback = control.playback_epoch
    control.control('pause')
    assert not control.accepts(old['_runtime_epoch'])
    assert control.playback_valid(playback)  # Ready audio may finish during generation pause.
    assert calls == ['inputs']
    control.control('clear_chat')
    assert not control.playback_valid(playback)
    assert calls[-2:] == ['inputs', 'chat']
    control.control('estop')
    assert control.status()['mode'] == 'estopped'
    assert calls[-1] == 'all'
    with pytest.raises(ValueError, match='急停'):
        control.control('resume')
    control.control('reset')
    assert control.status()['mode'] == 'paused' and control.status()['audio_muted']
    with pytest.raises(RuntimeRejected):
        control.admit({})
    control.control('resume')
    assert control.status()['mode'] == 'running' and not control.status()['audio_muted']
    assert old['_runtime_epoch'] != control.admit({})['_runtime_epoch']


@pytest.mark.parametrize('action', ['pause', 'clear_chat'])
def test_global_cancellation_blocks_late_game_actions_after_chat_resumes(action):
    from utils.game_agent import GameAgent
    entered, release = threading.Event(), threading.Event()
    executed = []
    def complete(_messages, _tools):
        entered.set()
        assert release.wait(2)
        return {'role': 'assistant', 'tool_calls': [{'id': 'late-click', 'type': 'function',
            'function': {'name': 'game_click', 'arguments': '{"x":10,"y":20}'}}]}
    game = GameAgent({'enable': True}, complete)
    game.game = SimpleNamespace(execute=lambda name, *_args, **_kw: executed.append(name) or {'ok': True},
        tools=lambda: [], attach_image=lambda _messages: None)
    game.control('resume')
    handle = SimpleNamespace(game_agent=game, _runtime_clear_inputs=lambda: None,
        _runtime_clear_chat=lambda: None, _runtime_estop=lambda: None)
    runtime = RuntimeControl({}, handle)
    result = []
    thread = threading.Thread(target=lambda: result.append(game.respond('观众', '观察并点击')))
    thread.start()
    assert entered.wait(1)
    try:
        runtime.control(action)
        runtime.control('resume')
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive() and result == [None]
    assert executed == ['game_observe']
    assert game.status()['mode'] == 'paused'


def test_global_estop_and_reset_reach_game_but_chat_resume_does_not_resume_it():
    from utils.game_agent import GameAgent
    stopped = []
    game = GameAgent({'enable': True})
    game.game = SimpleNamespace(estop=lambda: stopped.append('game'))
    game.control('resume')
    handle = SimpleNamespace(game_agent=game, _runtime_clear_inputs=lambda: None,
        _runtime_clear_chat=lambda: None, _runtime_estop=lambda: stopped.append('audio'))
    runtime = RuntimeControl({}, handle)
    runtime.control('estop')
    assert game.status()['mode'] == 'estopped' and stopped == ['game', 'audio']
    runtime.control('clear_chat')
    assert game.status()['mode'] == 'estopped'
    runtime.control('reset')
    runtime.control('resume')
    assert game.status()['mode'] == 'manual'


def test_repeated_global_pause_still_cancels_game_resumed_separately():
    from utils.game_agent import GameAgent
    game = GameAgent({'enable': True})
    handle = SimpleNamespace(game_agent=game, _runtime_clear_inputs=lambda: None)
    runtime = RuntimeControl({'start_paused': True}, handle)
    game.control('resume')
    runtime.control('pause')
    assert game.status()['mode'] == 'paused'


def test_game_stop_failure_does_not_skip_audio_emergency_cleanup():
    def failed(_action):
        raise RuntimeError('synthetic game failure')
    audio = []
    game = SimpleNamespace(enabled=True, status=lambda: {'mode': 'auto'}, control=failed)
    handle = SimpleNamespace(game_agent=game, _runtime_clear_inputs=lambda: None,
        _runtime_estop=lambda: audio.append('stopped'))
    runtime = RuntimeControl({}, handle)
    with pytest.raises(RuntimeError, match='synthetic'):
        runtime.control('estop')
    assert audio == ['stopped'] and runtime.status()['mode'] == 'estopped'
    assert not runtime.clearing


def test_input_limit_and_frequency_are_global_and_markers_are_server_owned():
    now = [0.0]
    control = RuntimeControl({'max_pending': 2, 'min_interval_seconds': 1}, clock=lambda: now[0])
    first = control.admit({'_runtime_epoch': 999, '_runtime_ticket': 999})
    assert first['_runtime_epoch'] == 0 and first['_runtime_ticket'] != 999
    with pytest.raises(RuntimeRejected, match='频率'):
        control.admit({})
    now[0] = 1
    second = control.admit({})
    now[0] = 2
    with pytest.raises(RuntimeRejected, match='队列'):
        control.admit({})
    control.finish(first)
    assert control.status()['pending'] == 1
    control.admit({})
    assert control.status()['pending'] == 2
    control.finish(second)
    assert control.status()['rejected_count'] == 2


def test_scope_releases_tickets_and_restores_context_even_after_failure():
    control = RuntimeControl({'min_interval_seconds': 0})
    data = control.admit({})
    with pytest.raises(RuntimeError):
        with control.scope(data) as accepted:
            assert accepted and control.context_epoch() == 0
            raise RuntimeError('mock failure')
    assert control.status()['pending'] == 0 and control.context_epoch() is None


def test_runtime_api_is_operator_only_and_does_not_stop_renderer():
    app = FastAPI()
    control = RuntimeControl({})
    register_runtime_api(app, SimpleNamespace(runtime_control=control))
    with TestClient(app, client=('127.0.0.1', 50000)) as client:
        assert client.get('/runtime/status').json()['data']['mode'] == 'running'
        assert client.post('/runtime/control', json={'action': 'estop'}).status_code == 403
        headers = {'X-Dafeiyu-Operator': '1'}
        assert client.post('/runtime/control', headers={**headers, 'Origin': 'https://evil.test'}, json={'action': 'estop'}).status_code == 403
        assert client.post('/runtime/control', headers=headers, json={'action': 'estop'}).status_code == 200
        assert client.post('/runtime/control', headers=headers, json={'action': 'resume'}).status_code == 409
        assert client.post('/runtime/control', headers=headers, json={'action': 'reset'}).json()['data']['mode'] == 'paused'
        assert client.post('/runtime/control', headers=headers, json={'action': 'resume'}).status_code == 200


def test_unsupported_players_fail_closed():
    control = RuntimeControl({}, supported_player=False)
    with pytest.raises(RuntimeRejected):
        control.admit({})
    with pytest.raises(ValueError, match='pygame'):
        control.control('resume')


def test_start_paused_blocks_generation_but_preserves_audio_and_operator_resume():
    control = RuntimeControl({'start_paused': True})
    assert control.status()['mode'] == 'paused'
    assert not control.status()['audio_muted']
    assert control.playback_valid(0) and control.sound_valid(0)
    with pytest.raises(RuntimeRejected, match='暂停'):
        control.admit({})
    control.control('resume')
    assert control.status()['mode'] == 'running'
    assert control.admit({})['_runtime_epoch'] == control.epoch


@pytest.mark.parametrize('value', [None, 0, 1, 'false', 'true'])
def test_start_paused_requires_an_explicit_boolean(value):
    with pytest.raises(ValueError, match='start_paused'):
        RuntimeControl({'start_paused': value})


def test_slow_plain_model_cannot_commit_memory_after_pause_and_resume():
    from utils.gpt_model.chatgpt import Chatgpt
    entered, release = threading.Event(), threading.Event()
    control = RuntimeControl({})
    model = Chatgpt({}, {'preset': '主讲人设', 'memory': {'persist': False}})
    model.runtime_control = control
    saved = []
    model.memory_store = SimpleNamespace(conversation_history=lambda *a: [], save_turn=lambda *a: saved.append(a))
    def complete(messages):
        entered.set()
        assert release.wait(2)
        return '过期回复'
    model.chat_with_gpt = complete
    result = []
    thread = threading.Thread(target=lambda: result.append(model.chat('问题', '观众')))
    thread.start()
    assert entered.wait(1)
    control.control('pause')
    control.control('resume')
    release.set()
    thread.join(2)
    assert not thread.is_alive() and result == [None]
    assert not saved and len(model.get_chat_session('观众')['msg']) == 2


def test_music_model_finishing_after_estop_cannot_call_tools_or_save_memory():
    from utils.gpt_model.chatgpt import Chatgpt
    from utils.music_agent import MusicAgent
    entered, release = threading.Event(), threading.Event()
    control = RuntimeControl({})
    model = Chatgpt({}, {'preset': '主讲人设', 'request_limit': 2, 'memory': {'persist': False}})
    calls = []
    songs = SimpleNamespace(status=lambda: {'available': True, 'enabled': True},
                            control=lambda *a: calls.append(a))
    def complete(*args):
        entered.set()
        assert release.wait(2)
        return {'role': 'assistant', 'tool_calls': [{'id': 'skip', 'type': 'function',
                'function': {'name': 'music_skip', 'arguments': '{}'}}]}
    agent = MusicAgent({'enable': True}, songs, model, complete)
    result = []
    thread = threading.Thread(target=lambda: result.append(agent.respond('观众', '换首歌', runtime=control)))
    thread.start()
    assert entered.wait(1)
    control.control('estop')
    control.control('reset')
    control.control('resume')
    release.set()
    thread.join(2)
    assert not thread.is_alive() and result == [None]
    assert not calls and len(model.get_chat_session('观众')['msg']) == 2
    assert model.request_count == 1


def test_tts_finishing_after_pause_cannot_repopulate_ready_queue(monkeypatch):
    from fakes import FakeConfig
    from tools.prepare_linux_local import local_profile
    from utils.audio import Audio
    from utils.common import Common
    control = RuntimeControl({})
    audio = Audio.__new__(Audio)
    audio.runtime_control = control
    audio.common = Common()
    audio.config = FakeConfig(local_profile(json.loads(Path('configs/default.json').read_text())))
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue', [])
    async def tts(message):
        control.control('pause')
        control.control('resume')
        return {'result': {'code': 200, 'audio_path': '/tmp/stale-mock.wav'}}
    async def identity(path): return path
    audio.tts_handle, audio.voice_change = tts, identity
    asyncio.run(audio.my_play_voice({'type': 'comment', 'tts_type': 'test_tone', 'content': '旧语音',
        'runtime_epoch': 0, 'config': {'max_len': 100, 'max_char_len': 100}}))
    assert Audio.voice_tmp_path_queue == []


def test_decoding_cannot_restart_sound_after_estop_and_manual_resume():
    from utils.audio_handle.playback_stream import PlaybackStream
    control = RuntimeControl({})
    played = []
    stream = PlaybackStream(3)
    stream.runtime_control = control
    stream.init = lambda: None
    stream._channel = SimpleNamespace(play=played.append, stop=lambda: None)
    stream.load('/tmp/mock.wav')
    def decode():
        control.control('estop')
        control.control('reset')
        control.control('resume')
        return object()
    stream._load_sound = decode
    stream.play()
    assert not played


def test_ready_clip_may_play_during_pause_but_clear_invalidates_unstarted_clip():
    from utils.audio_handle.playback_stream import PlaybackStream
    control = RuntimeControl({})
    played = []
    stream = PlaybackStream(3)
    stream.runtime_control = control
    stream.runtime_playback_epoch = control.playback_epoch
    stream.init = lambda: None
    stream._channel = SimpleNamespace(play=played.append, stop=lambda: None)
    stream._load_sound = object
    stream.load('/tmp/mock.wav')
    control.control('pause')
    stream.play()
    assert len(played) == 1
    control.control('clear_chat')
    stream.play()
    assert len(played) == 1


def test_clear_chat_keeps_songs_and_emergency_stops_every_owned_channel(monkeypatch):
    import sys
    from utils.audio import Audio
    audio = Audio.__new__(Audio)
    monkeypatch.setattr(Audio, 'message_queue', [{'type': 'song'}, {'type': 'comment'}])
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue', [{'type': 'song'}, {'type': 'local_qa_audio'}])
    audio.clear_chat_queues()
    assert Audio.message_queue == [{'type': 'song'}] and Audio.voice_tmp_path_queue == [{'type': 'song'}]
    stopped = []
    monkeypatch.setitem(sys.modules, 'pygame', SimpleNamespace(mixer=SimpleNamespace(
        get_init=lambda: True, stop=lambda: stopped.append('mixer'))))
    for name in ('mixer_normal', 'mixer_copywriting', 'mixer_song'):
        monkeypatch.setattr(Audio, name, SimpleNamespace(stop=lambda kind=name: stopped.append(kind)))
    monkeypatch.setattr(Audio, 'bgm', SimpleNamespace(stop=lambda: stopped.append('bgm')))
    monkeypatch.setattr(Audio, 'copywriting_play_flag', 2)
    audio._stop_song = lambda *a: stopped.append('songs')
    audio.emergency_stop()
    assert stopped[0] == 'mixer'
    assert set(stopped) == {'mixer', 'mixer_normal', 'mixer_copywriting', 'mixer_song', 'bgm', 'songs'}
    assert Audio.message_queue == [] and Audio.voice_tmp_path_queue == []
    assert Audio.copywriting_play_flag == 0


def test_original_input_gate_bounds_pending_and_releases_failed_batches(configure, monkeypatch):
    config = {'filter': {'comment_forget_duration': 300, 'comment_forget_reserve_num': 8}}
    handle = configure(config)
    handle.runtime_control = RuntimeControl({'max_pending': 2, 'min_interval_seconds': 0}, handle)
    assert handle.process_data({'content': '第一条', '_runtime_epoch': 999}, 'comment') is True
    assert handle.process_data({'content': '第二条'}, 'comment') is True
    assert handle.process_data({'content': '第三条'}, 'comment') is False
    batch = handle.timers['comment'].last_data
    assert batch[0]['_runtime_epoch'] == 0
    def fail(data):
        raise RuntimeError('mock handler failure')
    monkeypatch.setattr(handle, 'comment_handle', fail)
    handle.process_last_data('comment')
    assert handle.runtime_control.status()['pending'] == 0


def test_stream_selected_original_chat_is_cancelled_before_memory_and_voice(configure, monkeypatch):
    from fakes import FakeAudio
    from tools.prepare_linux_local import local_profile
    from utils.gpt_model.chatgpt import Chatgpt
    from utils.my_handle import My_handle
    config = local_profile(json.loads(Path('configs/default.json').read_text()))
    config['chat_type'] = 'chatgpt'
    config['chatgpt']['stream'] = True
    config['game_agent'] = {'enable': False}
    config['music_agent'] = {'enable': False}
    config['talk']['show_chat_log'] = False
    config['filter'].update(comment_forget_duration=300, comment_forget_reserve_num=8)
    handle = configure(config)
    handle.runtime_control = RuntimeControl({'min_interval_seconds': 0}, handle)
    handle.chat_type_list = ['chatgpt']
    model = handle.chatgpt = Chatgpt({}, {'preset': '大肥鱼', 'memory': {'persist': False}})
    def complete(*args):
        handle.runtime_control.control('pause')
        handle.runtime_control.control('resume')
        return '过期回复不能播放'
    model.chat_with_gpt = complete
    My_handle.audio = FakeAudio()
    monkeypatch.setattr(handle, 'set_thinking', lambda *_: None)
    monkeypatch.setattr(handle, 'write_to_comment_log', lambda *_: None)
    monkeypatch.setattr(handle, 'webui_show_chat_log_callback', lambda *_: None)
    handle.process_data({'username': '观众', 'content': '你好', 'platform': 'webui'}, 'comment')
    handle.process_last_data('comment')
    assert not any(name == 'audio_synthesis' for name, _ in My_handle.audio.calls)
    assert len(model.get_chat_session('观众')['msg']) == 2
    assert handle.runtime_control.status()['pending'] == 0


@pytest.mark.parametrize('resume_before_error', [False, True])
def test_cancelled_parameter_retry_keeps_original_epoch_and_makes_no_second_request(resume_before_error):
    import httpx
    from utils.gpt_model import chatgpt as module
    control = RuntimeControl({})
    model = module.Chatgpt({}, {'preset': 'mock', 'temperature': .7, 'request_limit': 5,
        'retry_unsupported_params': True, 'memory': {'persist': False}})
    model.runtime_control = control
    sent_modes = []
    def create(**kwargs):
        sent_modes.append(control.status()['mode'])
        if len(sent_modes) == 1:
            control.control('pause')
            if resume_before_error:
                control.control('resume')
            raise module.openai.BadRequestError('Unsupported parameter: temperature',
                response=httpx.Response(400, request=httpx.Request('POST', 'https://unit.test/v1/chat/completions')),
                body={})
        return 'unexpected retry'
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    model.chat_with_gpt = lambda messages: model.create_completion(client, messages=messages)
    assert model.chat('问题', '观众') is None
    assert sent_modes == ['running'] and model.request_count == 1
    assert len(model.get_chat_session('观众')['msg']) == 2


def test_cancelled_rate_limit_recursion_cannot_adopt_resumed_epoch(monkeypatch):
    import httpx
    from utils.gpt_model import chatgpt as module
    control = RuntimeControl({})
    model = module.Chatgpt({'api': 'https://unit.test/v1'}, {'preset': 'mock', 'model': 'mock',
        'request_limit': 0, 'memory': {'persist': False}})
    model.runtime_control = control
    monkeypatch.setattr(model, 'get_api_keys', lambda: ['fake-first', 'fake-second'])
    clients, sent = [], []
    class Client:
        def __init__(self, **kwargs):
            clients.append(kwargs)
            self.chat = SimpleNamespace(completions=self)
        def create(self, **kwargs):
            sent.append(control.status()['mode'])
            control.control('pause')
            control.control('resume')
            raise module.openai.RateLimitError('Rate limit reached for default-gpt-3.5-turbo',
                response=httpx.Response(429, request=httpx.Request('POST', 'https://unit.test/v1/chat/completions')),
                body={})
        def close(self): pass
    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    assert model.chat('问题', '观众') is None
    assert sent == ['running'] and model.request_count == 1
    assert clients[0]['max_retries'] == 0
