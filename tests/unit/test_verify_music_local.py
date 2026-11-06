"""Music rehearsal contract; HTTP, OBS, processes and recordings are all doubles."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import verify_music_local as tool


def test_music_reads_use_the_operator_header(monkeypatch):
    calls = []
    def get(url, **options):
        calls.append((url, options))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'code': 200, 'data': {}})
    monkeypatch.setattr(tool.requests, 'get', get)
    tool.state()
    assert calls[0][1]['headers'] == {'X-Dafeiyu-Operator': '1'}


def test_mouth_reads_the_http_signal_instead_of_an_old_file(monkeypatch, tmp_path):
    monkeypatch.setattr(tool, 'ROOT', tmp_path)
    calls = []
    value = {'session_count': 1, 'peak': .2, 'playback_id': 'a'*32, 'speaker': 'main'}
    def get(url, **options):
        calls.append((url, options))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: value)
    monkeypatch.setattr(tool.requests, 'get', get)
    assert tool.mouth() == value
    assert calls[0][0] == 'http://127.0.0.1:5500/out/songroom/mouth.json'
    assert calls[0][1]['headers'] == {'X-Dafeiyu-Operator': '1'}


def test_music_controls_use_operator_header_and_current_request_shape(monkeypatch):
    calls=[]
    def post(url, **options):
        calls.append((url,options))
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'code':200,'data':{}})
    monkeypatch.setattr(tool.requests,'post',post)
    tool.control('request','123');tool.control('stop')
    assert all(options['headers']=={'X-Dafeiyu-Operator':'1'} for _,options in calls)
    assert [options['json'] for _,options in calls]==[{'action':'request','keyword':'123'},{'action':'stop'}]


@pytest.mark.parametrize('active,code,expected',[('inactive',0,True),('active',0,False),
    ('failed',0,False),('',1,False),('unknown',0,False)])
def test_companion_preflight_is_fixed_read_only_and_rejects_unknown(monkeypatch,active,code,expected):
    def run(command,**options):
        assert command==['systemctl','--user','show','dafeiyu-companion.service','--property=ActiveState','--value']
        assert options['timeout']==3
        return SimpleNamespace(returncode=code,stdout=active)
    monkeypatch.setattr(tool.subprocess,'run',run)
    assert tool.companion_stopped() is expected


@pytest.mark.parametrize('change',[
    {'current_source':'recommendation'}, {'preparing':True}, {'stopping':True},
    {'current_playback_id':None}, {'current_playback_id':'/private/path'}, {'playing':False}])
def test_old_or_unproven_music_is_not_new_request_playback(change):
    song={'current_source':'request','playing':True,'current_playback_id':'a'*32,**change}
    assert not tool.playing_request(song,'b'*32)
    assert not tool.playing_request({'current_source':'request','playing':True,'current_playback_id':'a'*32},'a'*32)


@pytest.mark.parametrize('change',[
    {'session_count':True}, {'session_count':2}, {'source_pid':0}, {'speaker':'pet'},
    {'playback_id':'/private/path'}, {'updated_at':0}, {'updated_at':float('nan')}])
def test_stale_wrong_or_unproven_voice_is_rejected(change):
    value={'session_count':1,'source_pid':100,'speaker':'main','playback_id':'f'*32,
           'updated_at':tool.time.time(),**change}
    with pytest.raises(RuntimeError):tool.voice_key(value,'main')


@pytest.fixture
def scenario(monkeypatch, tmp_path):
    monkeypatch.setattr(tool, 'ROOT', tmp_path)
    audio = tmp_path/'out'/'reply.wav'
    audio.parent.mkdir();audio.write_bytes(b'local fixture')
    state = SimpleNamespace(calls=[], song={}, replayed=False, recording=False, stream=False,
        companion=False, relay=False, mode='running', game='manual', source='waiting_live',
        clock=0., generation=0, fail=None, physical_muted=True, voice_id='f'*32, reports=[])
    state.song = dict(available=True, playing=False, preparing=False, current_playback_id=None,
        current_title='', current_source='request', queued_count=0, queued_titles=[], pending_requests=[], resolving='', last_error='')
    def runtime(path, data=None):
        state.calls.append((path, data))
        if path == '/runtime/status':
            return dict(ready=True, mode=state.mode, pending=0, inflight=False, cancelling=False,
                audio_muted=False, epoch=1, model_requests=0, media_backend='python-capability')
        if path == '/game/status':return {'mode': state.game}
        if path == '/broadcast/status':return {'source_state': state.source}
        if path == '/send':
            assert data['type'] == 'replay' and data['data']['speaker'] == 'main'
            assert data['data']['content'] == '这是已有语音的原文。'
            state.replayed = True
            return {'accepted': True, 'state': 'dispatched'}
        raise AssertionError(path)
    def control(action, keyword=''):
        state.calls.append((action, keyword))
        if action == 'request':
            state.generation += 1
            state.song.update(playing=True, current_title=keyword,
                              current_playback_id=f'{state.generation:032x}')
        elif action in ('skip', 'stop'):
            state.song.update(playing=False, current_playback_id=None, current_title='')
            if action=='stop' and state.fail=='stop_music_ack':raise RuntimeError('synthetic lost acknowledgement')
            if action == state.fail:state.voice_id = 'e'*32
        return dict(state.song)
    def mouth():
        return dict(session_count=int(state.replayed), playback_id=state.voice_id, source_pid=100,
                    speaker='main', peak=.2 if state.replayed else 0, updated_at=tool.time.time())
    class OBS:
        audio_peaks = {'主播声音': .2}
        async def __aenter__(self):return self
        async def __aexit__(self, *_):pass
        async def local_encoded_stream(self, action):
            assert action == 'status'
            return dict(local_encoded_output=state.stream, public_stream_active=False,
                        physical_outputs_muted=state.physical_muted)
        async def call(self, method, data=None):
            state.calls.append((method, data))
            if method == 'GetStreamStatus':return {'outputActive': state.stream}
            if method == 'GetRecordStatus':
                if state.recording:self.audio_peaks['主播声音']=.2
                return {'outputActive': state.recording}
            if method == 'GetProfileList':return {'currentProfileName': '伴侣本地采集'}
            if method == 'GetInputSettings':return {'inputSettings': {'device_id': 'dafeiyu_stream.monitor'}}
            if method == 'StartRecord':
                state.recording=True
                if state.fail=='start_record_ack':raise RuntimeError('synthetic lost acknowledgement')
                return {}
            if method == 'StopRecord':
                if state.fail=='stop_record':raise RuntimeError('synthetic stop failure')
                state.recording=False
                return {'outputPath': '/local/test.mkv'}
            if method == 'GetStats':return {'cpuUsage': 1}
            raise AssertionError(method)
    async def sleep(seconds):
        state.clock += seconds
        if state.fail=='pause_before_request':state.mode='paused'
    monkeypatch.setattr(tool, 'api', runtime, raising=False)
    monkeypatch.setattr(tool, 'state', lambda: dict(state.song))
    monkeypatch.setattr(tool, 'control', control)
    monkeypatch.setattr(tool, 'mouth', mouth)
    monkeypatch.setattr(tool, 'OBS', OBS)
    monkeypatch.setattr(tool, 'companion_stopped', lambda: not state.companion, raising=False)
    monkeypatch.setattr(tool, 'relay_status', lambda: {'running':state.relay, 'ready':state.relay}, raising=False)
    monkeypatch.setattr(tool, 'audio_route', lambda: dict(enabled=True, virtual_sink_present=True,
        default_sink='dafeiyu_stream', physical_outputs_muted=state.physical_muted))
    monkeypatch.setattr(tool.time, 'monotonic', lambda: state.clock)
    monkeypatch.setattr(tool.asyncio, 'sleep', sleep)
    monkeypatch.setattr(tool, 'enable', lambda: pytest.fail('must not change system audio'), raising=False)
    def report(value):
        state.reports.append(value)
        return tmp_path/'verification.json'
    monkeypatch.setattr(tool, 'save_report', report, raising=False)
    args=SimpleNamespace(audio=audio, text='这是已有语音的原文。', song_id='123', song_b=None, actor='main')
    return state, args


def test_same_song_replay_is_verified_by_new_playback_identity_and_never_starts_output(scenario):
    state,args=scenario
    result=asyncio.run(tool.verify(args))
    assert result['passed'] and result['song_a_playback_id'] != result['song_b_playback_id']
    assert result['speech_playback_id'] == 'f'*32
    assert [name for name,_ in state.calls if name in ('request','skip','stop')] == ['request','request','skip','request','stop']
    assert [name for name,_ in state.calls if name in ('StartRecord','StopRecord')] == ['StartRecord','StopRecord']
    assert not state.recording and not state.stream
    assert all(name not in ('/runtime/control','start','StartStream','StopStream') for name,_ in state.calls)


@pytest.mark.parametrize('busy', ['recording','stream','companion','relay','mode','game','source','physical_muted','music'])
def test_existing_work_or_unsafe_state_is_rejected_without_music_or_recording_changes(scenario, busy):
    state,args=scenario
    if busy in ('recording','stream','companion','relay'):setattr(state,busy,True)
    elif busy=='mode':state.mode='paused'
    elif busy=='game':state.game='auto'
    elif busy=='source':state.source='live'
    elif busy=='physical_muted':state.physical_muted=False
    else:state.song['playing']=True
    with pytest.raises((RuntimeError,ValueError)):
        asyncio.run(tool.verify(args))
    assert all(name not in ('request','skip','stop','StartRecord','StopRecord','/send','/runtime/control') for name,_ in state.calls)


@pytest.mark.parametrize('operation',['skip','stop'])
def test_voice_replacement_fails_and_closes_only_the_owned_recording(scenario, operation):
    state,args=scenario;state.fail=operation
    with pytest.raises(RuntimeError):asyncio.run(tool.verify(args))
    assert not state.recording
    assert sum(name=='StartRecord' for name,_ in state.calls)==1
    assert sum(name=='StopRecord' for name,_ in state.calls)==1
    assert all(name not in ('/runtime/control','StartStream','StopStream') for name,_ in state.calls)


def test_lost_record_start_receipt_is_reported_but_unknown_recording_is_not_stopped(scenario):
    state,args=scenario;state.fail='start_record_ack'
    with pytest.raises(RuntimeError):asyncio.run(tool.verify(args))
    assert state.recording and all(name!='StopRecord' for name,_ in state.calls)
    assert not state.reports[-1]['passed']
    assert state.reports[-1]['cleanup_errors']==['recording_start_unverified']


def test_recording_cleanup_failure_never_reports_passed_or_retries_the_stop(scenario):
    state,args=scenario;state.fail='stop_record'
    with pytest.raises(RuntimeError):asyncio.run(tool.verify(args))
    assert sum(name=='StopRecord' for name,_ in state.calls)==1
    assert not state.reports[-1]['passed']
    assert state.reports[-1]['cleanup_errors']==['recording_cleanup_failed']


@pytest.mark.parametrize('settles',[True,False])
def test_record_stop_waits_for_encoder_completion_without_pressing_stop_twice(scenario, monkeypatch, settles):
    state,args=scenario
    original=tool.OBS.call
    remaining=[2]
    async def delayed(self, method, data=None):
        if method=='GetRecordStatus' and not state.recording and any(name=='StopRecord' for name,_ in state.calls):
            if remaining[0] or not settles:
                remaining[0]-=1
                return {'outputActive':True}
        return await original(self,method,data)
    monkeypatch.setattr(tool.OBS,'call',delayed)
    if settles:
        assert asyncio.run(tool.verify(args))['passed']
    else:
        with pytest.raises(RuntimeError):asyncio.run(tool.verify(args))
        assert state.reports[-1]['cleanup_errors']==['recording_stop_unverified']
    assert sum(name=='StopRecord' for name,_ in state.calls)==1


def test_pause_during_initial_wait_does_not_stop_unowned_music(scenario):
    state,args=scenario;state.fail='pause_before_request'
    with pytest.raises(RuntimeError):asyncio.run(tool.verify(args))
    assert all(name not in ('request','skip','stop','StartRecord','StopRecord','/send') for name,_ in state.calls)


def test_lost_music_stop_receipt_is_not_retried_or_reported_as_clean(scenario):
    state,args=scenario;state.fail='stop_music_ack'
    with pytest.raises(RuntimeError):asyncio.run(tool.verify(args))
    assert sum(name=='stop' for name,_ in state.calls)==1
    assert not state.recording and not state.reports[-1]['passed']
    assert state.reports[-1]['cleanup_errors']==['music_stop_unverified']
