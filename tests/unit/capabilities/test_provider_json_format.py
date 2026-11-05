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
    with pytest.raises(TimeoutError):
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
    with caplog.at_level(logging.WARNING, logger='capabilities.provider'):
        with pytest.raises(type(error)) as caught:
            asyncio.run(complete_and_close(RawProvider(Config(), factory), data, actor))
    assert caught.value is error
    assert calls == [True] and closed == [True]
    assert options[0]['timeout'] == 60 and options[0]['max_retries'] == 0
    records = [r for r in caplog.records if r.name == 'capabilities.provider']
    assert len(records) == 1 and records[0].exc_info is None
    message = records[0].getMessage()
    assert message.startswith('PROVIDER_FAILURE ')
    diagnostic = json.loads(message.split(' ', 1)[1])
    assert set(diagnostic) == {'kind', 'http_status', 'elapsed_ms', 'actor'}
    assert diagnostic['kind'] == kind and diagnostic['http_status'] == status
    assert diagnostic['actor'] == (actor if actor in ('main', 'pet') else 'unknown')
    assert type(diagnostic['elapsed_ms']) is int and diagnostic['elapsed_ms'] >= 0
    assert 'PRIVATE_' not in caplog.text and 'provider.invalid' not in caplog.text
