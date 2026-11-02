"""Predecode a song without opening pygame devices or touching speech playback."""
from types import SimpleNamespace

import pytest

from utils.audio_handle.playback_stream import PlaybackStream


@pytest.fixture
def stream(monkeypatch):
    monkeypatch.delenv("LUNA_LINUX_LIPSYNC", raising=False)
    instance = PlaybackStream(3)
    instance.played = []
    instance.decoded = []
    instance._channel = SimpleNamespace(play=instance.played.append)
    instance.init = lambda: None
    def decode():
        sound = object()
        instance.decoded.append((instance._path, sound))
        return sound
    instance._load_sound = decode
    return instance


def test_prepared_song_starts_without_decoding_twice(stream):
    stream.load("song.mp3")
    sound = stream.prepare()
    assert stream.decoded == [("song.mp3", sound)]
    assert stream.played == []
    stream.play(prepared_sound=sound)
    assert stream.played == [sound]
    assert stream.decoded == [("song.mp3", sound)]


def test_original_speech_interface_still_decodes_each_loaded_clip(stream):
    stream._channel_index = 0
    stream.load("main.wav")
    stream.music.play()
    stream.load("pet.wav")
    stream.music.play()
    assert [path for path, sound in stream.decoded] == ["main.wav", "pet.wav"]
    assert stream.played == [sound for path, sound in stream.decoded]


def test_prepare_without_path_does_not_decode_or_play(stream):
    assert stream.prepare() is None
    assert stream.decoded == [] and stream.played == []


def test_prepare_without_channel_does_not_decode_or_play(stream):
    stream.load("song.mp3")
    stream._channel = None
    assert stream.prepare() is None
    assert stream.decoded == [] and stream.played == []


def test_prepare_decode_failure_is_reported_without_starting_audio(stream):
    stream.load("bad.mp3")
    def fail():
        raise OSError("mock decode failure")
    stream._load_sound = fail
    with pytest.raises(OSError, match="decode"):
        stream.prepare()
    assert stream.played == []
