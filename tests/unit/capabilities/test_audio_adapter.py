"""The factory reuses Audio's method contract with fake media only."""
import json

import pytest

from capabilities import CapabilityRejected, CommandEnvelope, create_audio_executor
from utils.runtime_control import RuntimeControl


class FakeAudio:
    def __init__(self):
        self.runtime_control = None
        self.queued, self.played, self.calls = [], [], []
        self.music_playing = True

    def bind_runtime_control(self, runtime):
        self.runtime_control = runtime

    def audio_synthesis(self, message):
        self.queued.append(message)

    def complete_synthesis(self):
        runtime = self.runtime_control
        for message in self.queued:
            if runtime.accepts(message['runtime_epoch']) and runtime.playback_valid(message['runtime_playback_epoch']):
                self.played.append(message['speaker'])
        self.queued.clear()

    def clear_chat_queues(self):
        self.calls.append('clear_speech')
        self.queued.clear()

    def emergency_stop(self):
        self.calls.append('estop_all')
        self.queued.clear()
        self.music_playing = False


def builder(actor, text):
    return {'type': 'reread', 'tts_type': 'fish_audio' if actor == 'main' else 'edge-tts',
            'data': {'api_key': 'PRIVATE-KEY'}, 'config': {},
            'username': '大鲸鱼' if actor == 'main' else '小鲸鱼', 'content': text}


def envelope(command='say', epoch=1, actor='main'):
    return CommandEnvelope('boot-A', epoch, command, actor)


def setup():
    audio = FakeAudio()
    runtime = RuntimeControl({'start_paused': True})
    executor = create_audio_executor(runtime, audio, builder)
    executor.register_boot('boot-A')
    executor.control('boot-A', 1, 'resume')
    return executor, runtime, audio


def test_factory_binds_only_the_injected_runtime_and_uses_actor_voice_builder():
    executor, runtime, audio = setup()
    assert audio.runtime_control is runtime and not hasattr(runtime.handle, 'game_agent')
    executor.enqueue_speech(envelope(actor='pet'), '你好')
    message = audio.queued[0]
    assert message['tts_type'] == 'edge-tts' and message['username'] == '小鲸鱼'
    assert message['speaker'] == 'pet' and message['content'] == '你好'
    assert message['runtime_epoch'] == runtime.epoch != 1
    assert 'PRIVATE-KEY' not in json.dumps(executor.status())
    audio.complete_synthesis()
    assert audio.played == ['pet']


def test_pause_discards_late_synthesis_and_cancel_reaches_real_queue_hook():
    executor, _, audio = setup()
    executor.enqueue_speech(envelope(), '暂停前的回复')
    executor.control('boot-A', 2, 'pause')
    audio.complete_synthesis()
    assert audio.played == []
    executor.control('boot-A', 3, 'resume')
    executor.enqueue_speech(envelope('another', 3), '清理前的回复')
    assert audio.queued
    executor.cancel_speech(envelope('cancel', 3))
    assert not audio.queued and audio.calls[-1] == 'clear_speech' and audio.music_playing


def test_estop_invokes_audio_hook_and_reset_does_not_restore_old_queue():
    executor, runtime, audio = setup()
    executor.enqueue_speech(envelope(), '旧回复')
    executor.control('boot-A', 2, 'estop')
    assert not audio.queued and not audio.music_playing and audio.calls[-1] == 'estop_all'
    executor.control('boot-A', 3, 'reset')
    assert runtime.status()['mode'] == 'paused'
    executor.control('boot-A', 4, 'resume')
    audio.complete_synthesis()
    assert not audio.played


def test_factory_refuses_existing_runtime_or_audio_binding():
    sentinel = object()
    runtime = RuntimeControl({'start_paused': True}, sentinel)
    audio = FakeAudio()
    with pytest.raises(CapabilityRejected, match='runtime_already_bound'):
        create_audio_executor(runtime, audio, builder)
    assert runtime.handle is sentinel and audio.runtime_control is None
    runtime = RuntimeControl({'start_paused': True})
    audio.runtime_control = sentinel
    with pytest.raises(CapabilityRejected, match='audio_already_bound'):
        create_audio_executor(runtime, audio, builder)
    assert runtime.handle is None and audio.runtime_control is sentinel


def test_builder_cannot_override_local_actor_text_or_epoch():
    audio = FakeAudio()
    runtime = RuntimeControl({'start_paused': True})
    def wrong_builder(actor, text):
        return dict(builder(actor, text), speaker='main', content='wrong', runtime_epoch=999)
    executor = create_audio_executor(runtime, audio, wrong_builder)
    executor.register_boot('boot-A')
    executor.control('boot-A', 1, 'resume')
    executor.enqueue_speech(envelope(actor='pet'), '正确正文')
    assert audio.queued[0]['speaker'] == 'pet' and audio.queued[0]['content'] == '正确正文'
    assert audio.queued[0]['runtime_epoch'] == runtime.epoch != 999


def test_builder_cannot_turn_speech_into_arbitrary_file_playback():
    audio = FakeAudio()
    runtime = RuntimeControl({'start_paused': True})
    executor = create_audio_executor(runtime, audio, lambda actor, text: dict(builder(actor, text), file_path='/private/a.wav'))
    executor.register_boot('boot-A')
    executor.control('boot-A', 1, 'resume')
    with pytest.raises(CapabilityRejected, match='media_failed'):
        executor.enqueue_speech(envelope(), '只允许文本播报')
    assert not audio.queued


@pytest.mark.parametrize('receipt', [False, {'code': 1, 'msg': 'PRIVATE-DETAIL'}, {'code': 0}, {'code': 500}])
def test_explicit_negative_audio_receipt_is_not_reported_as_dispatched(receipt):
    audio = FakeAudio()
    audio.audio_synthesis = lambda _message: receipt
    runtime = RuntimeControl({'start_paused': True})
    executor = create_audio_executor(runtime, audio, builder)
    executor.register_boot('boot-A')
    executor.control('boot-A', 1, 'resume')
    with pytest.raises(CapabilityRejected, match='^media_failed$'):
        executor.enqueue_speech(envelope(), '不能误报成功')
    with pytest.raises(CapabilityRejected, match='duplicate_command'):
        executor.enqueue_speech(envelope(), '不能自动重试')


@pytest.mark.parametrize('receipt', [None, {'code': 200}])
def test_positive_or_legacy_audio_receipt_means_dispatch_without_playback_claim(receipt):
    audio = FakeAudio()
    audio.audio_synthesis = lambda _message: receipt
    runtime = RuntimeControl({'start_paused': True})
    executor = create_audio_executor(runtime, audio, builder)
    executor.register_boot('boot-A')
    executor.control('boot-A', 1, 'resume')
    result = executor.enqueue_speech(envelope(), '只记录派发')
    assert result.accepted and result.state == 'dispatched'
    assert not audio.played
