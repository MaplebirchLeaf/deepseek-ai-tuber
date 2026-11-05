"""Private EIS transport boundaries and button cleanup without GUI or real input."""
from collections import deque
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from utils.isolated_game_session import _process_start


@pytest.fixture
def helper(monkeypatch):
    folder = Path(__file__).parents[2] / 'tools'
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location('test_gamescope_eis', folder / 'gamescope_input.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('value', [
    {'op': 'click', 'x': 960, 'y': 1}, {'op': 'click', 'x': True, 'y': 1},
    {'op': 'click', 'x': 2, 'y': 1, 'button': 'right'}, {'op': 'mouse_down', 'x': 2, 'y': 1},
    {'op': 'drag', 'fromX': 1, 'fromY': 2, 'toX': 3, 'toY': 4, 'duration_ms': 1201},
    {'op': 'click', 'x': 2}, {'op': 'move', 'x': float('nan'), 'y': 3},
])
def test_only_bounded_pointer_requests_are_allowed(helper, value):
    with pytest.raises(ValueError):
        helper.validate_request(value, 960, 540)


def test_right_click_has_only_bounded_integer_coordinates(helper):
    request = {'op': 'right_click', 'x': 959, 'y': 539}
    assert helper.validate_request(request, 960, 540) == request
    for changed in ({'x': 960}, {'x': True}, {'x': 1.5}, {'y': -1},
                    {'button': 273}, {'key': 'CTRL'}, {'modifiers': []}, {'duration_ms': 100}):
        with pytest.raises(ValueError):
            helper.validate_request({**request, **changed}, 960, 540)


class FakeEI:
    """Models asynchronous device/PONG events; never calls a native input API."""
    def __init__(self):
        self.queue, self.events = deque([(1, None), (3, None), (5, None), (8, None)]), {}
        self.functions, self.calls = {}, []
        self.sequence, self.pings = 10, 100
        self.disconnect_after_pong = self.interrupt_press = self.interrupt_button = False
        self.last_pressed = False

    def __getattr__(self, name):
        if 'keyboard' in name or 'touch' in name:
            raise AssertionError('only pointer/button capability is allowed')
        if name not in self.functions:
            def function(*args):
                self.calls.append((name, args))
                if name == 'ei_new_sender': return 1
                if name == 'ei_setup_backend_fd':
                    os.close(args[1])
                    return 0
                if name == 'ei_get_event':
                    if not self.queue: return None
                    self.sequence += 1
                    self.events[self.sequence] = self.queue.popleft()
                    return self.sequence
                if name == 'ei_event_get_type': return self.events[args[0]][0]
                if name == 'ei_event_get_seat': return 2
                if name in ('ei_event_get_device', 'ei_device_ref'): return 3
                if name == 'ei_device_has_capability': return args[1] in (2, 32)
                if name == 'ei_new_ping':
                    self.pings += 1
                    return self.pings
                if name == 'ei_ping':
                    self.queue.append((90, args[0]))
                    if self.disconnect_after_pong: self.queue.append((2, None))
                if name == 'ei_event_pong_get_ping': return self.events[args[0]][1]
                if name == 'ei_now': return 123456
                if name == 'ei_device_button_button':
                    self.last_pressed = args[2]
                    if args[2] and self.interrupt_button:
                        self.interrupt_button = False
                        raise InterruptedError('cancel immediately after native press')
                if name == 'ei_device_frame' and self.last_pressed and self.interrupt_press:
                    self.interrupt_press = False
                    raise InterruptedError('cancel while held')
                return None
            self.functions[name] = function
        return self.functions[name]


def client(helper, fake):
    link, peer = socket.socketpair()
    try:
        return helper.PointerClient(link, lambda: None, library=fake)
    finally:
        link.close()
        peer.close()


@pytest.mark.parametrize(('operation', 'button'), [('click', 272), ('right_click', 273)])
def test_click_requires_matching_pong_for_every_frame_and_stops_before_unref(helper, monkeypatch, operation, button):
    fake = FakeEI()
    waits = []
    monkeypatch.setattr(helper.time, 'sleep', waits.append)
    pointer = client(helper, fake)
    try:
        pointer.perform({'op': operation, 'x': 809, 'y': 448}, lambda _: None)
    finally:
        pointer.close()
    buttons = [args for name, args in fake.calls if name == 'ei_device_button_button']
    assert [args[1:] for args in buttons] == [(button, True), (button, False)]
    assert waits == [.12, .25]
    names = [name for name, _ in fake.calls]
    assert names.count('ei_ping') == 5  # start, move, press, release, stop
    assert names.index('ei_device_stop_emulating') < names.index('ei_unref')
    assert not pointer.held and pointer.context is None


@pytest.mark.parametrize(('operation', 'button'), [('click', 272), ('right_click', 273)])
def test_cancel_during_pressed_frame_still_releases_actual_button_and_stops(helper, monkeypatch, operation, button):
    fake = FakeEI()
    fake.interrupt_press = True
    monkeypatch.setattr(helper.time, 'sleep', lambda _: None)
    pointer = client(helper, fake)
    with pytest.raises(InterruptedError, match='cancel while held'):
        try:
            pointer.perform({'op': operation, 'x': 809, 'y': 448}, lambda _: None)
        finally:
            pointer.close()
    buttons = [args[1:] for name, args in fake.calls if name == 'ei_device_button_button']
    assert buttons == [(button, True), (button, False)]
    assert any(name == 'ei_device_stop_emulating' for name, _ in fake.calls)
    assert pointer.context is None


def test_disconnect_after_emulated_pong_is_not_accepted_as_delivery(helper):
    fake = FakeEI()
    pointer = client(helper, fake)
    fake.disconnect_after_pong = True
    try:
        with pytest.raises(RuntimeError, match='断开'):
            pointer.barrier()
        assert not pointer.available
    finally:
        pointer.close()


def test_expired_request_cannot_inject_motion(helper):
    fake = FakeEI()
    pointer = client(helper, fake)
    pointer.deadline = 0
    try:
        with pytest.raises(TimeoutError):
            pointer.move(1, 2)
        assert not any(name == 'ei_device_pointer_motion_absolute' for name, _ in fake.calls)
    finally:
        pointer.close()


def test_endpoint_peer_must_be_the_recorded_compositor(helper, tmp_path):
    endpoint = tmp_path / 'gamescope-27-ei'
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(endpoint))
    listener.listen(1)
    child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(20)'], start_new_session=True)
    info = endpoint.stat()
    config = {'compositor_pid': child.pid, 'compositor_start': _process_start(child.pid), 'ei_socket': str(endpoint),
              'ei_socket_dev': info.st_dev, 'ei_socket_ino': info.st_ino}
    try:
        with pytest.raises(RuntimeError, match='本次compositor'):
            helper.endpoint_connection(config)
    finally:
        listener.close()
        child.terminate()
        child.wait(timeout=3)


@pytest.mark.parametrize(('operation', 'button'), [('click', 272), ('right_click', 273)])
def test_cancel_at_native_press_return_cannot_skip_button_neutralization(helper, monkeypatch, operation, button):
    fake = FakeEI()
    fake.interrupt_button = True
    monkeypatch.setattr(helper.time, 'sleep', lambda _: None)
    pointer = client(helper, fake)
    with pytest.raises(InterruptedError, match='native press'):
        try:
            pointer.perform({'op': operation, 'x': 809, 'y': 448}, lambda _: None)
        finally:
            pointer.close()
    assert [args[1:] for name, args in fake.calls if name == 'ei_device_button_button'] == [(button, True), (button, False)]
    assert not pointer.held and pointer.context is None


@pytest.mark.parametrize('operation', ['click', 'right_click'])
def test_refused_prepress_checkpoint_never_sends_a_button(helper, monkeypatch, operation):
    fake = FakeEI()
    monkeypatch.setattr(helper.time, 'sleep', lambda _: None)
    pointer = client(helper, fake)
    checkpoints = []
    def permit(stage):
        checkpoints.append(stage)
        if stage == 'before_press':
            raise helper.InputRefused('new popup')
    with pytest.raises(helper.InputRefused):
        try:
            pointer.perform({'op': operation, 'x': 809, 'y': 448}, permit)
        finally:
            pointer.close()
    assert checkpoints == ['before_move', 'before_press']
    assert not any(name == 'ei_device_button_button' for name, _ in fake.calls)
    assert pointer.context is None


def test_permission_gate_requires_exact_single_use_stage_and_sequence(helper, monkeypatch, capsys):
    import io
    class Input(io.BytesIO):
        def fileno(self): return 100
    monkeypatch.setattr(helper.select, 'select', lambda *_: ([100], [], []))
    helper.permission_gate('before_press', 2, Input(b'{"permit":true,"checkpoint":"before_press","sequence":2}\n'))
    assert json.loads(capsys.readouterr().out) == {'checkpoint': 'before_press', 'sequence': 2}
    for value in [b'{"permit":false,"checkpoint":"before_press","sequence":2}\n',
                  b'{"permit":true,"checkpoint":"before_press","sequence":1}\n',
                  b'{"permit":1,"checkpoint":"before_press","sequence":2}\n', b'{}\n', b'{', b'']:
        with pytest.raises(helper.InputRefused):
            helper.permission_gate('before_press', 2, Input(value))
