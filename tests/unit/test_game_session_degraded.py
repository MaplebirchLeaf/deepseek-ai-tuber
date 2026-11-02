"""Driver loss revokes input without treating the running game as disposable."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from contextlib import nullcontext

import pytest

from utils.isolated_game_session import IsolatedGameSession
from utils import probably_stolen_control as control


def test_expired_observe_revokes_driver_but_preserves_display(tmp_path):
    sdk = tmp_path / 'sdk'
    (sdk / 'dist').mkdir(parents=True)
    (sdk / 'package.json').write_text('{"name":"@trycua/cua-driver","version":"0.28.0"}')
    (sdk / 'dist/index.js').touch()
    session = IsolatedGameSession(sdk_root=sdk, state_dir=tmp_path / 'session')
    display = session._spawn([sys.executable, '-c', 'import time;time.sleep(20)'],
                             env=os.environ.copy(), log='display.log')
    read, write = os.pipe()
    class Driver:
        stdin = open(os.devnull, 'wb', buffering=0)
        stdout = os.fdopen(read, 'rb', buffering=0)
        def poll(self): return 0
    driver = Driver()
    session._driver, session.ready = driver, {'width': 960, 'height': 540}
    session.authority.touch(mode=0o600)
    os.write(write, json.dumps({'id': 1, 'ok': False,
        'error': 'this session has ended; call start_session explicitly to reuse its label'}).encode() + b'\n')
    try:
        with pytest.raises(RuntimeError):
            session.request('observe')
        assert display.poll() is None, 'capture failure must preserve the game display'
        assert session.authority.exists() and not session.status()['closed']
        assert session.status()['degraded'] and not session.status()['ready']
        with pytest.raises(RuntimeError):
            session.request('click', x=1, y=1)
        session.close()
        assert display.poll() is not None
    finally:
        session.close()
        os.close(write)
        driver.stdin.close()
        driver.stdout.close()


class Session:
    def __init__(self, *, state_dir, **_):
        self.state_dir = Path(state_dir)
        self.width, self.height, self.display, self.window_title = 1280, 720, ':199', 'Private fixture'
        self.ready, self.closed, self.revoked, self.calls = True, False, False, []
        self.status_error = False
    def start(self): self.state_dir.mkdir(mode=0o700); return self
    def status(self):
        if self.status_error:
            raise RuntimeError('driver unavailable')
        return {'ready': self.ready and not self.revoked and not self.closed, 'closed': self.closed}
    def environment(self, *, driver): return dict(os.environ)
    def request(self, op, **parameters):
        self.calls.append(op)
        raise RuntimeError('this session has ended; call start_session explicitly to reuse its label')
    def revoke_input(self): self.revoked = True; self.ready = False
    def cancel(self): self.revoke_input()
    def close(self): self.cancel(); self.closed = True


class Process:
    pid, returncode = 7654321, None
    def poll(self): return self.returncode
    def wait(self, timeout): return self.returncode


@pytest.fixture
def owned_process(monkeypatch):
    process, signals = Process(), []
    monkeypatch.setattr(control, '_process_start', lambda _: 'fixture-start')
    monkeypatch.setattr(control, 'child_subreaper', nullcontext)
    def terminate(pid, start, signum):
        assert pid == process.pid and start == 'fixture-start'
        signals.append(signum)
        process.returncode = -signum
    monkeypatch.setattr(control, '_signal_owned', terminate)
    return process, signals


def test_observe_failure_preserves_game_and_rejects_later_input(tmp_path, owned_process):
    session = Session(state_dir=tmp_path / 'session').start()
    owner = control.GameControl(session, tmp_path)
    process, signals = owned_process
    owner.prepare_launch()
    owner.attach(process)
    try:
        with pytest.raises(control.ControlError, match='session_unavailable'):
            owner.dispatch({'op': 'observe'})
        assert process.poll() is None and signals == [] and not session.closed
        assert owner.status()['mode'] == 'degraded' and owner.status()['running']
        assert owner.status()['degraded'] and not owner.status()['ready']
        for op in ('observe', 'click'):
            with pytest.raises(control.ControlError, match='session_unavailable'):
                owner.dispatch({'op': op, **({'x': 1, 'y': 1} if op == 'click' else {})})
        assert session.calls == ['observe']
        assert owner.dispatch({'op': 'estop'})['stopped']
        assert process.poll() is not None and signals and session.closed
    finally:
        owner.close()


@pytest.mark.parametrize('status_error', [False, True])
def test_monitor_preserves_game_when_session_becomes_unready(tmp_path, monkeypatch, owned_process, status_error):
    # Short socket paths keep the test independent of pytest's temporary root length.
    import tempfile
    monkeypatch.setenv('SteamAppId', '4348910')
    monkeypatch.delenv('SteamGameId', raising=False)
    process, signals = owned_process
    sessions, errors = [], []
    def factory(**options):
        session = Session(**options)
        sessions.append(session)
        return session
    with tempfile.TemporaryDirectory(prefix='dfy-degraded-') as folder:
        directory = Path(folder)
        def run():
            try:
                control.run_game([sys.executable, '-c', 'fixture only'], state_dir=directory,
                    sdk_root=directory, session_factory=factory,
                    process_factory=lambda *a, **kw: process, install_signals=False)
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=run)
        thread.start()
        try:
            end = time.monotonic() + 2
            while not (directory / 'control.sock').exists() and time.monotonic() < end:
                time.sleep(.01)
            sessions[0].ready = False
            sessions[0].status_error = status_error
            time.sleep(.35)
            assert thread.is_alive() and process.poll() is None and not signals
            assert control.client_request('status', state_dir=directory)['mode'] == 'degraded'
            assert control.client_request('estop', state_dir=directory)['stopped']
        finally:
            if process.returncode is None:
                process.returncode = 0
            thread.join(timeout=3)
        assert not thread.is_alive() and not errors
        assert sessions[0].closed
