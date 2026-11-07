"""Bounded primary/backup routing; synthetic keys and local SDK doubles only."""
import asyncio
import json
import logging
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, APIStatusError

from capabilities.executor import CapabilityRejected
from capabilities.provider import RawProvider


@pytest.fixture(autouse=True)
def no_live_keys(monkeypatch):
    for key in ('DEEPSEEK_API_KEY','OPENAI_API_KEY','DEEPSEEK_FALLBACK_API_KEY'):
        monkeypatch.delenv(key,raising=False)


def settings(mode='auto',key='BACKUP_SYNTHETIC'):
    return {'openai':{'api':'https://primary.invalid/v1','api_key':'PRIMARY_SYNTHETIC'},
        'chatgpt':{'model':'primary-model'},'llm_failover':{'mode':mode,'api_key':key}}


def error(status,body=None):
    return APIStatusError('PRIVATE_ERROR',response=httpx.Response(status,
        request=httpx.Request('POST','https://private.invalid/PRIVATE_URL'),headers={'Retry-After':'17'}),
        body=body or {'error':{'code':'temporary'}})


def fixture(values=None,actions=None,**options):
    values=values or settings();events=[];created=[];closed=[];actions=actions or {}
    class Config:
        config=values
        def get(self,*keys):
            value=self.config
            for key in keys:value=value.get(key)
            return value
    def factory(**config):
        created.append(config);key=config['api_key'];route='primary' if key.startswith('PRIMARY') else 'backup'
        async def create(**request):
            events.append((route,key,request))
            queued=actions.get(route,[]);outcome=queued.pop(0) if queued else None
            if isinstance(outcome,Exception):raise outcome
            if outcome is not None:await outcome()
            return SimpleNamespace(model_dump=lambda **_: {'choices':[]})
        async def close():closed.append(key)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),close=close)
    return RawProvider(Config(),factory,**options),events,created,closed


BODY={'messages':[{'role':'user','content':'PRIVATE_PROMPT'}],'max_tokens':64}


@pytest.mark.parametrize('failure',[408,429,500,503,'connection','timeout'])
def test_auto_uses_dedicated_backup_once_for_transient_primary_failure(failure,caplog):
    cause=(error(failure) if type(failure)is int else TimeoutError() if failure=='timeout' else
        APIConnectionError(message='PRIVATE_ERROR',request=httpx.Request('POST','https://private.invalid')))
    p,events,created,closed=fixture(actions={'primary':[cause]})
    async def run():
        try:assert await p.complete(BODY,'pet')=={'choices':[]}
        finally:await p.aclose()
    with caplog.at_level(logging.WARNING,logger='capabilities.provider'):asyncio.run(run())
    assert [(r,k)for r,k,_ in events]==[('primary','PRIMARY_SYNTHETIC'),('backup','BACKUP_SYNTHETIC')]
    assert events[1][2]['model']=='deepseek-flash' and created[1]['base_url']=='https://api.deepseek.com'
    assert all(item['max_retries']==0 for item in created) and len(created)==2 and len(closed)==2
    assert all(request['messages']==BODY['messages'] for _,_,request in events)
    assert 'PRIVATE' not in caplog.text and 'SYNTHETIC' not in caplog.text and 'invalid' not in caplog.text


@pytest.mark.parametrize('failure',[400,401,402,403,404,422])
def test_rejection_or_configuration_error_never_triggers_backup(failure):
    cause=error(failure);p,events,_,_=fixture(actions={'primary':[cause]})
    async def run():
        try:
            with pytest.raises(APIStatusError)as caught:await p.complete(BODY,'main')
            assert caught.value is cause
        finally:await p.aclose()
    asyncio.run(run());assert len(events)==1 and events[0][0]=='primary'


def test_explicit_content_filter_does_not_failover_even_with_503():
    cause=error(503,{'error':{'code':'content_filter'}});p,events,_,_=fixture(actions={'primary':[cause]})
    async def run():
        try:
            with pytest.raises(APIStatusError) as caught:await p.complete(BODY,'pet')
            assert caught.value is cause
            await p.complete(BODY,'main')
        finally:await p.aclose()
    asyncio.run(run());assert [route for route,_,_ in events]==['primary','primary']


@pytest.mark.parametrize('mode,key',[('off','BACKUP_SYNTHETIC'),('auto','')])
def test_off_or_unconfigured_backup_keeps_one_primary_request_and_full_budget(mode,key):
    p,events,created,_=fixture(settings(mode,key),{'primary':[error(503)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'):await p.complete(BODY,'main')
        finally:await p.aclose()
    asyncio.run(run());assert len(events)==1 and created[0]['timeout']==20 and events[0][2]['timeout']==20


def test_manual_backup_never_borrows_primary_key_or_primary_environment(monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY','PRIMARY_ENVIRONMENT')
    p,events,_,_=fixture(settings('backup',''))
    async def run():
        with pytest.raises(CapabilityRejected,match='^provider_unconfigured$'):await p.complete(BODY,'pet')
        monkeypatch.setenv('DEEPSEEK_FALLBACK_API_KEY','BACKUP_ENVIRONMENT')
        try:await p.complete(BODY,'pet')
        finally:await p.aclose()
    asyncio.run(run());assert [(r,k)for r,k,_ in events]==[('backup','BACKUP_ENVIRONMENT')]


def test_auto_circuit_is_shared_between_actors_and_reprobes_after_cooldown(monkeypatch):
    import capabilities.provider as module
    assert module.PRIMARY_COOLDOWN_SECONDS==30
    monkeypatch.setattr(module,'PRIMARY_COOLDOWN_SECONDS',.03)
    p,events,_,_=fixture(actions={'primary':[error(503)]})
    async def run():
        try:
            await p.complete(BODY,'main');await p.complete(BODY,'pet')
            await asyncio.sleep(.04);await p.complete(BODY,'main')
        finally:await p.aclose()
    asyncio.run(run());assert [r for r,_,_ in events]==['primary','backup','backup','primary']


def test_backup_failure_is_final_and_never_produces_a_third_attempt():
    p,events,_,_=fixture(actions={'primary':[error(503)],'backup':[error(502)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'):await p.complete(BODY,'pet')
        finally:await p.aclose()
    asyncio.run(run());assert [r for r,_,_ in events]==['primary','backup']


def test_both_transient_routes_cool_down_without_more_http_and_half_open_once(monkeypatch):
    import capabilities.provider as module
    monkeypatch.setattr(module,'PRIMARY_COOLDOWN_SECONDS',.03)
    p,events,_,_=fixture(actions={'primary':[error(503)],'backup':[error(502)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'): await p.complete(BODY,'main')
            started=time.monotonic()
            with pytest.raises(CapabilityRejected,match='^provider_cooling_down$'): await p.complete(BODY,'pet')
            assert time.monotonic()-started<.1
            assert [route for route,_,_ in events]==['primary','backup']
            await asyncio.sleep(.04)
            await p.complete(BODY,'pet')
        finally: await p.aclose()
    asyncio.run(run())
    assert [route for route,_,_ in events]==['primary','backup','primary']


def test_burst_from_both_actors_does_not_hammer_two_unavailable_sources():
    p,events,_,_=fixture(actions={'primary':[error(503)],'backup':[error(503)]})
    async def run():
        try:
            started=time.monotonic()
            for index in range(50):
                with pytest.raises(CapabilityRejected,match='^provider_unavailable$' if index==0 else '^provider_cooling_down$'):
                    await p.complete(BODY,'main' if index%2 else 'pet')
            assert time.monotonic()-started<1
        finally:await p.aclose()
    asyncio.run(run());assert [route for route,_,_ in events]==['primary','backup']


def test_backup_cooldown_never_redirects_manual_mode_to_primary():
    p,events,_,_=fixture(settings('backup'),{'backup':[error(503)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'): await p.complete(BODY,'pet')
            with pytest.raises(CapabilityRejected,match='^provider_cooling_down$'): await p.complete(BODY,'main')
        finally: await p.aclose()
    asyncio.run(run());assert [route for route,_,_ in events]==['backup']


def test_backup_binding_rotation_recovers_without_resetting_failed_primary():
    values=settings();p,events,_,_=fixture(values,{'primary':[error(503)],'backup':[error(502)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'): await p.complete(BODY,'main')
            values['llm_failover']['api_key']='BACKUP_ROTATED'
            await p.complete(BODY,'pet')
        finally: await p.aclose()
    asyncio.run(run())
    assert [(route,key) for route,key,_ in events]==[
        ('primary','PRIMARY_SYNTHETIC'),('backup','BACKUP_SYNTHETIC'),('backup','BACKUP_ROTATED')]


def test_primary_binding_rotation_does_not_rearm_a_failed_backup():
    values=settings();p,events,_,_=fixture(values,{'primary':[error(503)],'backup':[error(502)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'): await p.complete(BODY,'main')
            values['openai']['api_key']='PRIMARY_ROTATED'
            await p.complete(BODY,'pet')
            values['llm_failover']['mode']='backup'
            with pytest.raises(CapabilityRejected,match='^provider_cooling_down$'): await p.complete(BODY,'main')
        finally: await p.aclose()
    asyncio.run(run())
    assert [(route,key) for route,key,_ in events]==[
        ('primary','PRIMARY_SYNTHETIC'),('backup','BACKUP_SYNTHETIC'),('primary','PRIMARY_ROTATED')]


def test_primary_retry_after_survives_while_backup_recovers(monkeypatch):
    import capabilities.provider as module
    monkeypatch.setattr(module,'PRIMARY_COOLDOWN_SECONDS',.03)
    cause=error(429);cause.response.headers['Retry-After']='1'
    p,events,_,_=fixture(actions={'primary':[cause],'backup':[error(503)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'): await p.complete(BODY,'main')
            await asyncio.sleep(.04)
            await p.complete(BODY,'pet')
        finally: await p.aclose()
    asyncio.run(run())
    assert [route for route,_,_ in events]==['primary','backup','backup']


def test_failed_backup_does_not_shorten_an_available_primary_budget():
    values=settings('backup');p,events,_,_=fixture(values,{'backup':[error(503)]})
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unavailable$'): await p.complete(BODY,'pet')
            values['llm_failover']['mode']='auto'
            await p.complete(BODY,'main')
        finally: await p.aclose()
    asyncio.run(run())
    assert [route for route,_,_ in events]==['backup','primary']
    assert events[-1][2]['timeout']==20


def test_success_log_distinguishes_recovered_backup_without_private_detail(caplog):
    p,_,_,_=fixture(actions={'primary':[error(503)]})
    async def run():
        try: await p.complete(BODY,'pet')
        finally: await p.aclose()
    with caplog.at_level(logging.WARNING,logger='capabilities.provider'): asyncio.run(run())
    successes=[json.loads(r.getMessage().split(' ',1)[1]) for r in caplog.records
        if r.getMessage().startswith('PROVIDER_SUCCESS ')]
    assert len(successes)==1 and successes[0]['route']=='backup' and successes[0]['actor']=='pet'
    assert set(successes[0])=={'route','actor','elapsed_ms'} and type(successes[0]['elapsed_ms']) is int
    assert all(word not in caplog.text for word in ('PRIVATE','SYNTHETIC','invalid'))


@pytest.mark.parametrize('request_class,code',[('welcome','welcome_timeout'),('gift','provider_unavailable')])
def test_short_social_two_attempts_share_one_total_deadline(monkeypatch,caplog,request_class,code):
    import capabilities.provider as module
    monkeypatch.setattr(module,'WELCOME_DEADLINE_SECONDS',.04)
    monkeypatch.setattr(module,'GIFT_DEADLINE_SECONDS',.04,raising=False)
    cancelled=[]
    async def stall():
        try:await asyncio.Event().wait()
        finally:cancelled.append(True)
    p,events,created,_=fixture(actions={'primary':[stall],'backup':[stall]})
    async def run():
        started=time.monotonic()
        try:
            with pytest.raises(CapabilityRejected,match='^'+code+'$'):
                await p.complete(BODY,'pet',request_class=request_class)
            assert time.monotonic()-started<.3
        finally:await p.aclose()
    with caplog.at_level(logging.WARNING,logger='capabilities.provider'):asyncio.run(run())
    assert len(events)==2 and cancelled==[True,True] and all(x['max_retries']==0 for x in created)
    if request_class=='welcome':assert 'PROVIDER_FAILURE' not in caplog.text
    assert 'PRIVATE' not in caplog.text and 'SYNTHETIC' not in caplog.text


@pytest.mark.parametrize('suppresses',[False,True])
@pytest.mark.parametrize('request_class',[None,'gift'])
def test_owner_cancellation_never_starts_backup(suppresses,request_class):
    async def run():
        started=asyncio.Event()
        async def pending():
            started.set()
            try:await asyncio.Event().wait()
            except asyncio.CancelledError:
                if not suppresses:raise
                raise APIConnectionError(message='PRIVATE',request=httpx.Request('POST','https://private.invalid'))
        p,events,_,_=fixture(actions={'primary':[pending]})
        try:
            task=asyncio.create_task(p.complete(BODY,'pet',request_class=request_class));await started.wait();task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
            assert [r for r,_,_ in events]==['primary']
        finally:await p.aclose()
    asyncio.run(run())


def test_private_profile_hot_reload_rotates_each_pool_and_preserves_legacy_cache(tmp_path):
    path=tmp_path/'profile.json';values=settings('off');path.write_text(json.dumps(values));path.chmod(0o600)
    p,events,created,closed=fixture(settings('off'),config_path=path)
    def save(value):
        staged=tmp_path/'next.json';staged.write_text(json.dumps(value));staged.chmod(0o600);staged.replace(path)
    async def run():
        try:
            await p.complete(BODY,'main')
            values['openai']={'api':'https://new-primary.invalid/v1','api_key':'PRIMARY_NEW'};values['chatgpt']['model']='new-model';save(values)
            await p.complete(BODY,'main')
            assert closed==['PRIMARY_SYNTHETIC'] and events[-1][2]['model']=='new-model'
            values['llm_failover']={'mode':'backup','api_key':'BACKUP_FIRST'};save(values);await p.complete(BODY,'pet')
            values['llm_failover']['api_key']='BACKUP_NEW';save(values);await p.complete(BODY,'pet')
            assert closed==['PRIMARY_SYNTHETIC','BACKUP_FIRST']
        finally:await p.aclose()
    asyncio.run(run())
    assert [k for _,k,_ in events]==['PRIMARY_SYNTHETIC','PRIMARY_NEW','BACKUP_FIRST','BACKUP_NEW']
    assert events[-1][2]['model']=='deepseek-flash' and created[-1]['base_url']=='https://api.deepseek.com'
    assert sorted(closed)==sorted(['PRIMARY_SYNTHETIC','PRIMARY_NEW','BACKUP_FIRST','BACKUP_NEW'])


@pytest.mark.parametrize('unsafe',['permissions','symlink','url','control'])
def test_hot_profile_permission_or_endpoint_tampering_cannot_send_credentials(tmp_path,unsafe):
    path=tmp_path/'profile.json';values=settings('backup')
    if unsafe=='url':values['llm_failover']['api']='https://user:secret@redirect.invalid/?token=secret'
    if unsafe=='control':values['llm_failover']['api']='https://api.deepseek.com/\x00bad'
    path.write_text(json.dumps(values));path.chmod(0o644 if unsafe=='permissions'else 0o600)
    if unsafe=='symlink':
        target=tmp_path/'target.json';path.replace(target);path.symlink_to(target)
    p,events,_,_=fixture(config_path=path)
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^provider_unconfigured$'):await p.complete(BODY,'pet')
        finally:await p.aclose()
    asyncio.run(run());assert events==[]


def test_real_sdk_does_not_follow_redirects_with_a_dedicated_backup_key(monkeypatch):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import threading
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    paths=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            paths.append(self.path);self.rfile.read(int(self.headers['Content-Length']))
            if self.path=='/target':self.send_response(200)
            else:
                self.send_response(307);self.send_header('Location',f'http://127.0.0.1:{self.server.server_port}/target')
            self.send_header('Content-Length','0');self.end_headers()
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    values=settings('backup');values['llm_failover']['api']=f'http://127.0.0.1:{server.server_port}/v1'
    class Config:
        config=values
        def get(self,*keys):
            value=self.config
            for key in keys:value=value.get(key)
            return value
    async def run():
        p=RawProvider(Config())
        try:
            with pytest.raises(APIStatusError)as caught:await p.complete(BODY,'pet')
            assert caught.value.status_code==307
        finally:await p.aclose()
    try:asyncio.run(run())
    finally:server.shutdown();server.server_close();thread.join(timeout=2)
    assert paths==['/v1/chat/completions']


def test_real_sdk_failed_primary_switches_to_independent_pooled_backup(monkeypatch):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import threading
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    received=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*_):pass
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append((self.path,self.headers['Authorization'],data,self.client_address))
            failed=self.path.startswith('/primary/')
            response=({'error':{'code':'temporary'}} if failed else
                {'id':'local','object':'chat.completion','created':1,'model':'backup-model','usage':{'prompt_tokens':5,'completion_tokens':2,'total_tokens':7},
                 'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'本地备用已接住'}}]})
            payload=json.dumps(response).encode()
            self.send_response(503 if failed else 200);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    values=settings();base=f'http://127.0.0.1:{server.server_port}'
    values['openai']['api']=base+'/primary';values['llm_failover'].update(api=base+'/backup',model='backup-model')
    class Config:
        config=values
        def get(self,*keys):
            value=self.config
            for key in keys:value=value.get(key)
            return value
    async def run():
        p=RawProvider(Config())
        try:
            first=await p.complete(BODY,'main');second=await p.complete(BODY,'pet')
            assert first['choices'][0]['message']['content']=='本地备用已接住'
            assert second['usage']['total_tokens']==7
        finally:await p.aclose()
    try:asyncio.run(run())
    finally:server.shutdown();server.server_close();thread.join(timeout=2)
    assert [path for path,_,_,_ in received]==['/primary/chat/completions','/backup/chat/completions','/backup/chat/completions']
    assert [auth for _,auth,_,_ in received]==['Bearer PRIMARY_SYNTHETIC','Bearer BACKUP_SYNTHETIC','Bearer BACKUP_SYNTHETIC']
    assert [body['model'] for _,_,body,_ in received]==['primary-model','backup-model','backup-model']
    assert all(body['messages']==BODY['messages'] for _,_,body,_ in received)
    assert received[1][3]==received[2][3]


@pytest.mark.parametrize('owner_cancel',[False,True])
def test_real_sdk_gift_deadline_or_owner_cancellation_releases_stalled_http(monkeypatch,owner_cancel):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import threading
    import capabilities.provider as module
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    monkeypatch.setattr(module,'GIFT_DEADLINE_SECONDS',.25)
    paths=[];entered=threading.Event();release=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']));paths.append(self.path);entered.set()
            release.wait(2)
            try:self.send_response(503);self.send_header('Content-Length','0');self.end_headers()
            except (BrokenPipeError,ConnectionResetError):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    values=settings();base=f'http://127.0.0.1:{server.server_port}'
    values['openai']['api']=base+'/primary';values['llm_failover']['api']=base+'/backup'
    class Config:
        config=values
        def get(self,*keys):
            value=self.config
            for key in keys:value=value.get(key)
            return value
    async def run():
        p=RawProvider(Config());started=time.monotonic()
        try:
            task=asyncio.create_task(p.complete(BODY,'pet',request_class='gift'))
            if owner_cancel:
                while not entered.is_set():
                    assert time.monotonic()-started<.2
                    await asyncio.sleep(.002)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):await task
            else:
                with pytest.raises(CapabilityRejected,match='^provider_unavailable$'):await task
            assert time.monotonic()-started<.8
        finally:await p.aclose()
    try:asyncio.run(run())
    finally:release.set();server.shutdown();server.server_close();thread.join(timeout=2)
    assert paths==['/primary/chat/completions'] if owner_cancel else paths==['/primary/chat/completions','/backup/chat/completions']
