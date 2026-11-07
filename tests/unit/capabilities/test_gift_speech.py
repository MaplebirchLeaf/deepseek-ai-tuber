"""Typed gift speech stays on the existing guarded voice/caption lane."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from capabilities.audio_adapter import build_speech_message
from capabilities.live import MediaPorts
from capabilities.stdio import Worker
from utils.audio import Audio
from utils.message import build_playback
from utils.runtime_control import RuntimeControl
from fakes import FakeConfig


def envelope(sequence, **fields):
    return dict(protocol=1, rpc_id=f'r{sequence}', boot_id='gift-boot', epoch=1,
                command_id=f'cmd-{sequence}', actor='main', **fields)


def test_real_worker_dispatches_typed_gift_and_keeps_normal_speech_unchanged():
    async def run():
        replies = []; ports = MediaPorts(mock=True)
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('gift-boot'); ports.executor.control('gift-boot', 1, 'resume')
        await worker.handle(envelope(1, op='speech.gift', text='谢谢星河的小心心。', gesture='nod'))
        assert replies[-1]['ok'] and ports.audio.messages[0]['stage_gesture'] == 'nod'
        assert ports.audio.messages[0]['type'] == 'reread_top_priority'
        await worker.handle(envelope(2, op='speech.enqueue', text='普通聊天'))
        assert ports.audio.messages[1]['type'] == 'reread'
        assert 'stage_gesture' not in ports.audio.messages[1]
        for sequence, value in enumerate([None, 'clap', 'gift:gesture:nod', {}, 'nod;evil'], 3):
            await worker.handle(envelope(sequence, op='speech.gift', text='不要派发', gesture=value))
            assert not replies[-1]['ok']
        assert len(ports.audio.messages) == 2
        await worker.handle(envelope(20, op='speech.gift', text='禁止路径', gesture='nod', actor_override='both'))
        assert replies[-1]['error'] == 'invalid_request'
        ports.executor.control('gift-boot', 2, 'pause')
        await worker.handle(envelope(21, op='speech.gift', text='旧回复', gesture='nod'))
        assert replies[-1]['error'] == 'stale_generation' and len(ports.audio.messages) == 2
        await worker.close()
    asyncio.run(run())


def test_builder_cannot_inject_a_gesture_or_effect():
    with pytest.raises(ValueError, match='invalid_speech_message'):
        build_speech_message(lambda *_: {'content':'x','stage_gesture':'nod'}, 'main', 'x', {})


@pytest.fixture
def audio():
    audio = Audio.__new__(Audio)
    audio.config = FakeConfig({'stage': {'reactions': True}, 'captions': {'enable': False},
        'play_audio': {'enable': True, 'player': 'pygame', 'text_split_enable': True},
        'filter': {}, 'web_captions_printer': {'enable': True, 'api_ip_port': 'http://stage.invalid'}})
    audio.runtime_control = RuntimeControl({})
    audio._caption_lock = threading.RLock(); audio._caption_generation = 0
    audio._broadcast_text_allowed = lambda text: 'PRIVATE' not in text
    audio.published = []
    audio.common = SimpleNamespace(notify_stage=lambda url, path, data: audio.published.append((path,data)))
    return audio


def message(audio):
    r = audio.runtime_control
    return dict(type='reread', tts_type='test_tone', content='谢谢星河的小心心。',
        config={'max_len':100,'max_char_len':100}, speaker='main', stage_gesture='nod',
        runtime_epoch=r.epoch, runtime_playback_epoch=r.playback_epoch, runtime_sound_epoch=r.sound_epoch)


@pytest.mark.parametrize('speaker',[None,'main','pet'])
def test_gesture_waits_for_caption_and_only_publishes_once_on_its_speaker(audio,speaker):
    queued = build_playback(message(audio), '/tmp/fixture.wav')
    if speaker is None:queued.pop('speaker')
    else:queued['speaker']=speaker
    assert queued['stage_gesture'] == 'nod' and not audio.published
    assert audio._publish_caption(queued['content'], queued, 0)
    assert audio._publish_caption(queued['content'], queued, 0)
    effects = [data for path,data in audio.published if path == '/effect']
    assert effects == [{'name':'gift:gesture:nod','actor':speaker or 'main'}]


@pytest.mark.parametrize('reason', ['private', 'paused', 'expired_generation', 'disabled', 'invalid', 'invalid_actor'])
def test_late_private_disabled_or_invalid_gift_never_animates(audio, reason):
    queued = build_playback(message(audio), '/tmp/fixture.wav')
    if reason == 'private': queued['content'] = 'PRIVATE'
    elif reason == 'paused':
        audio.runtime_control.control('pause'); audio.runtime_control.control('resume')
    elif reason == 'expired_generation': audio._caption_generation = 1
    elif reason == 'disabled': audio.config.config['stage']['reactions'] = False
    elif reason == 'invalid': queued['stage_gesture'] = 'evil:arbitrary'
    elif reason == 'invalid_actor': queued['speaker'] = 'both'
    audio._publish_caption(queued['content'], queued, 0)
    assert not any(path == '/effect' for path,_ in audio.published)


def test_gift_utterance_is_not_split_into_repeated_gestures(audio):
    queued=[]
    audio.data_priority_insert = lambda kind,item: queued.append((kind,item))
    audio.common.is_all_space_and_punct = lambda _: False
    audio.common.split_sentences = lambda _: (_ for _ in ()).throw(AssertionError('gift must remain one utterance'))
    audio.audio_synthesis(message(audio))
    assert len(queued) == 1 and queued[0][1]['stage_gesture'] == 'nod'


def test_synthesized_queue_keeps_gesture_until_playback(audio):
    queued=[]
    audio.common.remove_extra_words = lambda text,*_: text
    audio.data_priority_insert = lambda kind,item: queued.append(item)
    audio.tts_handle = AsyncMock(return_value={'result': {'code':200,'audio_path':'/tmp/fixture.wav'}})
    audio.voice_change = AsyncMock(side_effect=lambda path:path)
    asyncio.run(audio.my_play_voice(message(audio)))
    assert queued[0]['stage_gesture'] == 'nod' and not audio.published
