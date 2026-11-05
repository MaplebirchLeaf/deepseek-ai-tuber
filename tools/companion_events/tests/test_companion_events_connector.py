import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from tools.companion_events.connector import CompanionEvents, disconnected

TOKEN='a'*64
class Fixture:
    def __init__(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.root.chmod(0o700)
        self.exe=self.root/'pipe_client.exe';self.exe.write_text('never executed')
        self.env=self.root/'runtime-env.json';self.env.write_text(json.dumps({'WINEPREFIX':str(self.root/'prefix'),'WINELOADER':str(self.exe),'WINESERVER':str(self.exe)}))
        self.owner=self.root/'owner.json';self.owner.write_text(json.dumps({'protocol':1,'token':TOKEN,'transport_path':str(self.exe),'runtime_env_path':str(self.env)}));self.owner.chmod(0o600)
        self.config={'companion_events':{'enabled':True,'owner_file':str(self.owner)}}
    def close(self):self.temp.cleanup()

class FakeProcess:
    requests=[]
    replies=[]
    envs=[]
    def __init__(self,*args,**kwargs):self.returncode=0;self.killed=False;self.envs.append(kwargs.get('env'))
    def communicate(self,data=None,timeout=None):
        if data is None:return b'',None
        request=json.loads(data);self.requests.append(request)
        value=self.replies.pop(0)
        if isinstance(value,BaseException):raise value
        frame={'type':'invoke-res','channel':request['channel'],'callId':request['callId'],'data':value}
        return json.dumps(frame).encode(),None
    def kill(self):self.killed=True
    def terminate(self):self.killed=True

PROBE={'protocol':1,'adapter':'deepseek-public-im-v1'}
def receipt():return {'connection':'live','source_instance':'fixture','room_key':'b'*64,'heartbeat_at':1800000000,'degraded':False,'batch_id':'fixture-1','events':[{'event_id':'1','kind':'comment','username':'甲','text':'你好','quantity':1,'received_at':1800000000}]}

class ConnectorTest(unittest.TestCase):
    def setUp(self):
        self.f=Fixture();FakeProcess.requests=[];FakeProcess.replies=[];FakeProcess.envs=[]
        self.display_patch=patch('tools.companion_local.client.display_environment',return_value={
            'DISPLAY':':7','XAUTHORITY':'/fixture/auth.current-boot',
            'WAYLAND_DISPLAY':'wayland-fixture','XDG_RUNTIME_DIR':'/run/user/1000'})
        self.display_lookup=self.display_patch.start();self.addCleanup(self.display_patch.stop)
    def tearDown(self):self.f.close()
    def source(self):return CompanionEvents(self.f.root,self.f.config)
    def test_disabled_does_not_read_files_or_launch_anything(self):
        with patch('tools.companion_events.connector._private_json',side_effect=AssertionError('no file read')),patch('subprocess.Popen',side_effect=AssertionError('no child')):
            c=CompanionEvents(self.f.root,{});self.assertEqual(c.poll(),disconnected());self.assertEqual(c.ack('x'),{'acknowledged':False});c.close()
    def test_missing_or_unsafe_owner_file_has_no_transport_sideeffect(self):
        with patch('subprocess.Popen',side_effect=AssertionError('no child')):
            self.f.owner.chmod(0o644);self.assertEqual(self.source().poll(),disconnected())
            self.f.owner.unlink();os.mkfifo(self.f.owner,0o600);self.assertEqual(self.source().poll(),disconnected())
    def test_unpatched_app_gets_only_credential_free_probe(self):
        FakeProcess.replies=[None]
        with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',FakeProcess):self.assertEqual(self.source().poll(),disconnected())
        self.assertEqual(len(FakeProcess.requests),1);request=FakeProcess.requests[0];self.assertEqual(request['data'],['DFY_PUBLIC_EVENTS_PROBE',[]]);self.assertNotIn(TOKEN,json.dumps(request))
    def test_poll_ack_are_fixed_methods_with_no_secret_in_receipt_or_child_env(self):
        FakeProcess.replies=[PROBE,receipt(),PROBE,{'acknowledged':True}]
        with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',FakeProcess),patch.dict(os.environ,{'OPENAI_API_KEY':'ENV_SECRET','FISH_AUDIO_KEY':'ENV_SECRET'}):
            c=self.source();result=c.poll();self.assertEqual(result,receipt());self.assertTrue(c.ack('fixture-1')['acknowledged']);c.close()
        self.assertNotIn(TOKEN,json.dumps(result));self.assertEqual([r['data'][0] for r in FakeProcess.requests],['DFY_PUBLIC_EVENTS_PROBE','DFY_PUBLIC_EVENTS_POLL','DFY_PUBLIC_EVENTS_PROBE','DFY_PUBLIC_EVENTS_ACK'])
        self.assertTrue(all('OPENAI_API_KEY' not in e and 'FISH_AUDIO_KEY' not in e for e in FakeProcess.envs))
    def test_unknown_frames_float_heartbeat_and_nonlive_events_fail_closed(self):
        for change in [{'cookie':'DO_NOT_COPY'},{'heartbeat_at':1800000000.5},{'connection':'attached'}]:
            r=receipt();r.update(change);FakeProcess.replies=[PROBE,r]
            with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',FakeProcess):self.assertEqual(self.source().poll(),disconnected())
    def test_no_running_official_app_never_launches_wine(self):
        with patch('tools.companion_local.client.app_running',return_value=False),patch('subprocess.Popen',side_effect=AssertionError('no child')):self.assertEqual(self.source().poll(),disconnected())
    def test_stale_runtime_display_is_replaced_by_actual_main_display(self):
        runtime=json.loads(self.f.env.read_text());runtime.update(DISPLAY='',XAUTHORITY='/stale/auth',WAYLAND_DISPLAY='stale-wayland')
        self.f.env.write_text(json.dumps(runtime));FakeProcess.replies=[PROBE,receipt()]
        with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',FakeProcess):
            self.assertEqual(self.source().poll(),receipt())
        for env in FakeProcess.envs:
            self.assertEqual(env['DISPLAY'],':7');self.assertEqual(env['XAUTHORITY'],'/fixture/auth.current-boot')
            self.assertEqual(env['WAYLAND_DISPLAY'],'wayland-fixture')
    def test_invalid_or_ambiguous_display_never_launches_transport(self):
        self.display_lookup.side_effect=ValueError('no unique main display')
        with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',side_effect=AssertionError('no child')):
            self.assertEqual(self.source().poll(),disconnected())
    def test_timeout_has_no_retry_and_fixed_disconnected_result(self):
        FakeProcess.replies=[subprocess.TimeoutExpired('fixed-transport',0.5)]
        with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',FakeProcess):self.assertEqual(self.source().poll(),disconnected())
        self.assertEqual(len(FakeProcess.requests),1)
    def test_close_only_terminates_its_own_inflight_transport(self):
        begun=threading.Event();finish=threading.Event();processes=[];result=[]
        class Blocking(FakeProcess):
            def __init__(self,*a,**k):super().__init__(*a,**k);processes.append(self)
            def communicate(self,*a,**k):begun.set();finish.wait(1);return b'{}',None
            def terminate(self):self.killed=True;finish.set()
        c=self.source()
        with patch('tools.companion_local.client.app_running',return_value=True),patch('subprocess.Popen',Blocking):
            t=threading.Thread(target=lambda:result.append(c.poll()));t.start();self.assertTrue(begun.wait(1));c.close();t.join(1)
        self.assertFalse(t.is_alive());self.assertTrue(processes[0].killed);self.assertEqual(result,[disconnected()])

if __name__=='__main__':unittest.main()
