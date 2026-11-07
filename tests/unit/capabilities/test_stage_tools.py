"""Bounded stage commands use the same owned lease, never real services or models."""
import asyncio
import json
import threading
import time

import pytest

from capabilities import CommandEnvelope
from capabilities.live import MediaPorts
from capabilities.stdio import Worker


def running():
    ports = MediaPorts(mock=True)
    ports.executor.register_boot('stage-test')
    ports.executor.control('stage-test', 1, 'resume')
    return ports


def lease(ports, sequence=1, actor='pet'):
    return ports.executor.claim(CommandEnvelope('stage-test', 1, f'cmd-{sequence}', actor))


def test_stage_whitelist_role_cooldown_and_pause_revocation(monkeypatch):
    ports = running()
    clock = [100.]
    monkeypatch.setattr('capabilities.live.monotonic', lambda: clock[0])
    try:
        assert ports.stage('perform', {'name': 'selfie'}, 'pet', lease(ports)) == {
            'status': 'sent', 'simulated': True}
        with pytest.raises(ValueError, match='stage_cooldown'):
            ports.stage('perform', {'name': 'spray'}, 'pet', lease(ports, 2))
        clock[0] += 8
        assert ports.stage('perform', {'name': 'bubble'}, 'pet', lease(ports, 3))['status'] == 'sent'
        with pytest.raises(ValueError, match='invalid_actor'):
            ports.stage('perform', {'name': 'spray'}, 'main', lease(ports, 4, 'main'))
        with pytest.raises(ValueError, match='invalid_stage_action'):
            ports.stage('perform', {'name': 'shell'}, 'pet', lease(ports, 5))
        stale = lease(ports, 6)
        ports.executor.control('stage-test', 2, 'pause')
        with pytest.raises(ValueError, match='cancelled'):
            ports.stage('react', {'gesture': 'nod'}, 'pet', stale)
    finally:
        ports.close()


def test_stage_http_is_fixed_loopback_ordered_and_reports_only_dispatch(monkeypatch):
    ports = running()
    requests = []
    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ('127.0.0.1', 5500)
            assert timeout <= .2
        def request(self, method, path): requests.append((method, path))
        def getresponse(self):
            from urllib.parse import parse_qs, urlsplit
            fields = parse_qs(urlsplit(requests[-1][1]).query)
            body = json.dumps({'code':200,'name':fields['name'][0],'actor':fields['actor'][0],
                               'seq':len(requests),'at':time.time()}).encode()
            return type('Reply', (), {'status':200,'read':lambda _self, maximum:body[:maximum]})()
        def close(self): pass
    monkeypatch.setattr('capabilities.live.HTTPConnection', Connection)
    ports.mock = False
    try:
        assert ports.stage('react', {'gesture': 'bounce'}, 'main', lease(ports, actor='main')) == {'status': 'sent'}
        ports.cancel_stage()
        assert 'name=gift%3Agesture%3Abounce' in requests[0][1]
        assert 'actor=main' in requests[0][1] and '&order=' in requests[0][1]
        from urllib.parse import parse_qs, urlsplit
        expires = int(parse_qs(urlsplit(requests[0][1]).query)['expires_at_ms'][0])
        assert 0 < expires-int(time.time()*1000) <= 1500
        assert 'name=talent%3Acancel' in requests[1][1] and 'actor=both' in requests[1][1]
        assert 'expires_at_ms' not in requests[1][1]
    finally:
        ports.mock = True
        ports.close()


def test_stdio_stage_tools_are_typed_non_replayed_and_estop_rejects():
    async def run():
        ports = running(); replies = []
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        def command(n, op='stage.perform', **extra):
            return dict(protocol=1, rpc_id=f'r{n}', op=op, boot_id='stage-test', epoch=1,
                        command_id=f'cmd-{n}', actor='pet', **extra)
        try:
            await worker.handle(command(1, name='spray'))
            await worker.stage_task
            assert replies[-1]['result'] == {'status': 'sent', 'simulated': True}
            await worker.handle(command(1, name='spray'))
            assert replies[-1]['error'] == 'duplicate_command'
            await worker.handle(command(2, name='bubble', script='PRIVATE'))
            assert replies[-1]['error'] == 'invalid_request'
            await worker.handle(dict(protocol=1,rpc_id='r3',op='control',
                                     boot_id='stage-test',epoch=2,action='estop'))
            stopped = command(4, 'stage.react', gesture='nod'); stopped['epoch'] = 2
            await worker.handle(stopped)
            assert replies[-1]['error'] == 'not_running'
            assert 'PRIVATE' not in json.dumps(replies)
        finally: await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('body', [
    b'{"code":200,"applied":false}', b'null', b'{invalid', b'x'*4097,
    b'{"code":200,"name":"talent:selfie","actor":"pet","seq":true,"at":100}',
    b'{"code":200,"name":"talent:selfie","actor":"pet","seq":1,"at":'+b'9'*1000+b'}',
])
def test_real_loopback_http_rejections_never_report_a_dispatched_stage_action(monkeypatch, body):
    from http.client import HTTPConnection as RealConnection
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class Handler(BaseHTTPRequestHandler):
        calls = 0
        def do_GET(self):
            Handler.calls += 1
            self.send_response(200)
            self.send_header('Content-Length',str(len(body)));self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_): pass
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread = threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def connection(host, port, timeout):
        assert (host, port) == ('127.0.0.1',5500)
        return RealConnection(host,server.server_port,timeout=timeout)
    monkeypatch.setattr('capabilities.live.HTTPConnection',connection)
    ports = running();ports.mock = False
    try:
        with pytest.raises(ValueError,match='^stage_unavailable$'):
            ports.stage('perform',{'name':'selfie'},'pet',lease(ports))
        assert Handler.calls == 1, 'unavailable responses are never retried'
        assert not ports._stage_cooldowns
        assert ports.runtime.status()['mode'] == 'running'
    finally:
        ports.mock = True;ports.close();server.shutdown();server.server_close();thread.join(1)


def test_busy_stage_does_not_block_pause_and_late_command_cannot_publish():
    async def run():
        ports = running(); replies = []; entered = threading.Event(); release = threading.Event(); finished = threading.Event()
        original = ports.stage
        def delayed(*args):
            entered.set(); release.wait(2)
            try: return original(*args)
            finally: finished.set()
        ports.stage = delayed
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        try:
            base = dict(protocol=1,boot_id='stage-test',epoch=1,actor='pet')
            await worker.handle(dict(base,rpc_id='r1',op='stage.perform',command_id='cmd-1',name='selfie'))
            assert await asyncio.to_thread(entered.wait, 1)
            await worker.handle(dict(base,rpc_id='r2',op='stage.perform',command_id='cmd-2',name='bubble'))
            assert replies[-1]['error'] == 'stage_busy'
            started = time.monotonic()
            await worker.handle(dict(protocol=1,rpc_id='r3',op='control',
                                     boot_id='stage-test',epoch=2,action='pause'))
            assert time.monotonic()-started < .5
            release.set()
            await worker.stage_task
            assert await asyncio.to_thread(finished.wait, 1)
            assert ports.runtime.status()['mode'] == 'paused'
            assert not ports._stage_cooldowns, 'revoked old lease must not dispatch or reserve a new talent'
        finally:
            release.set()
            await worker.close()
    asyncio.run(run())
