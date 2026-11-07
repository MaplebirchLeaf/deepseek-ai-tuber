import json
import threading
import time
import pytest

from utils.audio_handle.linux_lipsync import PlaybackMeter


def test_concurrent_publishers_never_share_an_unfinished_signal_file(tmp_path, monkeypatch):
    from utils.audio_handle import linux_lipsync
    path=tmp_path/'mouth.json';barrier=threading.Barrier(2);errors=[]
    def publish(speaker,playback_id):
        meter=PlaybackMeter.__new__(PlaybackMeter)
        meter.output=path;meter.speaker=speaker;meter.playback_id=playback_id
        try:
            barrier.wait(timeout=2)
            meter.publish(.5,True)
        except Exception as error:errors.append(error)
    writers=[threading.Thread(target=publish,args=(speaker,key*32))
        for speaker,key in [('main','a'),('pet','b')]]
    for writer in writers:writer.start()
    for writer in writers:writer.join(timeout=3)
    assert not any(writer.is_alive() for writer in writers)
    assert not errors
    state=json.loads(path.read_text())
    assert (state['speaker'],state['playback_id']) in [('main','a'*32),('pet','b'*32)]
    assert state['actors']['main']['playback_id'] == 'a'*32
    assert state['actors']['pet']['playback_id'] == 'b'*32
    assert all(sample['session_count'] == 1 for sample in state['actors'].values())
    assert sorted(p.name for p in tmp_path.iterdir())==['mouth.json']


def test_failed_publication_removes_only_its_unpublished_temporary_file(tmp_path,monkeypatch):
    from utils.audio_handle import linux_lipsync
    meter=PlaybackMeter.__new__(PlaybackMeter)
    meter.output=tmp_path/'mouth.json';meter.speaker='main';meter.playback_id='a'*32
    def rejected_replace(*_):raise OSError('synthetic publication failure')
    monkeypatch.setattr(linux_lipsync.os,'replace',rejected_replace)
    with pytest.raises(OSError,match='synthetic publication failure'):meter.publish(.5,True)
    assert list(tmp_path.iterdir())==[]


def test_late_actor_end_cannot_clear_its_replacement_or_the_other_actor(tmp_path, monkeypatch):
    monkeypatch.setattr('pygame.mixer.get_init', lambda: (44100, -16, 1))
    path = tmp_path / 'mouth.json'
    old = PlaybackMeter(None, None, path, 'main', True, 'a'*32)
    old.publish(.2, True)
    pet = PlaybackMeter(None, None, path, 'pet', True, 'b'*32)
    pet.publish(.3, True)
    current = PlaybackMeter(None, None, path, 'main', True, 'c'*32)
    current.publish(.4, True)
    old.publish(0, False)
    actors = json.loads(path.read_text())['actors']
    assert actors['main']['playback_id'] == 'c'*32 and actors['main']['session_count'] == 1
    assert actors['pet']['session_count'] == 1
    current.publish(0, False)
    actors = json.loads(path.read_text())['actors']
    assert actors['main']['session_count'] == 0 and actors['pet']['session_count'] == 1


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
