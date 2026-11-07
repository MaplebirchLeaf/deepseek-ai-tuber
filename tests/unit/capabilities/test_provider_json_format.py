"""JSON-output request contract using a fake SDK; never calls a remote provider."""
import asyncio
import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from capabilities.provider import RawProvider


class Config:
    def get(self, section, key):
        return {'openai': {'api': 'https://provider.invalid/v1', 'api_key': 'SYNTHETIC_KEY'},
                'chatgpt': {'model': 'synthetic-deepseek'}}[section][key]


def body(response_format):
    return {'messages': [{'role': 'system', 'content': 'Return one JSON object: {"action":{"kind":"observe"}}'}],
            'max_tokens': 8192, 'stream': False, 'n': 1, 'response_format': response_format}


async def complete_and_close(provider, request, actor):
    try:
        return await provider.complete(request, actor)
    finally:
        await provider.aclose()


def test_provider_reuses_one_owned_client_without_retries_and_closes_it_once(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    calls, options, closed = [], [], []
    async def create(**request):
        calls.append(request)
        return SimpleNamespace(model_dump=lambda **_: {'choices': []})
    async def close(): closed.append(True)
    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    provider = RawProvider(Config(), factory)
    chat = body({'type': 'json_object'}); del chat['response_format']
    async def run():
        await provider.complete(chat, 'pet')
        await provider.complete(body({'type': 'json_object'}), 'main')
        assert closed == []
        assert len(options) == 1 and options[0]['max_retries'] == 0
        assert [request['timeout'] for request in calls] == [20, 60]
        await provider.aclose(); await provider.aclose()
        assert closed == [True]
        with pytest.raises(ValueError, match='^provider_closed$'):
            await provider.complete(chat, 'pet')
        assert len(calls) == 2
    asyncio.run(run())


def test_sdk_preparation_only_loads_modules_without_credentials_client_or_network():
    import os
    import subprocess
    import sys
    script = '''
import socket, sys
from capabilities.provider import RawProvider
assert 'openai' not in sys.modules and 'httpx2' not in sys.modules
def forbidden(*args, **kwargs): raise AssertionError('network must not start')
socket.socket.connect = forbidden
class Config:
    def get(self, *_): raise AssertionError('preparation cannot read credentials')
provider = RawProvider(Config())
provider.prepare_sdk()
assert 'openai' in sys.modules and 'httpx2' in sys.modules
assert provider._client is None and provider._client_fingerprint is None
print('prepared without client or network')
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                            timeout=10, env={**os.environ, 'LUNA_CAPABILITY_WORKER': '1'})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'prepared without client or network'


@pytest.mark.parametrize('mock,injected', [(False,False),(False,True),(True,False),(True,True)])
def test_only_owned_live_provider_prepares_sdk_before_worker_ready(monkeypatch, tmp_path, mock, injected):
    from capabilities.live import MediaPorts, MockAudio
    from capabilities.stdio import Worker
    from fakes import FakeConfig
    from utils import audio, probably_stolen_backend, song_requests
    events = []
    class Audio(MockAudio):
        def __init__(self, *_args, **_kwargs): super().__init__()
    monkeypatch.setattr(audio, 'Audio', Audio)
    monkeypatch.setattr(song_requests, 'SongRequests', lambda *_: SimpleNamespace(
        start=lambda: None, close=lambda: None, control=lambda _: None))
    monkeypatch.setattr(probably_stolen_backend, 'ProbablyStolenBackend', lambda: object())
    monkeypatch.setattr(RawProvider, 'prepare_sdk', lambda self: events.append('prepared'), raising=False)
    config = FakeConfig({}); config.config_path = tmp_path/'unused.json'
    supplied = object() if injected else None
    async def run():
        ports = MediaPorts(config, mock=mock, provider=supplied, root=tmp_path)
        replies = []
        worker = Worker(ports, replies.append)
        try:
            await worker.handle({'protocol':1, 'rpc_id':'r1', 'op':'hello'})
            assert json.loads(replies[0])['result']['ready'] is True
            events.append('ready')
            if injected: assert ports.provider is supplied
        finally: await worker.close()
    asyncio.run(run())
    assert events == (['prepared','ready'] if not mock and not injected else ['ready'])


def test_provider_rotates_credentials_without_retaining_them_in_pool_identity(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    values = {'openai': {'api': 'https://first.invalid/v1', 'api_key': 'SYNTHETIC_KEY'},
              'chatgpt': {'model': 'first-model'}}
    config = SimpleNamespace(get=lambda section,key: values[section][key])
    created, closed, calls = [], [], []
    def factory(**options):
        identity = len(created)
        created.append(options)
        async def create(**request):
            calls.append((identity, request['model']))
            return SimpleNamespace(model_dump=lambda **_: {'choices': []})
        async def close(): closed.append(identity)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    provider = RawProvider(config, factory)
    async def run():
        await provider.complete(body({'type': 'json_object'}), 'main')
        assert len(provider._client_fingerprint) == 64
        assert 'SYNTHETIC_KEY' not in provider._client_fingerprint
        values['chatgpt']['model'] = 'second-model'
        await provider.complete(body({'type': 'json_object'}), 'main')
        assert len(created) == 1
        values['openai']['api_key'] = 'SYNTHETIC_REPLACEMENT'
        await provider.complete(body({'type': 'json_object'}), 'pet')
        assert len(created) == 2 and closed == [0]
        values['openai']['api'] = 'https://second.invalid/v1'
        await provider.complete(body({'type': 'json_object'}), 'pet')
        assert len(created) == 3 and closed == [0,1]
        await provider.aclose()
    asyncio.run(run())
    assert closed == [0,1,2]
    assert calls == [(0,'first-model'),(0,'second-model'),(1,'second-model'),(2,'second-model')]


def test_cancelled_or_failed_request_does_not_destroy_the_owned_pool_or_replay(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    created, closed, calls = [], [], []
    entered = asyncio.Event()
    async def create(**request):
        calls.append(request)
        if len(calls) == 1:
            entered.set()
            await asyncio.Event().wait()
        if len(calls) == 2: raise RuntimeError('SYNTHETIC_FAILURE')
        return SimpleNamespace(model_dump=lambda **_: {'choices': []})
    async def close(): closed.append(True)
    def factory(**options):
        created.append(options)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    provider = RawProvider(Config(), factory)
    async def run():
        task = asyncio.create_task(provider.complete(body({'type':'json_object'}), 'main'))
        await entered.wait(); task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        with pytest.raises(RuntimeError, match='SYNTHETIC_FAILURE'):
            await provider.complete(body({'type':'json_object'}), 'pet')
        assert await provider.complete(body({'type':'json_object'}), 'pet') == {'choices': []}
        assert len(created) == 1 and len(calls) == 3 and closed == []
        await provider.aclose()
    asyncio.run(run())
    assert closed == [True]


def test_close_failure_is_fixed_code_and_does_not_allow_reuse(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    async def create(**_): return SimpleNamespace(model_dump=lambda **_: {'choices': []})
    async def close(): raise RuntimeError('PRIVATE_CLOSE_DETAILS')
    provider=RawProvider(Config(),lambda **_:SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),close=close))
    async def run():
        await provider.complete(body({'type':'json_object'}), 'pet')
        with pytest.raises(ValueError, match='^provider_close_failed$'):
            await provider.aclose()
        with pytest.raises(ValueError, match='^provider_closed$'):
            await provider.complete(body({'type':'json_object'}), 'pet')
        await provider.aclose()
    asyncio.run(run())


def test_real_sdk_reuses_a_loopback_http_connection_and_closes_it(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import socket
    import threading
    import openai
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    transports=[]
    original_transport=openai.DefaultAsyncHttpxClient
    def transport(**options):
        transports.append(options)
        return original_transport(**options)
    monkeypatch.setattr(openai,'DefaultAsyncHttpxClient',transport)
    received=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def setup(self):
            super().setup()
            self.connection.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        def log_message(self,*_): pass
        def do_POST(self):
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append((self.client_address,payload))
            data=json.dumps({'id':'synthetic','object':'chat.completion','created':1,'model':'synthetic-deepseek',
                'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'本地连接池验证'}}]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    values={'openai':{'api':f'http://127.0.0.1:{server.server_port}/v1','api_key':'SYNTHETIC_LOCAL_ONLY'},
            'chatgpt':{'model':'synthetic-deepseek'}}
    config=SimpleNamespace(get=lambda section,key:values[section][key])
    async def run():
        provider=RawProvider(config)
        try:
            await provider.complete(body({'type':'json_object'}), 'pet')
            # A spoken reply often outlasts the SDK's default 5s idle window.
            await asyncio.sleep(5.1)
            for _ in range(2): await provider.complete(body({'type':'json_object'}), 'pet')
        finally: await provider.aclose()
    try: asyncio.run(run())
    finally: server.shutdown();server.server_close();thread.join(timeout=2)
    assert len(received)==3 and len({peer for peer,_ in received})==1
    assert all(payload['model']=='synthetic-deepseek' for _,payload in received)
    assert len(transports)==1
    limits=transports[0]['limits']
    assert (limits.max_connections,limits.max_keepalive_connections,limits.keepalive_expiry)==(2,1,60)


def test_json_object_reaches_sdk_once_without_retry_or_request_mutation(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    calls, options, closed = [], [], []

    async def create(**request):
        calls.append(request)
        return SimpleNamespace(model_dump=lambda **_: {'choices': [{'finish_reason': 'stop',
            'message': {'role': 'assistant', 'content': '{"commentary":"先观察一下。","action":{"kind":"observe"}}'}}]})

    async def close():
        closed.append(True)

    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)

    request = body({'type': 'json_object'})
    request['thinking'] = {'type': 'enabled'}
    original = deepcopy(request)
    result = asyncio.run(complete_and_close(RawProvider(Config(), factory), request, 'main'))
    assert len(calls) == 1 and calls[0]['response_format'] == {'type': 'json_object'}
    assert calls[0]['extra_body'] == {'thinking': {'type': 'enabled'}}
    assert options[0]['max_retries'] == 0 and closed == [True]
    assert result['choices'][0]['message']['content'].startswith('{')
    assert request == original


def test_chat_has_a_total_deadline_and_releases_a_stalled_provider_without_retry(monkeypatch):
    import capabilities.provider as provider
    calls, options, closed = [], [], []
    monkeypatch.setattr(provider, 'CHAT_DEADLINE_SECONDS', .02)
    async def create(**request):
        calls.append(request)
        await asyncio.sleep(5)
        pytest.fail('the total deadline must cancel the original I/O')
    async def close(): closed.append(True)
    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    request = body({'type': 'json_object'})
    del request['response_format']
    from capabilities.executor import CapabilityRejected
    with pytest.raises(CapabilityRejected, match='^provider_unavailable$'):
        asyncio.run(complete_and_close(RawProvider(Config(), factory), request, 'pet'))
    assert len(calls) == 1 and closed == [True]
    assert options[0]['timeout'] == .02 and options[0]['max_retries'] == 0


@pytest.mark.parametrize('response_format', [None, 'json_object', [], {}, {'type': 'text'},
    {'type': 'json_schema', 'json_schema': {}}, {'type': 'json_object', 'schema': {}},
    {'type': True}, {'type': ['json_object']}, {'type': 'JSON_OBJECT'},
    {'type': 'json_object', 'model': 'override'}, {'type': 'json_object', 'strict': True}])
def test_other_formats_fail_before_reading_private_config_or_creating_client(response_format):
    class NoRead:
        def get(self, *_):
            pytest.fail('invalid output format must be rejected before private configuration is read')

    def no_client(**_):
        pytest.fail('invalid output format must not create an SDK client')

    with pytest.raises(ValueError, match='^invalid_provider_request$'):
        asyncio.run(RawProvider(NoRead(), no_client).complete(body(response_format), 'main'))


@pytest.mark.parametrize('failure,actor,kind,status', [
    ('timeout', 'main', 'timeout', None), ('connection', 'pet', 'connection', None),
    (400, 'main', 'http', 400), (429, 'pet', 'http', 429),
    (503, 'main', 'http', 503), ('unknown', 'PRIVATE_ACTOR', 'unknown', None),
])
def test_provider_failure_logs_only_fixed_shape_and_preserves_error_without_retry(
        monkeypatch, caplog, failure, actor, kind, status):
    import httpx
    from openai import APIConnectionError, APIStatusError, APITimeoutError
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    request = httpx.Request('POST', 'https://provider.invalid/?signature=PRIVATE_URL',
                            headers={'Authorization': 'Bearer PRIVATE_KEY'})
    error = (APITimeoutError(request=request) if failure == 'timeout' else
             APIConnectionError(message='PRIVATE_EXCEPTION', request=request) if failure == 'connection' else
             APIStatusError('PRIVATE_EXCEPTION', response=httpx.Response(failure, request=request,
                 headers={'x-request-id': 'PRIVATE_REQUEST'}), body={'detail': 'PRIVATE_RESPONSE'})
             if isinstance(failure, int) else RuntimeError('PRIVATE_EXCEPTION'))
    calls, closed, options = [], [], []

    async def create(**_):
        calls.append(True)
        for transport in ('httpx', 'httpcore', 'httpx2', 'httpcore2'):
            logging.getLogger(transport).warning('PRIVATE_TRANSPORT_URL')
        raise error

    async def close():
        closed.append(True)

    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)

    data = body({'type': 'json_object'})
    data['messages'][0]['content'] = 'PRIVATE_PROMPT PRIVATE_REASONING'
    from capabilities.provider import ProviderRateLimited
    from capabilities.executor import CapabilityRejected
    transient = failure in ('timeout', 'connection', 503)
    with caplog.at_level(logging.WARNING, logger='capabilities.provider'):
        with pytest.raises(ProviderRateLimited if failure == 429 else CapabilityRejected if transient else type(error)) as caught:
            asyncio.run(complete_and_close(RawProvider(Config(), factory), data, actor))
    if failure == 429:
        assert caught.value.code == 'provider_rate_limited' and caught.value.retry_after_seconds == 30
    elif transient:
        assert caught.value.code == 'provider_unavailable' and str(caught.value) == 'provider_unavailable'
    else:
        assert caught.value is error
    assert calls == [True] and closed == [True]
    assert options[0]['timeout'] == 60 and options[0]['max_retries'] == 0
    records = [r for r in caplog.records if r.name == 'capabilities.provider' and r.getMessage().startswith('PROVIDER_FAILURE ')]
    routes = [r for r in caplog.records if r.name == 'capabilities.provider' and r.getMessage().startswith('PROVIDER_ROUTE ')]
    assert len(routes) == 1 and json.loads(routes[0].getMessage().split(' ', 1)[1]) == {
        'route':'primary','reason':'configured_primary'}
    assert len(records) == 1 and records[0].exc_info is None
    message = records[0].getMessage()
    assert message.startswith('PROVIDER_FAILURE ')
    diagnostic = json.loads(message.split(' ', 1)[1])
    assert set(diagnostic) == {'kind', 'http_status', 'elapsed_ms', 'actor'}
    assert diagnostic['kind'] == kind and diagnostic['http_status'] == status
    assert diagnostic['actor'] == (actor if actor in ('main', 'pet') else 'unknown')
    assert type(diagnostic['elapsed_ms']) is int and diagnostic['elapsed_ms'] >= 0
    assert 'PRIVATE_' not in caplog.text and 'provider.invalid' not in caplog.text


@pytest.mark.parametrize('header,expected', [('1', 1), ('29', 29), ('300', 300),
    (None, 30), ('0', 30), ('301', 30), ('-1', 30), ('1.5', 30), ('1e2', 30),
    ('+20', 30), (' 20 ', 30), ('Wed, 21 Oct 2030 07:28:00 GMT', 30), ('PRIVATE_HEADER', 30)])
def test_only_429_becomes_typed_bounded_retry_after_without_retry(monkeypatch, header, expected):
    import httpx
    from openai import APIStatusError
    from capabilities.executor import CapabilityRejected
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    request = httpx.Request('POST', 'https://provider.invalid/PRIVATE_URL')
    headers = {} if header is None else {'Retry-After': header}
    error = APIStatusError('PRIVATE_ERROR', response=httpx.Response(429, request=request,
        headers=headers), body={'error': 'PRIVATE_BODY'})
    calls = []
    async def create(**_):
        calls.append(True)
        raise error
    async def close(): pass
    def factory(**_):
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    with pytest.raises(CapabilityRejected, match='^provider_rate_limited$') as caught:
        asyncio.run(complete_and_close(RawProvider(Config(), factory), body({'type':'json_object'}), 'main'))
    assert caught.value.retry_after_seconds == expected
    assert calls == [True] and 'PRIVATE' not in str(caught.value)


def test_social_deadlines_are_internal_and_keep_normal_and_game_budgets(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    calls, options = [], []
    async def create(**request):
        calls.append(request)
        return SimpleNamespace(model_dump=lambda **_: {'choices': []})
    async def close(): pass
    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    provider=RawProvider(Config(),factory)
    request=body({'type':'json_object'}); del request['response_format']
    original=deepcopy(request)
    async def run():
        try:
            await provider.complete(request,'pet',request_class='welcome')
            await provider.complete(request,'pet',request_class='gift')
            await provider.complete(request,'pet')
            await provider.complete(body({'type':'json_object'}),'main')
        finally: await provider.aclose()
    asyncio.run(run())
    assert [call['timeout'] for call in calls] == [3,3,20,60]
    assert len(options)==1 and options[0]['max_retries']==0
    assert all('request_class' not in call for call in calls)
    assert request==original


@pytest.mark.parametrize('timeout_kind',['total','sdk'])
def test_welcome_timeout_is_soft_fixed_code_cancels_once_without_failure_log(monkeypatch,caplog,timeout_kind):
    import capabilities.provider as provider
    import httpx
    from openai import APITimeoutError
    from capabilities.executor import CapabilityRejected
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr(provider,'WELCOME_DEADLINE_SECONDS',.01,raising=False)
    calls, options, cancelled = [], [], []
    async def create(**request):
        calls.append(request)
        if timeout_kind=='sdk':
            raise APITimeoutError(request=httpx.Request('POST','https://private.invalid/PRIVATE_URL'))
        try: await asyncio.Event().wait()
        finally: cancelled.append(True)
    async def close(): pass
    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),close=close)
    p=RawProvider(Config(),factory)
    request=body({'type':'json_object'});del request['response_format']
    request['messages'][0]['content']='PRIVATE_BODY PRIVATE_REASONING'
    async def run():
        try:
            with pytest.raises(CapabilityRejected,match='^welcome_timeout$'):
                await p.complete(request,'pet',request_class='welcome')
        finally: await p.aclose()
    with caplog.at_level(logging.WARNING,logger='capabilities.provider'):
        asyncio.run(run())
    assert len(calls)==1 and options[0]['timeout']==.01 and options[0]['max_retries']==0
    assert cancelled==([True] if timeout_kind=='total' else [])
    records=[r.getMessage() for r in caplog.records if r.name=='capabilities.provider']
    assert len(records)==1 and records[0].startswith('PROVIDER_ROUTE ')
    assert json.loads(records[0].split(' ',1)[1])=={'route':'primary','reason':'configured_primary'}
    assert 'PRIVATE' not in caplog.text


@pytest.mark.parametrize('request_class',['normal','WELCOME','',True,{}])
def test_invalid_internal_request_class_fails_before_private_config(request_class):
    class NoRead:
        def get(self,*_):pytest.fail('classification cannot read private config')
    with pytest.raises(ValueError,match='^invalid_provider_request$'):
        asyncio.run(RawProvider(NoRead()).complete(body({'type':'json_object'}),'pet',request_class=request_class))


def test_welcome_429_still_has_typed_retry_after_and_no_automatic_retry(monkeypatch):
    import httpx
    from openai import APIStatusError
    from capabilities.provider import ProviderRateLimited
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    calls=[]
    async def create(**request):
        calls.append(request)
        raise APIStatusError('PRIVATE_ERROR',response=httpx.Response(429,
            request=httpx.Request('POST','https://private.invalid'),headers={'Retry-After':'17'}),body={'private':'PRIVATE_BODY'})
    async def close():pass
    p=RawProvider(Config(),lambda **_:SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),close=close))
    async def run():
        try:
            with pytest.raises(ProviderRateLimited) as error:
                await p.complete(body({'type':'json_object'}),'pet',request_class='welcome')
            assert error.value.retry_after_seconds==17
        finally:await p.aclose()
    asyncio.run(run());assert len(calls)==1
