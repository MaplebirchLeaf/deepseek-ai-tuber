import json
import time
import pytest

from utils.audio_handle.linux_lipsync import PlaybackMeter


@pytest.mark.parametrize('speaker', [None, 'pet'])
@pytest.mark.parametrize('playback_id', [None, 'a'*32])
def test_meter_pause_and_stop(tmp_path, speaker, playback_id):
    import pygame
    import numpy as np

    pygame.mixer.init()
    try:
        rate, _, channels = pygame.mixer.get_init()
        samples = (np.sin(np.arange(rate * 3) * .1) * 12000).astype(np.int16)
        if channels == 2:
            samples = np.column_stack((samples, samples))
        sound = pygame.sndarray.make_sound(samples)
        channel = pygame.mixer.Channel(0)
        channel.play(sound)
        path = tmp_path / "mouth.json"
        kwargs = {} if speaker is None else {'speaker': speaker}
        if playback_id is not None: kwargs['playback_id'] = playback_id
        meter = PlaybackMeter(sound, channel, path, **kwargs)
        meter.start()
        try:
            deadline = time.monotonic() + 2
            while not path.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            assert json.loads(path.read_text())["peak"] > .3
            meter.paused = True
            channel.pause()
            time.sleep(.12)
            assert json.loads(path.read_text())["peak"] == 0
            assert json.loads(path.read_text())["session_count"] == (1 if playback_id else 0)
            meter.paused = False
            channel.unpause()
            time.sleep(.12)
            assert json.loads(path.read_text())["peak"] > .3
        finally:
            meter.close()
            channel.stop()
        state = json.loads(path.read_text())
        assert state["peak"] == 0
        assert state["session_count"] == 0
        assert state["speaker"] == (speaker or 'main')
        assert state.get('playback_id') == playback_id
    finally:
        pygame.mixer.quit()
