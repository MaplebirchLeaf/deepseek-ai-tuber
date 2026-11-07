"""Synthetic PCM/SDL dummy only; no Fish request, speaker, or live broadcast."""
import asyncio
import io
import json
import socket
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakes import FakeConfig
from utils.audio import Audio
from utils.audio_handle.fish_pcm_stream import FishPCMSource
from utils.audio_handle.playback_stream import PlaybackStream
from utils.runtime_control import RuntimeControl


def data():
    return {'api_key':'PRIVATE_KEY','reference_id':'voice-original','model':'s2.1-pro-free','streaming':True}


def collect(source):
    output=[];end=time.monotonic()+2
    while time.monotonic()<end:
        chunk=source.take()
        if chunk == b'':return b''.join(output)
        if chunk is not None:output.append(chunk)
    pytest.fail('synthetic source did not finish')


def test_source_is_lazy_bounded_and_keeps_exact_pcm_without_exposing_secrets(monkeypatch):
    sent=[];raw=struct.pack('<h',1234)*44100
    def request(req,timeout):
        sent.append((req,timeout));return io.BytesIO(raw)
    monkeypatch.setattr('urllib.request.urlopen',request)
    source=FishPCMSource(data(),'PRIVATE_TEXT')
    assert not sent and 'PRIVATE' not in repr(source)
    source.start();time.sleep(.05)
    assert source._queue.maxsize==8 and source._queue.qsize()<=8 and not source._done.is_set()
    assert collect(source)==raw
    assert len(sent)==1 and sent[0][1]==5
    body=json.loads(sent[0][0].data)
    assert body['format']=='pcm' and body['sample_rate']==44100 and body['reference_id']=='voice-original'
    assert body['latency']=='balanced' and sent[0][0].get_header('Model')=='s2.1-pro-free'
    assert source.timing['bytes']==len(raw) and source._data=={} and source._text==''


@pytest.mark.parametrize('raw',[b'RIFF'+b'x'*40,b'OggS'+b'x'*40,b'\x01',b''])
def test_source_rejects_containers_odd_samples_and_empty_audio_with_fixed_errors(monkeypatch,raw):
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:io.BytesIO(raw))
    source=FishPCMSource(data(),'test');source.start()
    with pytest.raises(ValueError,match='^speech_pcm_source_failed$'):collect(source)


def test_closed_lazy_source_does_not_send_and_full_queue_does_not_prevent_close(monkeypatch):
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:pytest.fail('closed source must not send'))
    source=FishPCMSource(data(),'test');source.close();source.start()
    assert collect(source)==b''
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:io.BytesIO(b'\x00\x01'*100000))
    source=FishPCMSource(data(),'test');source.start();time.sleep(.05)
    source.close();source._thread.join(timeout=.3)
    assert not source._thread.is_alive() and source._queue.maxsize==8 and source._queue.qsize()<=8


@pytest.fixture
def socket_responses():
    responses, sources = [], []
    class Response:
        def __init__(self):
            self.socket, self.peer = socket.socketpair()
            self.fp = self.socket.makefile('rb')
            self.entered = threading.Event()
            responses.append(self)
        def __enter__(self): return self
        def __exit__(self, *_): self.fp.close(); self.socket.close()
        def read(self, size):
            self.entered.set()
            return self.fp.read(size)
    def source():
        value = FishPCMSource(data(), 'local socket fixture')
        sources.append(value)
        return value
    yield Response, source
    # Owned fixture cleanup also releases blocked readers on a failing assertion.
    for response in responses:
        try: response.socket.shutdown(socket.SHUT_RDWR)
        except OSError: pass
    for value in sources:
        value.close()
        if value._thread is not None: value._thread.join(timeout=1)
    for response in responses:
        response.fp.close(); response.socket.close(); response.peer.close()


def test_cancel_blocked_fish_sources_reclaims_both_slots_for_new_speech(monkeypatch, socket_responses):
    Response, source = socket_responses
    responses = [Response(), Response()]
    pending = iter(responses)
    monkeypatch.setattr('urllib.request.urlopen', lambda *_a, **_kw: next(pending))
    sources = [source(), source()]
    for value, response in zip(sources, responses):
        value.start(); assert response.entered.wait(.5)
    began = time.monotonic()
    for value in sources: value.close(); value.close()
    assert time.monotonic()-began < .2  # close must not join or wait on BufferedReader.
    for value in sources:
        value._thread.join(timeout=.5)
        assert not value._thread.is_alive()
    monkeypatch.setattr('urllib.request.urlopen', lambda *_a, **_kw: io.BytesIO(b'\x01\x20'*30))
    third = source(); third.start()
    assert collect(third) == b'\x01\x20'*30 and third.error is None


def test_cancel_fish_only_interrupts_its_own_response(monkeypatch, socket_responses):
    Response, source = socket_responses
    responses = [Response(), Response()]
    pending = iter(responses)
    monkeypatch.setattr('urllib.request.urlopen', lambda *_a, **_kw: next(pending))
    first, other = source(), source()
    first.start(); assert responses[0].entered.wait(.5)
    other.start(); assert responses[1].entered.wait(.5)
    first.close(); first._thread.join(timeout=.5)
    assert not first._thread.is_alive() and other._thread.is_alive()
    assert responses[1].socket.fileno() >= 0
    raw = b'\x01\x20'*30
    responses[1].peer.sendall(raw); responses[1].peer.shutdown(socket.SHUT_WR)
    assert collect(other) == raw and other.error is None


def test_cancel_before_fish_response_bind_never_reads_or_leaks_slot(monkeypatch, socket_responses):
    Response, source = socket_responses
    response, value = Response(), source()
    opening, release = threading.Event(), threading.Event()
    def open_response(*_a, **_kw):
        opening.set(); assert release.wait(1); return response
    monkeypatch.setattr('urllib.request.urlopen', open_response)
    try:
        value.start(); assert opening.wait(.5)
        value.close(); value.close(); release.set(); value._thread.join(timeout=.5)
        assert not value._thread.is_alive() and not response.entered.is_set()
        assert value.error is None and collect(value) == b''
    finally: release.set()


def test_cancel_does_not_guess_unrecognized_fish_socket_shape(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    class NotSocket:
        def shutdown(self, *_): pytest.fail('an unverified socket must not be touched')
    class Response:
        fp = SimpleNamespace(raw=SimpleNamespace(_sock=NotSocket()))
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self, _): entered.set(); assert release.wait(1); return b''
    monkeypatch.setattr('urllib.request.urlopen', lambda *_a, **_kw: Response())
    value = FishPCMSource(data(), 'local fixture')
    try:
        value.start(); assert entered.wait(.5)
        value.close(); value.close()
        assert value._thread.is_alive()
    finally:
        release.set(); value._thread.join(timeout=1)
    assert not value._thread.is_alive() and value.error is None


@pytest.fixture
def mixer(monkeypatch):
    monkeypatch.setenv('SDL_AUDIODRIVER','dummy');monkeypatch.delenv('LUNA_LINUX_LIPSYNC',raising=False)
    import pygame
    pygame.mixer.quit();pygame.mixer.init(frequency=44100,size=-16,channels=2)
    yield pygame
    pygame.mixer.quit()


def test_same_speech_channel_streams_all_samples_and_does_not_touch_music(mixer,monkeypatch):
    raw=struct.pack('<h',4000)*(44100//3)
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:io.BytesIO(raw))
    stream=PlaybackStream(0);stream.set_speaker('pet')
    music=mixer.mixer.Channel(3);music.play(mixer.mixer.Sound(buffer=raw*8),loops=-1)
    markers=[]
    result=stream.play_pcm_stream(FishPCMSource(data(),'test'),lambda:True,
        lambda f:(f() or True),lambda:markers.append('started'))
    assert result['started'] and result['bytes']==len(raw) and markers==['started']
    assert music.get_busy() and not stream.get_busy()
    music.stop()


def test_generation_rejection_and_emergency_stop_never_resume_stream(mixer,monkeypatch):
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:io.BytesIO(b'\x00\x20'*44100))
    stream=PlaybackStream(0)
    result=stream.play_pcm_stream(FishPCMSource(data(),'test'),lambda:True,lambda f:False,
        lambda:pytest.fail('revoked start cannot publish captions'))
    assert not result['started'] and not stream.get_busy()
    called=[]
    def stop():called.append(True);stream.stop()
    result=stream.play_pcm_stream(FishPCMSource(data(),'test'),lambda:True,lambda f:(f() or True),stop)
    assert result['started'] and called==[True] and not stream.get_busy()


def test_waiting_for_network_is_busy_but_cannot_hold_voice_lane_forever(mixer,monkeypatch):
    import utils.audio_handle.playback_stream as module
    monkeypatch.setattr(module,'PCM_FIRST_CHUNK_TIMEOUT',.05)
    stream=PlaybackStream(0)
    class Stalled:
        rate=44100;stopped=False;timing={}
        def start(self):assert stream.get_busy()
        def take(self):time.sleep(.01);return None
        def close(self):self.stopped=True
    source=Stalled()
    with pytest.raises(ValueError,match='^speech_pcm_playback_timeout$'):
        stream.play_pcm_stream(source,lambda:True,lambda f:True,
            lambda:pytest.fail('no PCM received; no caption publication'))
    assert source.stopped and not stream.get_busy()



def test_startup_coalesces_a_second_block_delayed_120ms_without_an_audio_gap(mixer):
    from utils.audio_handle.pcm_stream import PCMSource
    class Source(PCMSource):
        def _chunks(self):
            yield b'\x00\x30'*3528
            time.sleep(.12)
            yield b'\x00\x30'*3528
    starts=[];began=time.monotonic();stream=PlaybackStream(0)
    result=stream.play_pcm_stream(Source({},'fixture'),lambda:True,lambda fn:(fn() or True),
        lambda:starts.append(time.monotonic()-began))
    assert result['started'] and result['underruns']==0
    assert .1 <= starts[0] < .3


@pytest.mark.parametrize('blocks',[1,2,8])
def test_ready_startup_and_one_block_eof_have_no_fixed_priming_delay(mixer,blocks):
    from utils.audio_handle.pcm_stream import PCMSource
    class Source(PCMSource):
        def _chunks(self):yield b'\x00\x30'*(3528*blocks)
    starts=[];began=time.monotonic()
    result=PlaybackStream(0).play_pcm_stream(Source({},'fixture'),lambda:True,lambda fn:(fn() or True),
        lambda:starts.append(time.monotonic()-began))
    assert result['started'] and result['underruns']==0
    assert starts[0]<.08



def test_startup_coalescing_keeps_a_large_second_blocks_remaining_samples(mixer,monkeypatch):
    from utils.audio_handle.pcm_stream import PCMSource
    original=mixer.mixer.Sound;buffers=[]
    def sound(*args,**kwargs):
        buffers.append(kwargs['buffer']);return original(*args,**kwargs)
    monkeypatch.setattr(mixer.mixer,'Sound',sound)
    first,second=b'\x00\x20'*3528,b'\x00\x30'*(3528*11)
    class Source(PCMSource):
        def _chunks(self):yield first;yield second
    result=PlaybackStream(0).play_pcm_stream(Source({},'fixture'),lambda:True,
        lambda fn:(fn() or True),lambda:None)
    import numpy as np
    assert result['started'] and result['underruns']==0
    assert len(buffers)==2 and len(buffers[0])==PCMSource.frame_bytes*8*2
    assert b''.join(buffers)==np.repeat(np.frombuffer(first+second,dtype='<i2'),2).tobytes()



def test_burst_arrivals_and_a_535ms_middle_gap_use_a_small_bounded_reserve(mixer):
    from utils.audio_handle.pcm_stream import PCMSource
    class Source(PCMSource):
        def _chunks(self):
            for index in range(26):
                if index==2:time.sleep(.3)
                elif index==8:time.sleep(.22)
                elif index==17:time.sleep(.535)
                yield b'\x00\x30'*3528
    starts=[];began=time.monotonic();source=Source({},'fixture')
    result=PlaybackStream(0).play_pcm_stream(source,lambda:True,lambda fn:(fn() or True),
        lambda:starts.append(time.monotonic()-began))
    assert result['started'] and result['underruns']==0 and result['bytes']==26*PCMSource.frame_bytes
    assert .27 <= starts[0] < .5 and source._queue.maxsize==8

def test_later_upstream_starvation_remains_an_actual_counted_underrun(mixer):
    from utils.audio_handle.pcm_stream import PCMSource
    class Source(PCMSource):
        def _chunks(self):
            yield b'\x00\x30'*(3528*8)
            time.sleep(2)
            yield b'\x00\x30'*3528
    result=PlaybackStream(0).play_pcm_stream(Source({},'fixture'),lambda:True,
        lambda fn:(fn() or True),lambda:None)
    assert result['started'] and result['underruns']==1

def test_startup_priming_does_not_wait_longer_than_640ms_for_the_reserve(mixer):
    from utils.audio_handle.pcm_stream import PCMSource
    release=threading.Event();starts=[]
    class Source(PCMSource):
        def _chunks(self):
            yield b'\x00\x30'*3528
            if release.wait(1):yield b'\x00\x30'*3528
    began=time.monotonic()
    def started():starts.append(time.monotonic()-began);release.set()
    try:
        result=PlaybackStream(0).play_pcm_stream(Source({},'fixture'),lambda:True,
            lambda fn:(fn() or True),started)
        assert result['started'] and .60 <= starts[0] < .85
    finally:release.set()


@pytest.mark.parametrize('cancel',['current','stop','guard'])
def test_cancellation_during_startup_priming_cannot_play_or_publish(mixer,cancel):
    from utils.audio_handle.pcm_stream import PCMSource
    waiting,release,allowed=threading.Event(),threading.Event(),threading.Event();allowed.set()
    class Source(PCMSource):
        def _chunks(self):
            yield b'\x00\x30'*3528
            if release.wait(1):yield b'\x00\x30'*3528
        def take(self,timeout=.02):
            if getattr(self,'taken_first',False):waiting.set()
            block=super().take(timeout)
            if block:self.taken_first=True
            return block
    stream=PlaybackStream(0);source=Source({},'fixture');results=[];errors=[];starts=[]
    guard_allowed=threading.Event();guard_allowed.set()
    def run():
        try:results.append(stream.play_pcm_stream(source,allowed.is_set,
            lambda fn:(fn() or True) if guard_allowed.is_set() else False,lambda:starts.append(True)))
        except Exception as error:errors.append(error)
    job=threading.Thread(target=run);job.start()
    try:
        assert waiting.wait(.5) and not starts
        if cancel=='current':allowed.clear()
        elif cancel=='stop':stream.stop()
        else:guard_allowed.clear()
        release.set();job.join(timeout=.5)
        assert not job.is_alive() and not errors and not starts
        assert results and not results[0]['started'] and not stream.get_busy()
    finally:
        release.set();source.close();job.join(timeout=1)


def test_startup_priming_cannot_extend_the_total_first_pcm_deadline(mixer,monkeypatch):
    from utils.audio_handle.pcm_stream import PCMSource
    import utils.audio_handle.playback_stream as module
    monkeypatch.setattr(module,'PCM_FIRST_CHUNK_TIMEOUT',.08)
    release=threading.Event();starts=[]
    class Source(PCMSource):
        def _chunks(self):
            time.sleep(.06);yield b'\x00\x30'*3528
            release.wait(.5)
    began=time.monotonic()
    try:
        with pytest.raises(ValueError,match='^speech_pcm_playback_timeout$'):
            PlaybackStream(0).play_pcm_stream(Source({},'fixture'),lambda:True,
                lambda fn:(fn() or True),lambda:starts.append(True))
        assert not starts and time.monotonic()-began < .2
    finally:release.set()

def test_streaming_meter_tracks_selected_speaker_and_closes_to_zero(mixer,monkeypatch,tmp_path):
    monkeypatch.setenv('LUNA_LINUX_LIPSYNC','1');monkeypatch.setenv('LUNA_STAGE_SIGNAL_DIR',str(tmp_path))
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:io.BytesIO(b'\x00\x30'*22050))
    stream=PlaybackStream(0);stream.set_speaker('pet');signals=[];identities=[]
    job=threading.Thread(target=lambda:stream.play_pcm_stream(FishPCMSource(data(),'test'),lambda:True,
        lambda f:(f() or True),lambda:identities.append(stream.playback_id)))
    job.start()
    while job.is_alive():
        path=tmp_path/'mouth.json'
        if path.exists():signals.append(json.loads(path.read_text()))
        time.sleep(.01)
    assert any(row['peak']>.2 and row['speaker']=='pet' for row in signals)
    assert len(identities)==1 and len(identities[0])==32
    assert all(row['playback_id']==identities[0] for row in signals)
    final=json.loads((tmp_path/'mouth.json').read_text())
    assert final['peak']==0 and final['session_count']==0 and final['playback_id']==identities[0]


def test_identified_pcm_gap_is_not_a_session_end(mixer,monkeypatch,tmp_path):
    from utils.audio_handle.pcm_stream import PCMSource
    monkeypatch.setenv('LUNA_LINUX_LIPSYNC','1');monkeypatch.setenv('LUNA_STAGE_SIGNAL_DIR',str(tmp_path))
    release, started = threading.Event(), threading.Event()
    class Source(PCMSource):
        def _chunks(self):
            yield b'\x00\x30'*3528
            assert release.wait(2)
            yield b'\x00\x30'*3528
    stream=PlaybackStream(0);errors=[]
    def run():
        try:stream.play_pcm_stream(Source({},'fixture'),lambda:True,
                lambda f:(f() or True),started.set)
        except Exception as error:errors.append(error)
    job=threading.Thread(target=run);job.start()
    try:
        assert started.wait(1)
        time.sleep(.2)
        value=json.loads((tmp_path/'mouth.json').read_text())
        assert value['peak']==0 and value['session_count']==1
        assert value['playback_id']==stream.playback_id
    finally:
        release.set();job.join(timeout=2)
    assert not job.is_alive() and not errors
    final=json.loads((tmp_path/'mouth.json').read_text())
    assert final['session_count']==0 and final['playback_id']==value['playback_id']


@pytest.mark.parametrize('streamed',[False,True])
def test_original_consumer_caption_and_mouth_share_only_actual_start_identity(mixer,monkeypatch,tmp_path,streamed):
    import wave
    monkeypatch.setenv('LUNA_LINUX_LIPSYNC','1');monkeypatch.setenv('LUNA_STAGE_SIGNAL_DIR',str(tmp_path))
    raw=b'\x00\x30'*8820;path=tmp_path/'cache.wav'
    with wave.open(str(path),'wb') as output:
        output.setparams((1,2,44100,0,'NONE',''));output.writeframes(raw)
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:io.BytesIO(raw))
    audio=Audio.__new__(Audio);audio.capability_mode=True;audio._shutdown=threading.Event();audio._caption_generation=0
    audio.config=FakeConfig({'play_audio':{'enable':True,'player':'pygame',
        'normal_interval_min':0,'normal_interval_max':0,'interval_num_min':0,'interval_num_max':0},
        'web_captions_printer':{'enable':True,'api_ip_port':'http://stage.invalid'}})
    audio.runtime_control=RuntimeControl({});audio.runtime_control.control('resume')
    audio._broadcast_message_allowed=lambda _:True;audio._broadcast_text_allowed=lambda _:True
    audio._song_overlap_wanted=lambda _:False
    stream=PlaybackStream(0);published=[]
    def publish(_api,_path,body):
        assert stream.get_busy() and body['playback_id']==stream.playback_id
        published.append(dict(body))
    audio.common=SimpleNamespace(get_random_value=lambda *_:0,notify_stage=publish)
    audio.send_audio_play_info_to_callback=AsyncMock(side_effect=lambda:audio._shutdown.set())
    message={'type':'local_qa_audio','content':'欢迎坐坐。','speaker':'pet','voice_path':str(path),
        'runtime_epoch':audio.runtime_control.epoch,'runtime_playback_epoch':audio.runtime_control.playback_epoch,
        'playback_id':'f'*32}
    if streamed:message['_speech_pcm_stream']=FishPCMSource(data(),'fixture')
    monkeypatch.setattr(Audio,'mixer_normal',stream);monkeypatch.setattr(Audio,'copywriting_play_flag',-1)
    monkeypatch.setattr(Audio,'voice_tmp_path_queue',[message])
    audio._threads=[];audio._start_pcm_caption_notifications()
    try:asyncio.run(audio.only_play_audio())
    finally:close_caption_lane(audio)
    final=json.loads((tmp_path/'mouth.json').read_text())
    assert len(published)==1 and published[0]['speaker']=='pet'
    assert published[0]['playback_id']!='f'*32
    assert final['session_count']==0 and final['playback_id']==published[0]['playback_id']


def test_audio_descriptor_uses_original_queue_and_rechecks_guard_before_network(monkeypatch):
    audio=Audio.__new__(Audio);audio.capability_mode=True
    audio.config=FakeConfig({'play_audio':{'enable':True,'player':'pygame'}})
    audio.common=SimpleNamespace(remove_extra_words=lambda text,*_:text)
    audio._broadcast_message_allowed=lambda m:'BLOCKED' not in m['content']
    audio.runtime_control=RuntimeControl({});audio.runtime_control.control('resume')
    audio.tts_handle=AsyncMock(side_effect=AssertionError('legacy synthesis must not run'))
    queued=[];audio.data_priority_insert=lambda kind,item:queued.append((kind,item)) or {'code':200}
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:pytest.fail('queueing cannot send'))
    msg={'type':'reread_top_priority','tts_type':'fish_audio','content':'hello','data':data(),
         'config':{'max_len':100,'max_char_len':100},'speaker':'pet','runtime_epoch':audio.runtime_control.epoch,
         'runtime_playback_epoch':audio.runtime_control.playback_epoch,'runtime_sound_epoch':audio.runtime_control.sound_epoch}
    assert asyncio.run(audio.my_play_voice(msg)) is True
    assert queued[0][0]=='待播放音频列表' and isinstance(queued[0][1]['_speech_pcm_stream'],FishPCMSource)
    assert queued[0][1]['speaker']=='pet' and 'PRIVATE_KEY' not in repr(queued)
    msg['content']='BLOCKED'
    assert asyncio.run(audio.my_play_voice(msg)) is False and len(queued)==1
    msg['content']='hello';audio.runtime_control.control('estop')
    assert asyncio.run(audio.my_play_voice(msg)) is None and len(queued)==1
    for patch in [{'data':{**data(),'streaming':False}},{'type':'song'}]:
        assert not audio._speech_pcm_wanted({**msg,**patch})


def test_pcm_utterance_remains_one_request_to_preserve_prosody_and_avoid_sentence_network_gaps():
    audio=Audio.__new__(Audio);audio.capability_mode=True
    audio.config=FakeConfig({'audio_synthesis_type':'fish_audio',
        'play_audio':{'enable':True,'player':'pygame','text_split_enable':True}})
    audio._broadcast_message_allowed=lambda m:True
    audio.common=SimpleNamespace(split_sentences=lambda _text:pytest.fail('PCM should preserve the whole approved utterance'))
    queued=[];audio.data_priority_insert=lambda kind,item:queued.append(item)
    audio.audio_synthesis({'type':'reread','tts_type':'fish_audio','content':'第一句。第二句。','data':data(),'username':'测试'})
    assert len(queued)==1 and queued[0]['content']=='第一句。第二句。'


def test_original_voice_consumer_opens_only_verified_descriptor_and_publishes_on_first_start(monkeypatch):
    audio=Audio.__new__(Audio);audio.capability_mode=True;audio._shutdown=threading.Event();audio._caption_generation=0
    audio.config=FakeConfig({'play_audio':{'enable':True,'player':'pygame',
        'normal_interval_min':0,'normal_interval_max':0,'interval_num_min':0,'interval_num_max':0}})
    audio.runtime_control=RuntimeControl({});audio.runtime_control.control('resume')
    audio._broadcast_message_allowed=lambda m:True
    audio._song_overlap_wanted=lambda m:False
    audio.common=SimpleNamespace(get_random_value=lambda *_:0)
    audio.send_audio_play_info_to_callback=AsyncMock()
    events=[];caption_ready=threading.Event()
    def publish(text,*_):events.append(('caption',text));caption_ready.set()
    audio._publish_caption=publish
    class Stream:
        playback_id='a'*32
        _pcm_active=True
        def set_speaker(self,speaker):events.append(('speaker',speaker))
        def play_pcm_stream(self,source,current,guard,on_start):
            try:
                assert current();assert guard(lambda:events.append(('play',True)))
                on_start();assert caption_ready.wait(1)
                return {'started':True,'underruns':0,'first_pcm_ms':50}
            finally:self._pcm_active=False;audio._shutdown.set()
        def quit(self):events.append(('quit',True))
    monkeypatch.setattr(Audio,'mixer_normal',Stream())
    monkeypatch.setattr(Audio,'copywriting_play_flag',-1)
    monkeypatch.setattr(Audio,'voice_tmp_path_queue',[{'type':'reread_top_priority','content':'谢谢小心心。',
        'voice_path':None,'speaker':'pet','runtime_epoch':audio.runtime_control.epoch,
        'runtime_playback_epoch':audio.runtime_control.playback_epoch,
        '_speech_pcm_stream':FishPCMSource(data(),'谢谢小心心。')}])
    monkeypatch.setattr('urllib.request.urlopen',lambda *_a,**_kw:pytest.fail('spy consumer must not send'))
    audio._threads=[];audio._start_pcm_caption_notifications()
    try:asyncio.run(audio.only_play_audio())
    finally:close_caption_lane(audio)
    assert events==[('speaker','pet'),('play',True),('caption','谢谢小心心。'),('quit',True)]


def caption_lane():
    audio=Audio.__new__(Audio);audio.capability_mode=True
    audio._shutdown=threading.Event();audio._threads=[]
    audio._caption_lock=threading.RLock();audio._caption_generation=0
    audio.runtime_control=RuntimeControl({})
    audio._start_pcm_caption_notifications()
    return audio


def close_caption_lane(audio):
    audio._shutdown.set();audio._stop_pcm_caption_notifications()
    for worker in audio._threads:worker.join(timeout=1)
    assert not any(worker.is_alive() for worker in audio._threads)


def test_slow_caption_notification_never_starves_ready_pcm_or_delays_first_sound(mixer,monkeypatch):
    from utils.audio_handle.pcm_stream import PCMSource
    class Source(PCMSource):
        def _chunks(self):
            for _ in range(25):yield b'\x00\x30'*3528
    audio=caption_lane();entered=threading.Event();published=[]
    def slow(text,message,generation,playback_id):
        entered.set();time.sleep(.8);published.append((text,playback_id))
    audio._publish_caption=slow
    stream=PlaybackStream(0);started=[];began=time.monotonic()
    msg={'type':'reread','runtime_epoch':0,'runtime_playback_epoch':0,'speaker':'pet'}
    try:
        result=stream.play_pcm_stream(Source({},'fixture'),lambda:True,lambda fn:(fn() or True),
            lambda:(started.append(time.monotonic()-began),audio._queue_pcm_caption('这句',msg,0,stream.playback_id,stream)))
        assert entered.is_set() and result['started'] and result['underruns']==0
        assert started[0]<.08 and published==[('这句',stream.playback_id)]
    finally:close_caption_lane(audio)


@pytest.mark.parametrize('invalid',['generation','playback','ended','replaced','closing'])
def test_waiting_caption_is_discarded_after_its_lease_or_playback_expires(invalid):
    audio=caption_lane();calls=[];marker=threading.Event()
    def publish(text,*_):calls.append(text);marker.set()
    audio._publish_caption=publish
    stream=SimpleNamespace(_pcm_active=True,playback_id='a'*32)
    msg={'type':'reread','runtime_epoch':0,'runtime_playback_epoch':0,'speaker':'pet'}
    try:
        with audio._caption_lock:
            assert audio._queue_pcm_caption('旧句',msg,0,'a'*32,stream)
            deadline=time.monotonic()+1
            while audio._pcm_caption_pending and time.monotonic()<deadline:time.sleep(.005)
            assert audio._pcm_caption_pending == {}  # The worker now waits at the publication lock.
            if invalid=='generation':audio._caption_generation+=1
            elif invalid=='playback':audio.runtime_control.control('clear_chat')
            elif invalid=='ended':stream._pcm_active=False
            elif invalid=='replaced':stream.playback_id='b'*32
            else:audio._shutdown.set();audio._stop_pcm_caption_notifications()
        if invalid!='closing':
            fresh=SimpleNamespace(_pcm_active=True,playback_id='c'*32)
            msg['runtime_playback_epoch']=audio.runtime_control.playback_epoch
            audio._queue_pcm_caption('marker',msg,audio._caption_generation,'c'*32,fresh)
            assert marker.wait(1) and calls==['marker']
    finally:close_caption_lane(audio)
    assert calls==([] if invalid=='closing' else ['marker'])


def test_full_caption_slot_keeps_only_latest_capture_without_waiting_for_http():
    audio=caption_lane();entered=threading.Event();release=threading.Event();calls=[]
    stream=SimpleNamespace(_pcm_active=True,playback_id='a'*32)
    msg={'type':'reread','runtime_epoch':0,'runtime_playback_epoch':0,'speaker':'pet'}
    def publish(text,*_):
        calls.append(text)
        if text=='first':entered.set();assert release.wait(1)
    audio._publish_caption=publish
    try:
        audio._queue_pcm_caption('first',msg,0,'a'*32,stream);assert entered.wait(1)
        began=time.monotonic()
        for index in range(20):audio._queue_pcm_caption(str(index),msg,0,'a'*32,stream)
        assert time.monotonic()-began<.05
        assert audio._pcm_caption_pending['pet'][0]=='19'
        release.set()
        deadline=time.monotonic()+1
        while calls!=['first','19'] and time.monotonic()<deadline:time.sleep(.005)
        assert calls==['first','19']
    finally:release.set();close_caption_lane(audio)


def test_ordinary_pause_keeps_caption_for_the_same_still_playing_voice():
    audio=caption_lane();published=threading.Event();calls=[]
    stream=SimpleNamespace(_pcm_active=True,playback_id='a'*32)
    msg={'type':'reread','runtime_epoch':0,'runtime_playback_epoch':0,'speaker':'pet'}
    def publish(*args):calls.append(args);published.set()
    audio._publish_caption=publish
    try:
        with audio._caption_lock:
            audio._queue_pcm_caption('仍在说的这句',msg,0,'a'*32,stream)
            audio.runtime_control.control('pause')
        assert published.wait(1) and calls[0][0]=='仍在说的这句'
        assert calls[0][3]=='a'*32
    finally:close_caption_lane(audio)


def test_caption_pending_slot_is_bounded_independently_for_each_actor():
    audio = Audio.__new__(Audio)
    audio._shutdown = threading.Event()
    audio._pcm_caption_ready = threading.Condition()
    audio._pcm_caption_pending = {}
    for index in range(100):
        for actor in ('main', 'pet'):
            assert audio._queue_pcm_caption(str(index), {'speaker': actor}, 0, 'a'*32, object())
    assert set(audio._pcm_caption_pending) == {'main', 'pet'}
    assert [notice[0] for notice in audio._pcm_caption_pending.values()] == ['99', '99']
