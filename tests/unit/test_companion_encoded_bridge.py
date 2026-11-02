"""Local transport coordination only; no OBS, FFmpeg or platform requests."""
import asyncio
from contextlib import nullcontext
import threading

import pytest

from tools.companion_local import bridge


@pytest.fixture
def setup(monkeypatch):
    events = []
    transport = {'running': False, 'ready': False}
    def relay(action):
        events.append('relay.' + action)
        created = not transport['running']
        if action in ('start', 'stop'):
            transport.update(running=action == 'start', ready=action == 'start')
        if action == 'start':
            return {**transport, 'pid': 12345, 'start_ticks': 7,
                    'created_here': created, 'local_only': True, 'transport': 'srt_to_udp'}
        return dict(transport)
    def stop_created(receipt):
        assert receipt['created_here'] is True
        events.append('relay.stop_created')
        transport.update(running=False, ready=False)
        return {'stopped': True}
    monkeypatch.setattr(bridge.relay, 'run', relay)
    monkeypatch.setattr(bridge.relay, 'stop_created', stop_created)
    monkeypatch.setattr(bridge.relay, 'bridge_lock', nullcontext)
    class OBS:
        active = False
        muted = True
        fail = None
        async def local_encoded_stream(self, action):
            events.append('obs.' + action)
            if self.fail == action:
                raise asyncio.TimeoutError('synthetic')
            if action in ('start', 'stop'):
                self.active = action == 'start'
            return {'local_encoded_output': self.active, 'target_matches': True,
                    'public_stream_active': False, 'recording_active': False,
                    'physical_outputs_muted': self.muted}
    return OBS(), transport, events


def test_listener_starts_before_obs_and_obs_stops_before_listener(setup):
    obs, transport, events = setup
    async def scenario():
        result = await bridge.run('start', obs=obs)
        assert result['local_picture_output'] and not result['public_stream_active']
        assert events.index('relay.start') < events.index('obs.start')
        events.clear()
        result = await bridge.run('stop', obs=obs)
        assert not result['local_picture_output'] and not result['relay_running']
        assert events.index('obs.stop') < events.index('relay.stop')
    asyncio.run(scenario())


def test_status_and_already_started_are_idempotent(setup):
    obs, transport, events = setup
    obs.active = True
    transport.update(running=True, ready=True)
    for action in ('status', 'start'):
        result = asyncio.run(bridge.run(action, obs=obs))
        assert result['local_picture_output']
    assert 'obs.start' not in events and 'relay.start' not in events


def test_rejected_obs_target_does_not_start_or_stop_relay(setup):
    obs, _, events = setup
    obs.fail = 'status'
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(bridge.run('start', obs=obs))
    assert events == ['obs.status']


def test_unmuted_physical_output_does_not_start_relay(setup):
    obs, _, events = setup
    obs.muted = False
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.run('start', obs=obs))
    assert 'relay.start' not in events and 'obs.start' not in events


def test_active_output_without_listener_is_never_reported_ready(setup):
    obs, _, events = setup
    obs.active = True
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.run('start', obs=obs))
    assert 'relay.start' not in events and 'obs.start' not in events


def test_listener_not_ready_never_starts_obs_and_reaps_new_listener(setup, monkeypatch):
    obs, transport, events = setup
    original = bridge.relay.run
    def incomplete(action):
        result = original(action)
        if action == 'start':
            result['ready'] = False
        return result
    monkeypatch.setattr(bridge.relay, 'run', incomplete)
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.run('start', obs=obs))
    assert 'obs.start' not in events and events[-1] == 'relay.stop_created'
    assert not transport['running']


def test_listener_start_failure_never_starts_obs(setup, monkeypatch):
    obs, _, events = setup
    original = bridge.relay.run
    def failed(action):
        if action == 'start':
            events.append('relay.start')
            raise RuntimeError('synthetic')
        return original(action)
    monkeypatch.setattr(bridge.relay, 'run', failed)
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.run('start', obs=obs))
    assert 'obs.start' not in events and 'relay.stop_created' not in events


@pytest.mark.parametrize('existing', [False, True])
def test_failed_obs_start_has_one_cleanup_without_retry(setup, existing):
    obs, transport, events = setup
    obs.fail = 'start'
    transport.update(running=existing, ready=existing)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(bridge.run('start', obs=obs))
    assert events.count('obs.start') == 1 and events.count('obs.stop') == 1
    assert events.count('relay.stop_created') == (0 if existing else 1)
    assert transport['running'] is existing


def test_listener_exit_during_obs_start_cannot_reuse_old_ready_snapshot(setup, monkeypatch):
    obs, _, events = setup
    original = bridge.relay.run
    def exited(action):
        result = original(action)
        if action == 'status' and 'obs.start' in events:
            result.update(running=False, ready=False)
        return result
    monkeypatch.setattr(bridge.relay, 'run', exited)
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.run('start', obs=obs))
    assert 'obs.stop' in events and 'relay.stop_created' in events


def test_failed_obs_stop_still_reaps_owned_listener(setup):
    obs, transport, events = setup
    obs.active = True
    obs.fail = 'stop'
    transport.update(running=True, ready=True)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(bridge.run('stop', obs=obs))
    assert events[-1] == 'relay.stop' and not transport['running']


def test_invalid_action_does_not_open_ownership_lock(setup, monkeypatch):
    def unexpected():
        raise AssertionError('lock must not be opened')
    monkeypatch.setattr(bridge.relay, 'bridge_lock', unexpected)
    with pytest.raises(ValueError):
        asyncio.run(bridge.run('startStream', obs=setup[0]))


@pytest.mark.parametrize('created_here', [False, True])
def test_real_thread_start_cancellation_settles_before_receipt_owned_cleanup(setup, monkeypatch, created_here):
    """The native thread actually outlives cancellation; it must not outlive ownership."""
    obs, transport, events = setup
    entered = threading.Event()
    release = threading.Event()
    thread_lock = threading.Lock()
    original = bridge.relay.run
    def run(action):
        if action != 'start':
            return original(action)
        assert thread_lock.acquire(blocking=False)
        try:
            entered.set()
            assert release.wait(2)
            transport.update(running=True, ready=True)
            return {**transport, 'pid': 12345, 'start_ticks': 7,
                    'created_here': created_here, 'local_only': True, 'transport': 'srt_to_udp'}
        finally:
            thread_lock.release()
    cleanup = bridge.relay.stop_created
    def stop_created(receipt):
        assert not thread_lock.locked(), 'cleanup must wait for the actual start thread'
        return cleanup(receipt)
    monkeypatch.setattr(bridge.relay, 'run', run)
    monkeypatch.setattr(bridge.relay, 'stop_created', stop_created)
    async def scenario():
        pending = asyncio.create_task(bridge.run('start', obs=obs))
        try:
            for _ in range(500):
                if entered.is_set(): break
                await asyncio.sleep(.001)
            assert entered.is_set()
            pending.cancel(); await asyncio.sleep(.01)
            pending.cancel(); await asyncio.sleep(.01)
            assert not pending.done() and 'relay.stop_created' not in events
            release.set()
            with pytest.raises(asyncio.CancelledError): await pending
            assert transport['running'] is not created_here
            assert events.count('relay.stop_created') == int(created_here)
            assert 'obs.start' not in events
        finally:
            release.set()
    asyncio.run(scenario())


def test_actual_start_receipt_preserves_relay_created_after_status_snapshot(setup, monkeypatch):
    obs, transport, events = setup
    obs.fail = 'start'
    original = bridge.relay.run
    def run(action):
        if action == 'start':
            # Another trusted relay CLI won the creation race after status.
            transport.update(running=True, ready=True)
        return original(action)
    monkeypatch.setattr(bridge.relay, 'run', run)
    with pytest.raises(asyncio.TimeoutError): asyncio.run(bridge.run('start', obs=obs))
    assert transport['running'] and 'relay.stop_created' not in events


def test_cancel_wait_is_bounded_but_owned_cleanup_keeps_bridge_lock(setup, monkeypatch):
    from contextlib import contextmanager
    obs, transport, events = setup
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    held = {'value': False}
    @contextmanager
    def lease():
        if held['value']:
            raise RuntimeError('synthetic_bridge_busy')
        held['value'] = True
        try:
            yield
        finally:
            held['value'] = False
    original = bridge.relay.run
    def run(action):
        if action == 'start':
            entered.set()
            assert release.wait(2)
        return original(action)
    original_cleanup = bridge.relay.stop_created
    def stop_created(receipt):
        try:
            return original_cleanup(receipt)
        finally:
            finished.set()
    monkeypatch.setattr(bridge.relay, 'bridge_lock', lease)
    monkeypatch.setattr(bridge.relay, 'run', run)
    monkeypatch.setattr(bridge.relay, 'stop_created', stop_created)
    monkeypatch.setattr(bridge, '_CANCEL_SETTLE_TIMEOUT', .02)
    async def scenario():
        pending = asyncio.create_task(bridge.run('start', obs=obs))
        try:
            for _ in range(500):
                if entered.is_set(): break
                await asyncio.sleep(.001)
            assert entered.is_set()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError): await asyncio.wait_for(pending, .3)
            assert held['value'], 'late native thread must retain the owner lease'
            with pytest.raises(RuntimeError, match='synthetic_bridge_busy'):
                await bridge.run('status', obs=obs)
            release.set()
            for _ in range(500):
                if finished.is_set() and not held['value']: break
                await asyncio.sleep(.001)
            assert finished.is_set() and not held['value'] and not transport['running']
        finally:
            release.set()
    asyncio.run(scenario())


def test_cancel_during_real_stop_thread_keeps_lock_until_stop_finishes(setup, monkeypatch):
    obs, transport, events = setup
    obs.active = True
    transport.update(running=True, ready=True)
    entered, release = threading.Event(), threading.Event()
    original = bridge.relay.run
    def run(action):
        if action == 'stop':
            entered.set()
            assert release.wait(2)
        return original(action)
    monkeypatch.setattr(bridge.relay, 'run', run)
    async def scenario():
        pending = asyncio.create_task(bridge.run('stop', obs=obs))
        try:
            for _ in range(500):
                if entered.is_set(): break
                await asyncio.sleep(.001)
            assert entered.is_set()
            pending.cancel(); await asyncio.sleep(.01); pending.cancel()
            assert not pending.done()
            release.set()
            with pytest.raises(asyncio.CancelledError): await pending
            assert transport['running'] is False
        finally:
            release.set()
    asyncio.run(scenario())
