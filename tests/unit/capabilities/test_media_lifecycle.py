"""Capability Audio lifecycle using constructor spies and empty queue threads only."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from capabilities import CapabilityRejected, CommandEnvelope
from capabilities.live import MediaPorts

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def queued_speech_executor(monkeypatch):
    from capabilities.audio_adapter import create_audio_executor
    from fakes import FakeConfig
    from utils.audio import Audio
    from utils.runtime_control import RuntimeControl
    audio = Audio.__new__(Audio)
    audio.capability_mode = True
    audio.config = FakeConfig({'audio_synthesis_type': 'fish_audio',
        'play_audio': {'enable': True, 'player': 'pygame'},
        'filter': {'priority_mapping': {'reread': 3, 'reread_top_priority': 100, 'idle_time_task': 1},
                   'message_queue_max_len': 1}})
    audio.common = SimpleNamespace(split_sentences=lambda _: ['first', 'second', 'third'],
                                   is_all_space_and_punct=lambda text: not text.strip())
    audio._broadcast_message_allowed = lambda _: True
    for name in ('mixer_normal', 'mixer_copywriting', 'mixer_song', 'bgm'):
        monkeypatch.setattr(Audio, name, None)
    monkeypatch.setattr(Audio, 'message_queue', [])
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue', [])
    runtime = RuntimeControl({})
    executor = create_audio_executor(runtime, audio, lambda actor, text: {
        'content': text, 'username': actor, 'tts_type': 'fish_audio', 'data': {'streaming': True}})
    executor.register_boot('queue-test'); executor.control('queue-test', 1, 'resume')
    return audio, executor


@pytest.mark.parametrize('actor,priority,kind', [
    ('main', 'normal', 'reread'), ('pet', 'high', 'reread_top_priority'),
    ('main', 'background', 'idle_time_task')])
def test_original_audio_queue_rejection_reaches_executor(queued_speech_executor, actor, priority, kind):
    from utils.audio import Audio
    audio, executor = queued_speech_executor
    Audio.message_queue.append({'type': kind, 'content': 'already waiting'})
    with pytest.raises(CapabilityRejected, match='^media_failed$'):
        executor.enqueue_speech(CommandEnvelope('queue-test', 1, 'cmd-1', actor),
                                'new speech', priority=priority)
    assert [item['content'] for item in Audio.message_queue] == ['already waiting']


def test_split_speech_stops_after_first_rejection_without_repeating_admitted_part(queued_speech_executor):
    audio, executor = queued_speech_executor
    audio.config.config['play_audio']['text_split_enable'] = True
    audio._speech_pcm_wanted = lambda _: False
    seen = []
    def queue(_kind, item):
        seen.append(item['content'])
        return {'code': 200 if len(seen) == 1 else 1}
    audio.data_priority_insert = queue
    with pytest.raises(CapabilityRejected, match='^media_failed$'):
        executor.enqueue_speech(CommandEnvelope('queue-test', 1, 'cmd-1', 'pet'), 'split speech')
    assert seen == ['first', 'second']
    with pytest.raises(CapabilityRejected, match='^duplicate_command$'):
        executor.enqueue_speech(CommandEnvelope('queue-test', 1, 'cmd-1', 'pet'), 'split speech')
    assert seen == ['first', 'second']


@pytest.mark.parametrize('split', [False, True])
def test_original_audio_queue_success_is_dispatch_only(queued_speech_executor, split):
    audio, executor = queued_speech_executor
    audio.config.config['play_audio']['text_split_enable'] = split
    audio._speech_pcm_wanted = lambda _: False
    queued = []
    audio.data_priority_insert = lambda _kind, item: queued.append(item['content']) or {'code': 200}
    result = executor.enqueue_speech(CommandEnvelope('queue-test', 1, 'cmd-1', 'pet'), 'one utterance')
    assert result.accepted and result.state == 'dispatched'
    assert queued == (['first', 'second', 'third'] if split else ['one utterance'])


def test_queue_exception_is_not_acknowledged_as_success(queued_speech_executor):
    audio, executor = queued_speech_executor
    def broken_queue(*_): raise RuntimeError('synthetic queue failure')
    audio.data_priority_insert = broken_queue
    with pytest.raises(CapabilityRejected, match='^media_failed$'):
        executor.enqueue_speech(CommandEnvelope('queue-test', 1, 'cmd-1', 'pet'), 'new speech')


def test_replay_original_audio_queue_full_is_rejected(queued_speech_executor, tmp_path):
    from utils.audio import Audio
    audio, executor = queued_speech_executor
    Audio.message_queue.append({'type': 'reread', 'content': 'already waiting'})
    ports = MediaPorts.__new__(MediaPorts)
    ports.audio, ports.runtime = audio, audio.runtime_control
    lease = executor.claim(CommandEnvelope('queue-test', 1, 'cmd-1', 'pet'))
    with pytest.raises(CapabilityRejected, match='^media_rejected$'):
        ports.replay(tmp_path/'out/test.wav', 'replay speech', 'pet', lease)
    assert [item['content'] for item in Audio.message_queue] == ['already waiting']


def test_replay_reports_negative_audio_receipt_instead_of_success(tmp_path):
    ports = MediaPorts(mock=True, root=tmp_path)
    ports.executor.register_boot('test-boot'); ports.executor.control('test-boot', 1, 'resume')
    lease = ports.executor.claim(CommandEnvelope('test-boot', 1, 'cmd-1', 'main'))
    ports.audio.audio_synthesis = lambda message: {'code': 1, 'msg': 'PRIVATE-ERROR'}
    with pytest.raises(CapabilityRejected, match='media_rejected'):
        ports.replay(tmp_path/'out/test.wav', '缓存测试', 'main', lease)
    ports.close()


def test_capability_audio_starts_only_owned_daemon_media_workers_no_producers_or_timers(monkeypatch):
    import utils.audio as module
    from utils.audio import Audio
    threads, streams = [], []
    class Thread:
        def __init__(self, *, target, name, daemon):
            self.name, self.daemon = name, daemon; threads.append(self)
        def start(self): pass
        def join(self, timeout): pass
    class Config:
        def get(self, *keys):
            return 'pygame' if keys == ('play_audio', 'player') else {}
    def forbidden(*args, **kwargs): raise AssertionError('autonomous producer/timer constructed')
    monkeypatch.setattr(module, 'Config', lambda _: Config())
    monkeypatch.setattr(module.BroadcastGuard, 'from_config', lambda _: object())
    monkeypatch.setattr(module, 'Common', lambda: object())
    monkeypatch.setattr(module, 'MY_TTS', lambda _: object())
    monkeypatch.setattr(module, 'AUDIO_PLAYER', lambda _: object())
    monkeypatch.setattr(module, 'PlaybackStream', lambda channel: streams.append(channel) or SimpleNamespace(set_gain=lambda value: None, set_volume=lambda value: None))
    monkeypatch.setattr(module, 'BGMPlayer', forbidden)
    monkeypatch.setattr(module.threading, 'Thread', Thread)
    monkeypatch.setattr(module.threading, 'Timer', forbidden)
    for attr in ('mixer_normal', 'mixer_copywriting', 'mixer_song', 'bgm', 'audio_player',
                 'voice_tmp_path_queue_prebuffer_timer', 'voice_tmp_path_queue_not_empty_flag'):
        monkeypatch.setattr(Audio, attr, None)
    audio = Audio('synthetic-config', capability_mode=True)
    assert streams == [0, 1, 3] and Audio.bgm is None
    assert [(thread.name, thread.daemon) for thread in threads] == [
        ('song-player', True), ('speech-synthesis', True), ('speech-playback', True),
        ('stage-caption', True)]
    assert audio.only_play_copywriting_thread is None
    with Audio.voice_tmp_path_queue_not_empty:
        audio._schedule_first_play_timeout()
    assert Audio.voice_tmp_path_queue_not_empty_flag is True
    audio.delayed_execution_unpause_copywriting_play()
    monkeypatch.setattr(audio, 'emergency_stop', lambda: None)
    audio.close(); assert audio._closing()


def test_shutdown_wakes_all_three_empty_queue_loops_without_audio_or_network(monkeypatch):
    from utils.audio import Audio
    audio = Audio.__new__(Audio)
    audio.capability_mode = True; audio._shutdown = threading.Event(); audio._threads = []
    audio.config = SimpleNamespace(get=lambda *keys: None)
    monkeypatch.setattr(audio, 'emergency_stop', lambda: None)
    class ObservedCondition(threading.Condition):
        def __init__(self, lock): super().__init__(lock); self.waiting = threading.Event()
        def wait(self, timeout=None): self.waiting.set(); return super().wait(timeout)
    conditions = []
    for queue, lock, condition in [('message_queue', 'message_queue_lock', 'message_queue_not_empty'),
                                  ('voice_tmp_path_queue', 'voice_tmp_path_queue_lock', 'voice_tmp_path_queue_not_empty'),
                                  ('song_queue', 'song_queue_lock', 'song_queue_cond')]:
        mutex = threading.RLock(); ready = ObservedCondition(mutex); conditions.append(ready)
        monkeypatch.setattr(Audio, queue, []); monkeypatch.setattr(Audio, lock, mutex); monkeypatch.setattr(Audio, condition, ready)
    audio._start_media_thread(lambda: asyncio.run(audio.message_queue_thread()), 'synthetic-synthesis')
    audio._start_media_thread(lambda: asyncio.run(audio.only_play_audio()), 'synthetic-playback')
    audio._start_media_thread(audio._song_loop, 'synthetic-song')
    try:
        assert all(condition.waiting.wait(1) for condition in conditions)
        assert all(worker.is_alive() for worker in audio._threads)
    finally:
        audio.close()
    assert all(not worker.is_alive() for worker in audio._threads)


def test_capability_environment_never_creates_legacy_sqlite_or_log_files(tmp_path):
    config = tmp_path/'profile.json'
    config.write_text(json.dumps({'webui': {'log': {'log_level': 'INFO'}},
        'database': {'path': str(tmp_path/'forbidden.db'), 'enable': True}}))
    code = '''import sys
from pathlib import Path
from types import SimpleNamespace
sys.modules['project_paths'] = SimpleNamespace(ROOT=Path(sys.argv[1]))
from utils.runtime_store import get_store
assert get_store() is None
from utils.my_log import logger
logger.info('synthetic capability diagnostic')
assert get_store() is None
assert not (Path(sys.argv[1])/'log').exists()
assert not (Path(sys.argv[1])/'forbidden.db').exists()
'''
    env = dict(os.environ, PYTHONPATH=str(ROOT/'src'), LUNA_CAPABILITY_WORKER='1', LUNA_CONFIG_PATH=str(config))
    result = subprocess.run([sys.executable, '-c', code, str(tmp_path)], env=env, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr.decode()
    assert result.stdout == b'' and b'synthetic capability diagnostic' in result.stderr
    assert {path.name for path in tmp_path.iterdir()} == {'profile.json'}


def test_importing_worker_modules_does_not_import_or_construct_legacy_brains():
    code = '''import sys
import capabilities.live, capabilities.provider, capabilities.stdio
for module in ('utils.my_handle', 'utils.gpt_model.chatgpt', 'utils.game_agent', 'utils.audio'):
    assert module not in sys.modules, module
'''
    result = subprocess.run([sys.executable, '-c', code], env=dict(os.environ, PYTHONPATH=str(ROOT/'src')),
                            capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr.decode()
    assert result.stdout == b''


def test_live_config_requires_regular_owner_only_file_before_importing_media(tmp_path):
    from capabilities.__main__ import private_config
    config = tmp_path/'profile.json'; config.write_text('{}'); config.chmod(0o600)
    assert private_config(config) == config.resolve()
    config.chmod(0o644)
    with pytest.raises(ValueError, match='private_config_required'): private_config(config)
    config.chmod(0o600); linked = tmp_path/'linked.json'; linked.symlink_to(config)
    with pytest.raises(ValueError, match='private_config_required'): private_config(linked)
    with pytest.raises(ValueError, match='private_config_required'): private_config(tmp_path)


def test_real_media_assembly_keeps_distinct_voice_builders_and_eof_preserves_game(monkeypatch, tmp_path):
    import utils.audio as audio_module
    import utils.song_requests as songs_module
    import utils.probably_stolen_backend as game_module
    from capabilities.live import MockAudio
    constructed, game_calls, song_calls = [], [], []
    class Audio(MockAudio):
        def __init__(self, path, *, capability_mode):
            super().__init__(); constructed.append((path, capability_mode))
    class Songs:
        def __init__(self, config, audio): self.audio = audio
        def start(self): assert self.audio.runtime_control.status()['mode'] == 'paused'
        def close(self): pass
        def control(self, action): song_calls.append(action)
    class Game:
        def estop(self): game_calls.append('estop')
    class Config:
        config_path = tmp_path/'synthetic-profile.json'
        data = {'audio_synthesis_type': 'fish_audio', 'fish_audio': {'reference_id': 'big-voice'},
                'edge-tts': {'voice': 'default-voice'}, 'filter': {},
                'small_character': {'speech': {'provider': 'edge-tts', 'voice': 'small-voice', 'rate': '+5%'}}}
        def get(self, *keys):
            value = self.data
            for key in keys:
                if not isinstance(value, dict): return None
                value = value.get(key)
            return value
    monkeypatch.setattr(audio_module, 'Audio', Audio)
    monkeypatch.setattr(songs_module, 'SongRequests', Songs)
    monkeypatch.setattr(game_module, 'ProbablyStolenBackend', Game)
    ports = MediaPorts(Config(), provider=object(), root=tmp_path)
    assert constructed == [(str(Config.config_path), True)] and not game_calls and not song_calls
    ports.executor.register_boot('test-boot'); ports.executor.control('test-boot', 1, 'resume')
    ports.executor.enqueue_speech(CommandEnvelope('test-boot', 1, 'cmd-1', 'main'), '大鲸鱼测试')
    ports.executor.enqueue_speech(CommandEnvelope('test-boot', 1, 'cmd-2', 'pet'), '小鲸鱼测试')
    big, small = ports.audio.messages
    assert big['speaker'] == 'main' and big['data']['reference_id'] == 'big-voice'
    assert small['speaker'] == 'pet' and small['data']['voice'] == 'small-voice' and small['data']['rate'] == '+5%'
    ports.close()
    assert song_calls == ['stop'] and not game_calls and ports.game_mode == 'manual'
