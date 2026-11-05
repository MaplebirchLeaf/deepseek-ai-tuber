"""Pure execution contracts: no real audio, providers, services or platform imports."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from capabilities import CapabilityExecutor, CapabilityRejected, CommandEnvelope
from utils.runtime_control import RuntimeControl


class FakeMedia:
    def __init__(self):
        self.messages, self.played = [], []
        self.entered, self.finish = threading.Event(), threading.Event()
        self.block = False

    def enqueue(self, request):
        self.entered.set()
        if self.block:
            assert self.finish.wait(2), 'test did not release fake synthesis'
        # The adapter must apply this guard after synthesis too, before publication.
        request.publish(lambda: self.messages.append(request))

    def play_ready(self, runtime):
        for request in self.messages:
            if runtime.accepts(request.runtime_epoch) and runtime.playback_valid(request.runtime_playback_epoch):
                self.played.append(request.actor)
        self.messages.clear()


@pytest.fixture
def executor():
    media = FakeMedia()
    runtime = RuntimeControl({'start_paused': True})
    value = CapabilityExecutor(runtime, media.enqueue)
    value.register_boot('boot-A', 10_000)
    return value, runtime, media


def envelope(identifier='command-1', *, boot='boot-A', epoch=10_001, actor='main'):
    return CommandEnvelope(boot_id=boot, epoch=epoch, command_id=identifier, actor=actor)


def test_import_has_no_audio_model_platform_or_thread_side_effects():
    source = """
import sys, threading
before = {t.ident for t in threading.enumerate()}
import capabilities
assert {t.ident for t in threading.enumerate()} == before
for name in ('utils.audio', 'utils.my_handle', 'utils.gpt_model.chatgpt',
             'utils.game_agent', 'utils.platforms', 'pygame', 'openai'):
    assert name not in sys.modules, name
print('pure import')
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[3] / 'src'))
    result = subprocess.run([sys.executable, '-c', source], env=env, capture_output=True, text=True, timeout=3)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'pure import'


def test_unregistered_and_paused_executor_cannot_enqueue(executor):
    owner, runtime, media = executor
    with pytest.raises(CapabilityRejected, match='not_running'):
        owner.enqueue_speech(envelope(epoch=10_000), '本地测试')
    assert not media.messages
    other = CapabilityExecutor(runtime, media.enqueue)
    with pytest.raises(CapabilityRejected, match='unregistered'):
        other.enqueue_speech(envelope(), '本地测试')


def test_paused_music_claim_has_atomic_owner_and_sound_generation_guards(executor):
    owner, runtime, media = executor
    lease = owner.claim(envelope(epoch=10_000), allow_paused=True)
    assert lease.is_current()
    with pytest.raises(CapabilityRejected, match='stale_generation'):
        owner.claim(envelope('old', epoch=9_999), allow_paused=True)
    with pytest.raises(CapabilityRejected, match='not_running'):
        owner.claim(envelope('ordinary', epoch=10_000))
    owner.control('boot-A', 10_001, 'estop')
    assert not lease.is_current()
    with pytest.raises(CapabilityRejected, match='not_running'):
        owner.claim(envelope('stopped'), allow_paused=True)
    owner.control('boot-A', 10_002, 'reset')
    with pytest.raises(CapabilityRejected, match='not_running'):
        owner.claim(envelope('muted', epoch=10_002), allow_paused=True)
    assert not media.messages and runtime.status()['audio_muted']


def test_epoch_mapping_uses_local_audio_generation_and_actor(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    result = owner.enqueue_speech(envelope(actor='pet'), '小角色测试')
    assert result.accepted and result.state == 'dispatched'
    request = media.messages[0]
    assert request.actor == 'pet' and request.text == '小角色测试'
    assert request.runtime_epoch == runtime.epoch != 10_001
    assert request.markers() == {'runtime_epoch': runtime.epoch,
        'runtime_playback_epoch': runtime.playback_epoch, 'runtime_sound_epoch': runtime.sound_epoch}
    media.play_ready(runtime)
    assert media.played == ['pet']


@pytest.mark.parametrize('change', [dict(boot='old-boot'), dict(epoch=9_999)])
def test_stale_generation_never_reaches_media(executor, change):
    owner, _, media = executor
    owner.control('boot-A', 10_001, 'resume')
    with pytest.raises(CapabilityRejected, match='stale_generation'):
        owner.enqueue_speech(envelope(**change), '不应合成')
    assert not media.messages


@pytest.mark.parametrize('values', [dict(actor='other'), dict(actor=True), dict(epoch=True),
    dict(epoch=-1), dict(epoch=2**64), dict(boot_id='https://elsewhere'), dict(command_id='x'*97)])
def test_envelope_rejects_unknown_actor_and_invalid_identifiers(values):
    base = dict(boot_id='boot-A', epoch=1, command_id='command-1', actor='main')
    base.update(values)
    with pytest.raises(CapabilityRejected):
        CommandEnvelope(**base)


def test_duplicate_id_is_not_forgotten_at_new_epoch(executor):
    owner, _, media = executor
    owner.control('boot-A', 10_001, 'resume')
    owner.enqueue_speech(envelope(), '只合成一次')
    owner.control('boot-A', 10_002, 'clear')
    with pytest.raises(CapabilityRejected, match='duplicate_command'):
        owner.enqueue_speech(envelope(epoch=10_002), '仍不能重合成')
    assert len(media.messages) == 1


def test_dedup_is_bounded_and_never_evicts_an_accepted_id(executor):
    owner, _, media = executor
    owner.control('boot-A', 10_001, 'resume')
    for index in range(owner.MAX_COMMANDS):
        owner.enqueue_speech(envelope(str(index)), '短句')
    with pytest.raises(CapabilityRejected, match='command_capacity'):
        owner.enqueue_speech(envelope('overflow'), '不应合成')
    with pytest.raises(CapabilityRejected, match='duplicate_command'):
        owner.enqueue_speech(envelope('0'), '不应重合成')
    assert len(media.messages) == owner.MAX_COMMANDS


def test_pause_during_synthesis_discards_late_publication_and_keeps_slot_busy(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    media.block = True
    results = []
    worker = threading.Thread(target=lambda: results.append(owner.enqueue_speech(envelope(), '旧回复')))
    worker.start()
    assert media.entered.wait(1)
    try:
        owner.control('boot-A', 10_002, 'pause')
        owner.control('boot-A', 10_003, 'resume')
        with pytest.raises(CapabilityRejected, match='media_busy'):
            owner.enqueue_speech(envelope('new', epoch=10_003), '新回复需等待旧合成结束')
    finally:
        media.finish.set()
        worker.join(2)
    assert not worker.is_alive()
    assert len(results) == 1 and not results[0].accepted and results[0].state == 'cancelled'
    media.play_ready(runtime)
    assert media.played == [] and media.messages == []


def test_estop_reset_and_resume_cannot_replay_ready_audio(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    owner.enqueue_speech(envelope(), '复位前的回复')
    owner.control('boot-A', 10_002, 'estop')
    with pytest.raises(CapabilityRejected, match='runtime_rejected'):
        owner.control('boot-A', 10_003, 'resume')
    owner.control('boot-A', 10_004, 'reset')
    assert runtime.status()['mode'] == 'paused'
    owner.control('boot-A', 10_005, 'resume')
    media.play_ready(runtime)
    assert media.played == []


def test_cancel_clears_only_speech_generation_and_preserves_sound_epoch(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    owner.enqueue_speech(envelope(), '待清队列')
    sound = runtime.sound_epoch
    assert owner.cancel_speech(envelope('cancel')).accepted
    media.play_ready(runtime)
    assert not media.played and runtime.sound_epoch == sound


def test_new_boot_starts_paused_and_old_boot_cannot_be_registered_again(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    owner.enqueue_speech(envelope(), '旧大脑队列')
    owner.register_boot('boot-B', 0)
    assert runtime.status()['mode'] == 'paused'
    owner.control('boot-B', 1, 'resume')
    media.play_ready(runtime)
    assert not media.played
    with pytest.raises(CapabilityRejected, match='retired_boot'):
        owner.register_boot('boot-A', 10_001)


def test_status_is_sanitized_and_control_retry_is_idempotent(executor):
    owner, runtime, _ = executor
    owner.control('boot-A', 10_001, 'resume')
    before = runtime.status()
    owner.control('boot-A', 10_001, 'resume')
    assert runtime.status() == before
    owner.enqueue_speech(envelope(), 'PRIVATE-TRANSCRIPT')
    status = owner.status()
    assert status['mode'] == 'running' and status['commands_seen'] == 1
    assert not any(value in json.dumps(status) for value in ('boot-A', 'command-1', 'PRIVATE-TRANSCRIPT'))


def test_publication_is_one_shot_and_media_errors_are_not_echoed(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    def twice(request):
        assert request.publish(lambda: media.played.append(request.actor))
        assert not request.publish(lambda: media.played.append('duplicate'))
    other = CapabilityExecutor(runtime, twice)
    other.register_boot('boot-B', 0)
    other.control('boot-B', 1, 'resume')
    other.enqueue_speech(envelope(boot='boot-B', epoch=1), '本地测试')
    assert media.played == ['main']
    def failing(_request):
        raise RuntimeError('/private/key=DO-NOT-EXPOSE')
    broken = CapabilityExecutor(runtime, failing)
    broken.register_boot('boot-C', 0)
    broken.control('boot-C', 1, 'resume')
    with pytest.raises(CapabilityRejected, match='^media_failed$'):
        broken.enqueue_speech(envelope(boot='boot-C', epoch=1), '本地测试')
    with pytest.raises(CapabilityRejected, match='duplicate_command'):
        broken.enqueue_speech(envelope(boot='boot-C', epoch=1), '不能自动重试')


def test_detached_callback_cannot_publish_after_its_command_returned(executor):
    _, runtime, _ = executor
    delayed = []
    owner = CapabilityExecutor(runtime, delayed.append)
    owner.register_boot('boot-delayed', 0)
    owner.control('boot-delayed', 1, 'resume')
    result = owner.enqueue_speech(envelope(boot='boot-delayed', epoch=1), '未提交的回复')
    assert not result.accepted
    played = []
    assert not delayed[0].publish(lambda: played.append('late'))
    assert played == []


@pytest.mark.parametrize('text', ['', ' ', 'x'*4001, '\ud800', None, {'file_path': '/private/audio.wav'}])
def test_only_bounded_utf8_text_can_reach_the_media_callback(executor, text):
    owner, _, media = executor
    owner.control('boot-A', 10_001, 'resume')
    with pytest.raises(CapabilityRejected, match='invalid_text'):
        owner.enqueue_speech(envelope(), text)
    assert not media.messages and owner.status()['commands_seen'] == 0


def test_registering_new_boot_preserves_estop_and_control_failure_is_recoverable(executor):
    owner, runtime, _ = executor
    owner.control('boot-A', 10_001, 'estop')
    owner.register_boot('boot-B', 0)
    assert owner.status()['mode'] == 'estopped'
    with pytest.raises(CapabilityRejected, match='runtime_rejected'):
        owner.control('boot-B', 1, 'resume')
    # A rejected control did not consume the Rust owner's next epoch.
    owner.control('boot-B', 1, 'reset')
    assert runtime.status()['mode'] == 'paused'
    owner.control('boot-B', 2, 'resume')
    assert owner.status()['mode'] == 'running'


def test_owner_retry_does_not_clear_current_speech_and_stale_controls_cannot_resume(executor):
    owner, runtime, media = executor
    owner.control('boot-A', 10_001, 'resume')
    owner.enqueue_speech(envelope(), '保留一次排队')
    before = runtime.status()
    owner.register_boot('boot-A', 10_001)
    assert runtime.status() == before
    with pytest.raises(CapabilityRejected, match='stale_generation'):
        owner.control('boot-A', 10_000, 'pause')
    with pytest.raises(CapabilityRejected, match='stale_generation'):
        owner.control('boot-A', 10_001, 'pause')
    media.play_ready(runtime)
    assert media.played == ['main']
