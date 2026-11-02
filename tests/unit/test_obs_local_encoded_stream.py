"""Fixed loopback encoded-output contract; fake authenticated OBS only."""
import asyncio
import copy
import json

import pytest

from tools import obs_local


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.incoming.put_nowait({'op': 0, 'd': {}})
        self.sent = []
        self.active = False
        self.profile = '伴侣本地采集'
        self.service = {'streamServiceType': 'rtmp_custom', 'streamServiceSettings': {
            'server': 'srt://127.0.0.1:17533?mode=caller&transtype=live&latency=120000&pkt_size=1316&connect_timeout=3000',
            'key': '', 'use_auth': False, 'username': '', 'password': ''}}
        self.reconnecting = False
        self.recording = False
        self.emit = True
        self.readback = None
        self.on_command = None
        self.on_service_read = None
        self.service_reads = 0

    async def recv(self):
        value = await self.incoming.get()
        if isinstance(value, Exception):
            raise value
        return json.dumps(value)

    async def send(self, raw):
        packet = json.loads(raw)
        self.sent.append(packet)
        if packet['op'] == 1:
            await self.incoming.put({'op': 2, 'd': {}})
            return
        request = packet['d']['requestType']
        if request == 'GetProfileList':
            data = {'currentProfileName': self.profile}
        elif request == 'GetStreamServiceSettings':
            self.service_reads += 1
            if self.on_service_read:
                self.on_service_read(self)
            data = copy.deepcopy(self.service)
        elif request == 'GetStreamStatus':
            data = {'outputActive': self.active, 'outputReconnecting': self.reconnecting}
        elif request == 'GetRecordStatus':
            data = {'outputActive': self.recording}
        elif request in ('StartStream', 'StopStream'):
            self.active = request == 'StartStream'
            if self.on_command:
                self.on_command(self)
            if self.emit:
                await self.event('OBS_WEBSOCKET_OUTPUT_STARTED' if self.active else 'OBS_WEBSOCKET_OUTPUT_STOPPED')
            if self.readback is not None:
                self.active = self.readback
            data = {}
        else:
            raise AssertionError(request)
        await self.incoming.put({'op': 7, 'd': {'requestId': packet['d']['requestId'],
            'requestStatus': {'result': True}, 'responseData': data}})

    async def event(self, state):
        await self.incoming.put({'op': 5, 'd': {'eventType': 'StreamStateChanged',
            'eventData': {'outputState': state, 'outputActive': state == 'OBS_WEBSOCKET_OUTPUT_STARTED'}}})

    async def close(self):
        pass

    def commands(self):
        return [item['d']['requestType'] for item in self.sent if item['op'] == 6
                and item['d']['requestType'] in ('StartStream', 'StopStream')]


@pytest.fixture
def socket(monkeypatch, tmp_path):
    credentials = tmp_path / 'synthetic.json'
    credentials.write_text('{"password":"fake-only"}')
    monkeypatch.setattr(obs_local, 'CREDENTIALS', credentials)
    monkeypatch.setattr(obs_local, 'audio_route_status', lambda: {'physical_outputs_muted': True})
    value = Socket()
    async def connect(*args, **kwargs):
        return value
    monkeypatch.setattr(obs_local.websockets, 'connect', connect)
    return value


async def consumed():
    for _ in range(5):
        await asyncio.sleep(0)


def test_fixed_local_start_stop_and_safe_receipt(socket):
    async def scenario():
        async with obs_local.OBS() as obs:
            for action, expected in [('start', True), ('stop', False)]:
                result = await obs.local_encoded_stream(action)
                assert result == {'local_encoded_output': expected, 'target_matches': True,
                    'public_stream_active': False, 'recording_active': False,
                    'physical_outputs_muted': True}
            assert socket.commands() == ['StartStream', 'StopStream']
            assert 'server' not in json.dumps(result)
    asyncio.run(scenario())


@pytest.mark.parametrize('field,value', [
    ('server', 'srt://example.invalid:17533?mode=caller&latency=20000'),
    ('server', 'srt://localhost:17533?mode=caller&latency=20000'),
    ('server', 'srt://127.0.0.1:17533?latency=20000&mode=caller'),
    ('key', 'synthetic-secret'), ('use_auth', True), ('use_auth', 0),
    ('username', 'synthetic-user'), ('password', 'synthetic-secret')])
def test_changed_target_or_credentials_never_write(socket, field, value):
    socket.service['streamServiceSettings'][field] = value
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError):
                await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == []


@pytest.mark.parametrize('field,value', [('profile', 'public'), ('recording', True),
    ('recording', 0), ('active', 0), ('reconnecting', True), ('reconnecting', 0)])
def test_wrong_profile_raw_recording_or_unknown_status_cannot_write(socket, field, value):
    setattr(socket, field, value)
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError):
                await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == []


def test_service_type_and_missing_required_auth_field_rejected(socket):
    async def scenario():
        async with obs_local.OBS() as obs:
            socket.service['streamServiceType'] = 'rtmp_common'
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
            socket.service['streamServiceType'] = 'rtmp_custom'
            del socket.service['streamServiceSettings']['use_auth']
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == []


def test_generic_stream_requests_remain_blocked_even_read_settings(socket):
    async def scenario():
        async with obs_local.OBS() as obs:
            for method in ['StartStream', 'StopStream', 'ToggleStream', 'GetStreamServiceSettings', 'SetStreamServiceSettings']:
                with pytest.raises(ValueError): await obs.call(method)
            assert not socket.commands()
    asyncio.run(scenario())


def test_target_change_immediately_before_command_is_rejected(socket):
    socket.on_service_read = lambda current: current.service.update(streamServiceType='rtmp_common') if current.service_reads == 2 else None
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == []


def test_target_change_after_command_does_not_report_safe_output(socket):
    socket.on_command = lambda current: current.service.update(streamServiceType='rtmp_common')
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == ['StartStream']  # No blind Stop against an unknown target.


def test_stale_terminal_event_or_stopping_cannot_complete_current_command(socket, monkeypatch):
    monkeypatch.setattr(obs_local, '_STREAM_STATE_TIMEOUT', .02, raising=False)
    socket.emit = False
    async def scenario():
        async with obs_local.OBS() as obs:
            await socket.event('OBS_WEBSOCKET_OUTPUT_STOPPED'); await consumed()
            with pytest.raises(asyncio.TimeoutError): await obs.local_encoded_stream('start')
            assert socket.commands() == ['StartStream']
    asyncio.run(scenario())


def test_exact_terminal_wait_rejects_stale_and_unknown_state(socket):
    async def scenario():
        async with obs_local.OBS() as obs:
            await socket.event('OBS_WEBSOCKET_OUTPUT_STOPPED'); await consumed()
            mark = obs.mark_stream_state()
            waiting = asyncio.create_task(obs.wait_stream_state('OBS_WEBSOCKET_OUTPUT_STOPPED', after=mark, timeout=.2))
            await socket.event('OBS_WEBSOCKET_OUTPUT_STOPPING'); await consumed()
            assert not waiting.done()
            await socket.event('OBS_WEBSOCKET_OUTPUT_STOPPED'); await waiting
            await socket.event('unknown'); await consumed()
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('stop')
    asyncio.run(scenario())


def test_disconnect_wakes_stream_wait_and_does_not_retry(socket):
    socket.emit = False
    async def scenario():
        async with obs_local.OBS() as obs:
            running = asyncio.create_task(obs.local_encoded_stream('start'))
            for _ in range(100):
                if socket.commands(): break
                await asyncio.sleep(.001)
            await socket.incoming.put(RuntimeError('synthetic disconnected'))
            with pytest.raises(RuntimeError): await asyncio.wait_for(running, .2)
            assert socket.commands() == ['StartStream']
    asyncio.run(scenario())


def test_mismatched_terminal_readback_is_not_success(socket):
    socket.readback = False
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == ['StartStream']


def test_idempotence_status_and_output_lock(socket, monkeypatch):
    async def scenario():
        async with obs_local.OBS() as obs:
            assert (await obs.local_encoded_stream('stop'))['local_encoded_output'] is False
            assert (await obs.local_encoded_stream('status'))['target_matches'] is True
            async with obs.output_control_lock:
                waiting = asyncio.create_task(obs.local_encoded_stream('start'))
                await consumed(); assert not waiting.done() and not socket.commands()
            await waiting
            await obs.local_encoded_stream('start')
            assert socket.commands() == ['StartStream']
            monkeypatch.setattr(obs_local, 'audio_route_status', lambda: {'physical_outputs_muted': False})
            assert (await obs.local_encoded_stream('stop'))['local_encoded_output'] is False
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())


@pytest.mark.parametrize('state', ['OBS_WEBSOCKET_OUTPUT_STARTING', 'OBS_WEBSOCKET_OUTPUT_STOPPING',
    'OBS_WEBSOCKET_OUTPUT_RECONNECTING', 'unknown'])
def test_existing_transition_or_unknown_state_does_not_write(socket, state):
    async def scenario():
        async with obs_local.OBS() as obs:
            await socket.event(state); await consumed()
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == []


def test_context_exit_wakes_stream_wait(socket):
    async def scenario():
        async with obs_local.OBS() as obs:
            pending = asyncio.create_task(obs.wait_stream_state('OBS_WEBSOCKET_OUTPUT_STOPPED',
                after=obs.mark_stream_state(), timeout=1))
            await consumed()
        with pytest.raises(RuntimeError): await asyncio.wait_for(pending, .2)
    asyncio.run(scenario())


def test_fixed_target_constant_matches_listener_contract():
    assert obs_local.LOCAL_ENCODED_URL == ('srt://127.0.0.1:17533?mode=caller&transtype=live&'
        'latency=120000&pkt_size=1316&connect_timeout=3000')


def test_errors_do_not_echo_service_secrets(socket):
    socket.service['streamServiceSettings']['password'] = 'synthetic-private-value'
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError) as result: await obs.local_encoded_stream('status')
            assert str(result.value) == 'OBS 本地编码输出未完成验证或切换。'
            assert result.value.__suppress_context__
    asyncio.run(scenario())


@pytest.mark.parametrize('field', ['username', 'password'])
def test_missing_explicit_empty_credential_field_is_rejected(socket, field):
    del socket.service['streamServiceSettings'][field]
    async def scenario():
        async with obs_local.OBS() as obs:
            with pytest.raises(RuntimeError): await obs.local_encoded_stream('start')
    asyncio.run(scenario())
    assert socket.commands() == []
