"""Owned provider presentation only; no API, audio or live stage access."""
import asyncio
import json

import pytest

from capabilities.live import MediaPorts
from capabilities.stdio import Worker


async def boot(provider):
    events = []
    ports = MediaPorts(mock=True, provider=provider)
    ports.notify_thinking = lambda on, actor: events.append(('thinking', on, actor))
    worker = Worker(ports, lambda line: events.append(('reply', json.loads(line))))
    for rpc, op, fields in [
        ('r1', 'owner.register', {'boot_id': 'owner', 'epoch': 0}),
        ('r2', 'control', {'boot_id': 'owner', 'epoch': 1, 'action': 'resume'}),
    ]:
        await worker.handle(dict(protocol=1, rpc_id=rpc, op=op, **fields))
    events.clear()
    return worker, events


async def request(worker, actor='main'):
    await worker.handle(dict(protocol=1, rpc_id='r3', op='provider.complete',
        boot_id='owner', epoch=1, command_id='cmd-1', actor=actor, body={}))
    await asyncio.sleep(0)


@pytest.mark.parametrize('actor,fail', [('main', False), ('pet', False), ('main', True)])
def test_provider_thinking_wraps_actual_call_and_clears_before_reply(actor, fail):
    async def run():
        class Provider:
            async def complete(self, body, actual_actor):
                assert actual_actor == actor
                assert events == [('thinking', True, actor)]
                if fail: raise ValueError('PRIVATE-PROVIDER-ERROR')
                return {'choices': []}
        worker, events = await boot(Provider())
        await request(worker, actor)
        await worker.provider_task
        assert events[:2] == [('thinking', True, actor), ('thinking', False, actor)]
        reply = events[2][1]
        assert reply['ok'] is not fail
        assert 'PRIVATE' not in json.dumps(events)
        await worker.close()
        assert len(events) == 3
    asyncio.run(run())


@pytest.mark.parametrize('change', ['pause', 'estop', 'resume', 'owner', 'cancel', 'close'])
def test_revocation_clears_immediately_and_late_completion_cannot_clear_again(change):
    async def run():
        release = asyncio.Event()
        class Provider:
            async def complete(self, *_):
                try: await asyncio.wait_for(release.wait(), 2)
                except asyncio.CancelledError: await asyncio.wait_for(release.wait(), 2)
                return {'choices': []}
        worker, events = await boot(Provider())
        await request(worker, 'pet')
        assert events == [('thinking', True, 'pet')]
        closing = None
        if change == 'owner':
            data = dict(op='owner.register', boot_id='new-owner', epoch=0)
        elif change == 'cancel':
            data = dict(op='speech.cancel', boot_id='owner', epoch=1, command_id='cmd-2', actor='main')
        elif change == 'close':
            closing = asyncio.create_task(worker.close())
            await asyncio.sleep(0)
            data = None
        else:
            data = dict(op='control', boot_id='owner', epoch=2, action=change)
        if data: await worker.handle(dict(protocol=1, rpc_id='r4', **data))
        assert [event for event in events if event[0] == 'thinking'] == [
            ('thinking', True, 'pet'), ('thinking', False, 'pet')]
        release.set()
        await worker.provider_task
        if closing: await closing
        else: await worker.close()
        assert len([event for event in events if event[0] == 'thinking']) == 2
        assert not any(event[0] == 'reply' and event[1]['rpc_id'] == 'r3' and event[1]['ok']
                       for event in events)
    asyncio.run(run())


def test_idempotent_owner_control_does_not_end_current_thinking():
    async def run():
        release = asyncio.Event()
        class Provider:
            async def complete(self, *_): await asyncio.wait_for(release.wait(), 2); return {'choices': []}
        worker, events = await boot(Provider())
        await request(worker)
        await worker.handle(dict(protocol=1, rpc_id='r4', op='owner.register', boot_id='owner', epoch=0))
        await worker.handle(dict(protocol=1, rpc_id='r5', op='control', boot_id='owner', epoch=1, action='resume'))
        assert [event for event in events if event[0] == 'thinking'] == [('thinking', True, 'main')]
        release.set(); await worker.provider_task
        assert events[-2] == ('thinking', False, 'main')
        assert events[-1][1]['ok']
        await worker.close()
    asyncio.run(run())


def test_presentation_failure_never_fails_provider_or_exposes_its_error():
    async def run():
        class Provider:
            async def complete(self, *_): return {'choices': []}
        worker, events = await boot(Provider())
        def fail(*_): raise OSError('PRIVATE-PRESENTATION-ERROR')
        worker.ports.notify_thinking = fail
        await request(worker); await worker.provider_task
        assert events == [('reply', {'protocol': 1, 'rpc_id': 'r3', 'ok': True,
                                    'result': {'completion': {'choices': []}}})]
        await worker.close()
    asyncio.run(run())


def test_stale_finally_cannot_clear_a_newer_thinking_owner():
    async def run():
        worker, events = await boot(None)
        lease = worker.ports.executor.claim(worker.envelope(dict(
            boot_id='owner', epoch=1, command_id='cmd-1', actor='main')))
        old = worker.begin_thinking(lease, 'main')
        worker.end_thinking()
        newer = worker.begin_thinking(lease, 'pet')
        worker.end_thinking(old)
        assert events[-1] == ('thinking', True, 'pet')
        worker.end_thinking(newer)
        assert events[-1] == ('thinking', False, 'pet')
        await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('status,error', [(200, None), (503, None), (None, TimeoutError)])
def test_thinking_http_is_fixed_bounded_ordered_and_failure_is_optional(monkeypatch, status, error):
    import capabilities.live as module
    calls = []
    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ('127.0.0.1', 5500)
            assert 0 < timeout <= .25
        def request(self, method, path): calls.append((method, path))
        def getresponse(self):
            if error: raise error('PRIVATE-HTTP-ERROR')
            return type('Response', (), {'status': status})()
        def close(self): calls.append('closed')
    monkeypatch.setattr(module, 'HTTPConnection', Connection)
    monkeypatch.setattr(module, 'monotonic_ns', lambda: 123)
    ports = MediaPorts(mock=True)
    assert ports.notify_thinking(True, 'main') is False
    assert not calls
    ports.mock = False
    for on, actor in [('1', 'main'), (True, 'both'), (True, 'PRIVATE-KEY')]:
        assert ports.notify_thinking(on, actor) is False
    assert not calls
    assert ports.notify_thinking(True, 'pet') is (status == 200)
    assert ports.notify_thinking(False, 'pet') is (status == 200)
    assert calls == [('GET', '/thinking?on=1&actor=pet&order=123'), 'closed',
                     ('GET', '/thinking?on=0&actor=pet&order=124'), 'closed']
    ports.close()
