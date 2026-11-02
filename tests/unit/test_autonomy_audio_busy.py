"""Speech synthesis stays busy after queue pop; independent songs stay allowed."""
import asyncio
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.audio import Audio


@pytest.fixture
def audio(monkeypatch):
    for name, value in {'message_queue': [], 'voice_tmp_path_queue': [], 'song_queue': [],
                        'song_playing': True, 'normal_playing_song': False,
                        'mixer_normal': SimpleNamespace(get_busy=lambda: False),
                        'mixer_copywriting': SimpleNamespace(get_busy=lambda: False)}.items():
        monkeypatch.setattr(Audio, name, value)
    result = Audio.__new__(Audio)
    result.config = FakeConfig({'play_audio': {'player': 'pygame'}, 'visual_body': 'live2d'})
    return result


def test_songs_and_bgm_do_not_block_autonomous_game_thoughts(audio):
    Audio.message_queue = [{'type': 'song'}]
    Audio.voice_tmp_path_queue = [{'type': 'song'}]
    assert audio.is_voice_busy() is False


@pytest.mark.parametrize('where', ['message', 'ready', 'normal', 'copywriting'])
def test_queued_or_playing_speech_is_busy(audio, monkeypatch, where):
    if where == 'message':
        Audio.message_queue.append({'type': 'comment'})
    elif where == 'ready':
        Audio.voice_tmp_path_queue.append({'type': 'comment'})
    else:
        monkeypatch.setattr(Audio, 'mixer_' + where, SimpleNamespace(get_busy=lambda: True))
    assert audio.is_voice_busy()


def test_popped_message_remains_busy_while_synthesis_awaits_and_releases_on_cancel(audio):
    Audio.message_queue = [{'type': 'comment', 'content': '公开测试'}]
    async def blocked(_):
        assert Audio.message_queue == [] and audio.is_voice_busy()
        raise asyncio.CancelledError
    audio.my_play_voice = blocked
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(audio.message_queue_thread())
    assert not audio.is_voice_busy()


def test_direct_tts_is_tracked_and_failure_does_not_latch_busy(audio):
    def check(_):
        assert audio.is_voice_busy()
        raise ValueError('mock failure')
    audio._broadcast_message_allowed = check
    with pytest.raises(ValueError, match='mock failure'):
        asyncio.run(audio.tts_handle({'type': 'comment', 'content': '公开测试'}))
    assert not audio.is_voice_busy()
