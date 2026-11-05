"""Fake Edge network and real local FFmpeg decode; no service requests."""
import asyncio
import subprocess
import time

import aiohttp
import edge_tts
import pytest
from utils.audio_handle.edge_pcm_stream import EdgePCMSource, single_attempt_stream
from utils.audio_handle.fish_pcm_stream import FishPCMSource
from utils.audio_handle.pcm_stream import PCMSource


def state():
    return dict(partial_text=b'',offset_compensation=0,last_duration_offset=0,
        stream_was_called=False,chunk_audio_bytes=0,cumulative_audio_bytes=0)


async def collect_async(generator):return [item async for item in generator]


def collect(source,seconds=3):
    result=[];end=time.monotonic()+seconds
    while time.monotonic()<end:
        chunk=source.take()
        if chunk==b'':return b''.join(result)
        if chunk is not None:result.append(chunk)
    pytest.fail('bounded fake source did not finish')


def test_single_attempt_matches_sdk_successful_segmentation_and_offset_state(monkeypatch):
    async def one(self):
        payload=self.state['partial_text'];self.state['chunk_audio_bytes']+=len(payload)
        self.state['cumulative_audio_bytes']+=len(payload);self.state['offset_compensation']+=1
        yield {'type':'audio','data':payload}
    monkeypatch.setattr(edge_tts.Communicate,'_Communicate__stream',one)
    original=edge_tts.Communicate('你好，世界。 '*3000,voice='zh-CN-XiaoxiaoNeural')
    bounded=edge_tts.Communicate('你好，世界。 '*3000,voice='zh-CN-XiaoxiaoNeural')
    expected=asyncio.run(collect_async(original.stream()))
    actual=asyncio.run(collect_async(single_attempt_stream(bounded)))
    assert actual==expected and len(actual)>1 and bounded.state==original.state


def test_single_attempt_403_is_not_retried_or_repaired(monkeypatch):
    calls=[]
    async def reject(self):
        calls.append(True)
        raise aiohttp.ClientResponseError(None,(),status=403,message='PRIVATE_RESPONSE')
        yield
    monkeypatch.setattr(edge_tts.Communicate,'_Communicate__stream',reject)
    communicator=edge_tts.Communicate('test',voice='zh-CN-XiaoxiaoNeural')
    with pytest.raises(aiohttp.ClientResponseError):
        asyncio.run(collect_async(single_attempt_stream(communicator)))
    assert calls==[True]


def test_unknown_sdk_version_fails_closed_without_using_public_stream(monkeypatch):
    import utils.audio_handle.edge_pcm_stream as module
    communicator=edge_tts.Communicate('test',voice='zh-CN-XiaoxiaoNeural')
    monkeypatch.setattr(module.importlib.metadata,'version',lambda _: 'future-version')
    with pytest.raises(ValueError,match='^edge_stream_sdk_unsupported$'):
        asyncio.run(collect_async(single_attempt_stream(communicator)))
    assert communicator.state['stream_was_called'] is False


@pytest.fixture
def mp3():
    return subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i',
        'sine=frequency=440:duration=0.8','-ar','24000','-ac','1','-f','mp3','pipe:1'])


def fake_edge(monkeypatch,mp3,*,stalled=False):
    options=[];closed=[]
    class Fake:
        def __init__(self,**kwargs):
            options.append(kwargs);self.state=state();self.texts=iter([b'one'])
        async def _Communicate__stream(self):
            try:
                if stalled:await asyncio.Event().wait()
                for at in range(0,len(mp3),512):
                    yield {'type':'audio','data':mp3[at:at+512]}
                    await asyncio.sleep(0)
            finally:closed.append(True)
    monkeypatch.setattr(edge_tts,'Communicate',Fake)
    return options,closed


def data():return {'voice':'zh-CN-XiaoxiaoNeural','rate':'+5%','volume':'-2%','proxy':'http://127.0.0.1:10000','streaming':True}


def test_edge_preserves_voice_parameters_and_uses_its_own_fixed_decoder(monkeypatch,mp3):
    import utils.audio_handle.edge_pcm_stream as module
    options,closed=fake_edge(monkeypatch,mp3)
    processes=[];spawn=subprocess.Popen
    def owned(args,**kwargs):
        p=spawn(args,**kwargs);processes.append((p,args));return p
    monkeypatch.setattr(module.subprocess,'Popen',owned)
    source=EdgePCMSource(data(),'hello "test"')
    assert isinstance(source,PCMSource) and not isinstance(source,FishPCMSource) and not options
    source.start();pcm=collect(source)
    assert len(pcm)>44100 and len(pcm)%2==0 and pcm[:4]!=b'RIFF'
    assert len(processes)==1 and processes[0][0].poll()==0 and closed==[True]
    args=processes[0][1]
    assert args[args.index('-i')+1]=='pipe:0' and args[-1]=='pipe:1'
    assert 'http://127.0.0.1:10000' not in args
    assert {k:options[0][k] for k in ['voice','rate','volume','proxy']}=={k:data()[k] for k in ['voice','rate','volume','proxy']}
    assert options[0]['text']=='hello test' and source._process is None


def test_close_is_immediate_and_reaps_only_the_sources_decoder_and_feeder(monkeypatch,mp3):
    import utils.audio_handle.edge_pcm_stream as module
    options,closed=fake_edge(monkeypatch,mp3,stalled=True)
    processes=[];spawn=subprocess.Popen
    def owned(*args,**kwargs):
        p=spawn(*args,**kwargs);processes.append(p);return p
    monkeypatch.setattr(module.subprocess,'Popen',owned)
    source=EdgePCMSource(data(),'test');source.start()
    deadline=time.monotonic()+1
    while not options and time.monotonic()<deadline:time.sleep(.005)
    assert options and len(processes)==1
    began=time.monotonic();source.close()
    assert time.monotonic()-began<.1
    source._thread.join(timeout=1)
    assert not source._thread.is_alive() and processes[0].poll() is not None and closed==[True]


def test_fish_and_edge_share_the_same_bounded_network_slots():
    assert EdgePCMSource._network_slots is FishPCMSource._network_slots is PCMSource._network_slots
