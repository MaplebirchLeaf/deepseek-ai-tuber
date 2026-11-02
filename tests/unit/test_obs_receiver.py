"""OBS transport regression tests; no socket or local OBS is opened."""
import asyncio
import json

import pytest

from tools import obs_local


class FakeSocket:
    def __init__(self, accepted=True):
        self.incoming = asyncio.Queue(maxsize=16)
        self.incoming.put_nowait(json.dumps({'op': 0, 'd': {}}))
        self.sent, self.accepted, self.closed = [], accepted, False
        self.readers = self.max_readers = 0

    async def recv(self):
        self.readers += 1
        self.max_readers = max(self.max_readers, self.readers)
        try:
            value = await self.incoming.get()
            if isinstance(value, Exception):
                raise value
            return json.dumps(value) if isinstance(value, dict) else value
        finally:
            self.readers -= 1

    async def send(self, raw):
        value = json.loads(raw)
        self.sent.append(value)
        if value['op'] == 1:
            await self.incoming.put({'op': 2 if self.accepted else 9, 'd': {}})

    async def close(self):
        self.closed = True

    async def response(self, sent, result=True):
        await self.incoming.put({'op': 7, 'd': {
            'requestId': sent['d']['requestId'],
            'requestStatus': {'result': result, 'comment': 'rejected'},
            'responseData': {'request': sent['d']['requestType']}}})


@pytest.fixture
def connect(monkeypatch, tmp_path):
    path = tmp_path / 'fake-obs.json'
    path.write_text('{"password":"test-only"}')
    monkeypatch.setattr(obs_local, 'CREDENTIALS', path)

    def install(socket):
        async def open_socket(url, **options):
            assert url == 'ws://127.0.0.1:4455'
            assert options == {'open_timeout': 5, 'max_size': 16 * 1024 * 1024}
            return socket
        monkeypatch.setattr(obs_local.websockets, 'connect', open_socket)
    return install


async def sent_count(socket, count):
    for _ in range(100):
        if len(socket.sent) >= count:
            return
        await asyncio.sleep(.001)
    raise AssertionError('request was not sent')


def test_volume_events_are_drained_between_calls_with_bounded_history(connect):
    async def scenario():
        socket = FakeSocket()
        connect(socket)
        async with obs_local.OBS() as obs:
            async def publish():
                for n in range(600):
                    await socket.incoming.put({'op': 5, 'd': {'eventType': 'InputVolumeMeters',
                        'eventData': {'inputs': [{'inputName': '主播声音',
                            'inputLevelsMul': [[0, n / 1000, 0]]}]}}})
            await asyncio.wait_for(publish(), .5)
            await asyncio.sleep(.01)
            assert obs.audio_peaks['主播声音'] == .599
            assert len(obs.events) == obs.events.maxlen == 256
            assert len(socket.sent) == 1  # No request is needed to consume events.
        assert socket.closed and socket.readers == 0
    asyncio.run(scenario())


def test_one_receiver_routes_concurrent_responses_and_request_errors(connect):
    async def scenario():
        socket = FakeSocket()
        connect(socket)
        async with obs_local.OBS() as obs:
            first = asyncio.create_task(obs.call('GetVersion'))
            second = asyncio.create_task(obs.call('GetStats'))
            await sent_count(socket, 3)
            await socket.response(socket.sent[2])
            await socket.response(socket.sent[1], result=False)
            assert await second == {'request': 'GetStats'}
            with pytest.raises(RuntimeError, match='GetVersion: rejected'):
                await first
            assert socket.max_readers == 1
            for request in ('StartStream', 'StopStream', 'StartVirtualCam'):
                with pytest.raises(ValueError):
                    await obs.call(request)
            assert len(socket.sent) == 3
    asyncio.run(scenario())


def test_connection_failure_releases_pending_calls_and_rejects_later_calls(connect):
    async def scenario():
        socket = FakeSocket()
        connect(socket)
        async with obs_local.OBS() as obs:
            call = asyncio.create_task(obs.call('GetStats'))
            await sent_count(socket, 2)
            await socket.incoming.put(RuntimeError('socket gone'))
            with pytest.raises(RuntimeError, match='socket gone'):
                await asyncio.wait_for(call, .5)
            with pytest.raises(RuntimeError):
                await asyncio.wait_for(obs.call('GetVersion'), .5)
            assert len(socket.sent) == 2 and not obs._pending
    asyncio.run(scenario())


def test_timeout_and_cancellation_remove_pending_calls_without_stopping_reader(connect, monkeypatch):
    monkeypatch.setattr(obs_local, '_REQUEST_TIMEOUT', .02, raising=False)

    async def scenario():
        socket = FakeSocket()
        connect(socket)
        async with obs_local.OBS() as obs:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(obs.call('GetStats'), .5)
            assert not obs._pending
            call = asyncio.create_task(obs.call('GetVersion'))
            await sent_count(socket, 3)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            assert not obs._pending
            await socket.response(socket.sent[1])  # Late responses are harmless.
            await socket.response(socket.sent[2])
            healthy = asyncio.create_task(obs.call('GetStreamStatus'))
            await sent_count(socket, 4)
            await socket.response(socket.sent[3])
            assert await healthy == {'request': 'GetStreamStatus'}
    asyncio.run(scenario())


def test_context_exit_closes_socket_and_releases_waiting_calls(connect):
    async def scenario():
        socket = FakeSocket()
        connect(socket)
        async with obs_local.OBS() as obs:
            call = asyncio.create_task(obs.call('GetStats'))
            await sent_count(socket, 2)
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(call, .5)
        assert socket.closed and socket.readers == 0 and not obs._pending
        assert obs._receiver.done()
    asyncio.run(scenario())


def test_failed_authentication_closes_socket(connect):
    async def scenario():
        socket = FakeSocket(accepted=False)
        connect(socket)
        with pytest.raises(RuntimeError, match='authentication failed'):
            async with obs_local.OBS():
                pytest.fail('authentication must fail')
        assert socket.closed and socket.readers == 0
    asyncio.run(scenario())
