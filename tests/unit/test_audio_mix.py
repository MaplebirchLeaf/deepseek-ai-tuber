"""Saved lane trims and live duck levels never alter another audio lane."""
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.audio import Audio
from utils.audio_handle.playback_stream import PlaybackStream


def setup(monkeypatch, *, initial=None):
    config = {'choose_song': {'volume': .15, 'duck_ratio': .25},
              'game_agent': {'broadcast_tools': {'initial_mix': initial or {'speech': 85, 'music': 100}}}}
    audio = Audio.__new__(Audio)
    audio.config = FakeConfig(config)
    values = {'speech': [], 'music': []}
    for name, attribute, index in [('speech', 'mixer_normal', 0), ('music', 'mixer_song', 3)]:
        stream = PlaybackStream(index)
        stream._channel = SimpleNamespace(set_volume=values[name].append)
        monkeypatch.setattr(Audio, attribute, stream)
    return audio, values


def test_rust_media_startup_applies_saved_trims_to_separate_real_players(monkeypatch):
    audio, values = setup(monkeypatch)
    audio.mixer_song.set_volume(.15)
    audio._apply_initial_mix()
    assert values['speech'] == [.85]
    assert values['music'] == [.15, .15, .15]
    assert audio.mix_status() == {
        'speech': {'gain_percent': 85, 'effective_percent': 85},
        'music': {'gain_percent': 100, 'effective_percent': 15,
                  'base_percent': 15, 'duck_ratio_percent': 25}}


def test_music_tool_trim_and_duck_preserve_voice_gain_and_report_actual_product(monkeypatch):
    audio, values = setup(monkeypatch)
    audio._apply_initial_mix()
    audio.mixer_song.set_volume(.15)
    audio.mixer_song.set_gain(.8)
    audio.mixer_song.set_volume(.15 * .25)
    assert values['speech'] == [.85]
    assert values['music'][-1] == pytest.approx(.03)
    assert audio.mix_status()['music'] == {
        'gain_percent': 80, 'effective_percent': 3,
        'base_percent': 15, 'duck_ratio_percent': 25}
    audio.mixer_song.set_volume(.15)
    assert audio.mix_status()['music']['effective_percent'] == 12
    assert audio.mix_status()['speech']['effective_percent'] == 85


@pytest.mark.parametrize('invalid', [True, -1, 101, '85'])
def test_invalid_saved_trim_is_rejected_before_either_lane_changes(monkeypatch, invalid):
    audio, values = setup(monkeypatch, initial={'speech': 85, 'music': invalid})
    with pytest.raises(ValueError):
        audio._apply_initial_mix()
    assert values == {'speech': [], 'music': []}
