"""Speaker metadata survives generated and external-player queue payloads offline."""
import asyncio
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.audio import Audio


@pytest.mark.parametrize('speaker', [None, 'main', 'pet'])
def test_generated_speech_preserves_optional_speaker(speaker):
    audio = Audio.__new__(Audio)
    audio.config = FakeConfig({'play_audio': {'enable': True}})
    audio.common = SimpleNamespace(remove_extra_words=lambda text, *args: text)
    captured = []
    audio.data_priority_insert = lambda kind, payload: captured.append(payload)

    async def tts(message):
        return {'result': {'code': 200, 'audio_path': 'out/local.wav'}}

    async def change(path):
        return path

    audio.tts_handle = tts
    audio.voice_change = change
    message = {'type': 'comment', 'tts_type': 'offline-stub', 'content': '本地台词',
               'config': {'max_len': 30, 'max_char_len': 60}}
    if speaker is not None:
        message['speaker'] = speaker
    assert asyncio.run(audio.my_play_voice(message)) is True
    expected = {'type': 'comment', 'voice_path': 'out/local.wav', 'content': '本地台词'}
    if speaker is not None:
        expected['speaker'] = speaker
    assert captured == [expected]


def test_invalid_generated_speaker_is_rejected_before_tts():
    audio = Audio.__new__(Audio)
    calls = []

    async def tts(message):
        calls.append(message)

    audio.tts_handle = tts
    with pytest.raises(ValueError, match='speaker'):
        asyncio.run(audio.my_play_voice({'speaker': 'both'}))
    assert calls == []


@pytest.mark.parametrize('speaker', [None, 'pet'])
@pytest.mark.parametrize('insert_index', [None, 1])
def test_external_player_keeps_optional_speaker(monkeypatch, speaker, insert_index):
    audio = Audio.__new__(Audio)
    audio.config = FakeConfig({'play_audio': {'player': 'audio_player', 'normal_interval_min': 0,
        'normal_interval_max': 0, 'interval_num_min': 0, 'interval_num_max': 0},
        'captions': {'enable': False}, 'web_captions_printer': {'enable': False},
        'luoxi_project': {'Live_Comment_Assistant': {'enable': False}},
        'audio_random_speed': {'normal': {'enable': False}}})
    audio.common = SimpleNamespace(get_random_value=lambda *args: 0)
    audio._song_overlap_wanted = lambda payload: False
    payload = {'type': 'local_qa_audio', 'voice_path': 'out/local.wav', 'content': '本地台词'}
    if speaker is not None:
        payload['speaker'] = speaker
    if insert_index is not None:
        payload['insert_index'] = insert_index
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue', [payload])
    monkeypatch.setattr(Audio, 'copywriting_play_flag', 0)
    captured = []

    def play(value):
        captured.append(value)
        raise asyncio.CancelledError  # Stop the real infinite consumer after one clip.

    monkeypatch.setattr(Audio, 'audio_player', SimpleNamespace(play=play))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(audio.only_play_audio())
    assert len(captured) == 1
    assert captured[0].get('speaker') == speaker
    assert ('speaker' in captured[0]) is (speaker is not None)
    assert captured[0].get('insert_index') == insert_index
