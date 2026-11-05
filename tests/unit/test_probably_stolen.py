"""Read-only installation diagnostics, using temporary Steam libraries only."""
# Copyright (C) 2026 maplebirchleaf. SPDX-License-Identifier: GPL-3.0-only
import json
from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
import os
import signal
import socket
import threading
import tempfile
import textwrap
import time

import pytest

from tools import probably_stolen as probe
from utils import probably_stolen_control as control


def install(tmp_path, *, directory='Probably Stolen', extra=''):
    apps = tmp_path / 'steamapps'
    apps.mkdir(parents=True)
    (apps / 'appmanifest_4348910.acf').write_text(
        '"AppState" { "appid" "4348910" "name" "Probably Stolen" '
        f'"installdir" "{directory}" "buildid" "26337366" '
        f'"StateFlags" "4" "LastOwner" "PRIVATE_ACCOUNT_ID" {extra}' + '}', encoding='utf-8')
    game = apps / 'common' / 'Probably Stolen'
    game.mkdir(parents=True)
    for name in probe.KEY_FILES:
        path = game / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'NOT EXECUTABLE')
    (game / 'MonoBleedingEdge').mkdir()
    (game / 'Mods').mkdir()
    return apps, game


def test_reports_only_install_metadata_without_running_game_or_proton(tmp_path, monkeypatch):
    apps, game = install(tmp_path)
    mod = game / 'Mods' / 'Observer'
    mod.mkdir()
    (mod / 'manifest.xml').write_text('<Manifest><ID>observer</ID><Name>Observer</Name>'
        '<Author>local-author</Author><ModVersion>0.1</ModVersion>'
        '<GameVersions><Version>0.46D</Version></GameVersions></Manifest>')
    proton = apps / 'common' / 'Proton Experimental'
    proton.mkdir()
    (proton / 'proton').write_text('DO NOT EXECUTE')
    (apps / 'compatdata' / '4348910').mkdir(parents=True)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('must not execute anything'))
    monkeypatch.setattr(probe.shutil, 'which', lambda name: '/example/dotnet')
    result = probe.doctor(apps)
    assert result['appid'] == 4348910 and result['build'] == '26337366'
    assert result['gamepath'] == str(game) and result['windows_unity_mono']
    assert result['compatdata_exists'] and result['proton_candidates'] == [str(proton)]
    assert result['proton_selection'] == 'not_checked'
    assert result['next_stage'] == 'waiting_for_first_launch'
    assert result['mod_manifests'][0]['mod_version'] == '0.1'
    assert result['mod_manifests'][0]['declared_game_versions'] == ['0.46D']
    assert 'PRIVATE_ACCOUNT_ID' not in json.dumps(result)


@pytest.mark.parametrize('content', [
    '"AppState" { "appid" "4348910"',
    '"AppState" { "appid" "999" }',
    '"AppState" { "appid" "4348910" } trailing-garbage',
])
def test_damaged_or_wrong_app_manifest_is_rejected(tmp_path, content):
    apps, _ = install(tmp_path)
    (apps / 'appmanifest_4348910.acf').write_text(content)
    with pytest.raises(ValueError, match='清单'):
        probe.doctor(apps)


@pytest.mark.parametrize('directory', ['../private', '/tmp/private', 'C:\\\\private'])
def test_manifest_cannot_redirect_scan_outside_game_directory(tmp_path, directory):
    apps, _ = install(tmp_path, directory=directory)
    with pytest.raises(ValueError, match='目录'):
        probe.doctor(apps)


def test_symlink_escape_and_xml_entities_are_not_followed(tmp_path):
    apps, game = install(tmp_path)
    outside = tmp_path / 'private'
    outside.mkdir()
    (outside / 'manifest.xml').write_text('PRIVATE CONTENT')
    (game / 'Mods' / 'link').symlink_to(outside, target_is_directory=True)
    mod = game / 'Mods' / 'bad'
    mod.mkdir()
    (mod / 'manifest.xml').write_text('<!DOCTYPE x [<!ENTITY leak SYSTEM "file:///private">]>'
        '<Manifest><Name>&leak;</Name></Manifest>')
    result = probe.doctor(apps)
    assert len(result['mod_manifests']) == 1
    assert result['mod_manifests'][0]['error'] == 'invalid_manifest'
    assert 'PRIVATE CONTENT' not in json.dumps(result)
    (game / 'Mods').rename(game / 'old-mods')
    (game / 'Mods').symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='目录'):
        probe.doctor(apps)


def test_install_directory_symlink_cannot_escape_selected_library(tmp_path):
    apps, game = install(tmp_path)
    outside = tmp_path / 'private'
    outside.mkdir()
    game.rename(game.parent / 'preserved')
    game.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='目录'):
        probe.doctor(apps)


def test_flatpak_and_external_library_discovery(tmp_path):
    apps, game = install(tmp_path / 'external')
    flatpak = tmp_path / '.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps'
    flatpak.mkdir(parents=True)
    (flatpak / 'libraryfolders.vdf').write_text('"libraryfolders" { "0" { "path" "'
        + str(apps.parent) + '" } }')
    assert probe.doctor(home=tmp_path)['gamepath'] == str(game)


def test_cli_missing_installation_is_json_error_without_account_values(tmp_path):
    completed = subprocess.run([sys.executable, str(Path(probe.__file__)), '--steamapps', str(tmp_path)],
        text=True, capture_output=True, check=False)
    result = json.loads(completed.stdout)
    assert completed.returncode == 1 and result['ok'] is False
    assert result['appid'] == 4348910 and '未安装' in result['message']


class FakeSession:
    def __init__(self, *, sdk_root=None, state_dir, width=1280, height=720):
        self.state_dir, self.width, self.height = Path(state_dir), width, height
        self.display, self.window_title, self.ready = ':199', 'Private game fixture', None
        self.closed, self.entered = threading.Event(), threading.Event()
        self.calls, self.block = [], False

    def start(self):
        self.state_dir.mkdir(mode=0o700)
        self.ready = {'image_path': str(self.state_dir / 'frame.png')}
        return self

    def status(self):
        closed = self.closed.is_set()
        return {'ready': self.ready is not None and not closed, 'closed': closed,
                'children': [{'role': 'node', 'pid': 781234, 'running': not closed,
                              'returncode': -15 if closed else None}]}

    def environment(self, *, driver):
        assert driver is False
        return {**os.environ, 'DISPLAY': self.display, 'XAUTHORITY': str(self.state_dir / 'authority')}

    def request(self, op, **parameters):
        self.calls.append((op, parameters))
        if self.block:
            self.entered.set()
            assert self.closed.wait(3), 'estop did not cancel in-flight request'
        return {'image_path': str(self.state_dir / 'frame.png'), 'width': self.width, 'height': self.height}

    def close(self):
        self.ready = None
        self.closed.set()

    def cancel(self):
        self.close()


class FakeProcess:
    pid = 7654321

    def __init__(self, *arguments, **options):
        self.arguments, self.options, self.returncode = arguments, options, None

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        return self.returncode


@pytest.fixture
def process_ownership(monkeypatch):
    process, signals = FakeProcess(), []
    monkeypatch.setattr(control, '_process_start', lambda pid: 'original-start')
    # These tests do not fork: leave the real process-wide flag to the subprocess regression.
    monkeypatch.setattr(control, 'child_subreaper', nullcontext)
    def terminate(pid, start, signum):
        assert start == 'original-start'
        signals.append((pid, signum))
        process.returncode = -signum
    monkeypatch.setattr(control, '_signal_owned', terminate)
    return process, signals


@pytest.fixture
def live_control(process_ownership):
    with tempfile.TemporaryDirectory(prefix='dfy-control-') as temporary:
        directory = control.private_directory(Path(temporary))
        session = FakeSession(state_dir=directory / 'session').start()
        owner = control.GameControl(session, directory)
        owner.prepare_launch()
        owner.attach(process_ownership[0])
        server = control.ControlServer(directory / 'control.sock', owner)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        try:
            yield directory, owner
        finally:
            owner.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def wire(directory, value):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(str(directory / 'control.sock'))
        client.sendall(value)
        with client.makefile('rb') as reader:
            return json.loads(reader.readline())


def test_private_socket_exposes_real_session_metadata_and_bounded_mouse(live_control):
    directory, owner = live_control
    status = control.client_request('status', state_dir=directory)
    assert status['app_id'] == 4348910 and status['backend'] == 'isolated_xephyr'
    assert status['running'] and status['ready'] and status['simulated'] is False
    assert status['state_dir'] == str(owner.session.state_dir)
    assert (directory / 'control.sock').stat().st_mode & 0o777 == 0o600
    frame = control.client_request('click', state_dir=directory, x=12, y=16)
    assert Path(frame['image_path']).parent == owner.session.state_dir
    assert owner.session.calls == [('click', {'x': 12, 'y': 16})]


def test_right_click_socket_is_fixed_and_gamescope_only(live_control, monkeypatch):
    directory, owner = live_control
    assert wire(directory, b'{"op":"right_click","x":12,"y":16}\n')['ok'] is False
    original = owner.session.status
    monkeypatch.setattr(owner.session, 'status', lambda: {**original(), 'backend': 'gamescope'})
    frame = control.client_request('right_click', state_dir=directory, x=12, y=16)
    assert Path(frame['image_path']).parent == owner.session.state_dir
    assert owner.session.calls == [('right_click', {'x': 12, 'y': 16})]
    assert wire(directory, b'{"op":"right_click","x":12,"y":16,"button":272}\n')['ok'] is False
    assert len(owner.session.calls) == 1


@pytest.mark.parametrize('payload', [
    b'{"op":"shell","command":"do not run"}\n',
    b'{"op":"click","x":true,"y":5}\n',
    b'{"op":"move","x":1280,"y":0}\n',
    b'{"op":"drag","fromX":0,"fromY":0,"toX":20,"toY":20,"duration_ms":1201}\n',
    b'{"op":"status","op":"observe"}\n',
    b'{"op":"move","x":NaN,"y":1}\n',
    b'{"op":{}}\n',
    b'{"op":"observe","padding":"' + b'x' * 4096 + b'"}\n',
])
def test_untrusted_requests_never_reach_mouse_driver(live_control, payload):
    directory, owner = live_control
    assert wire(directory, payload) == {'ok': False, 'error': 'invalid_request'}
    assert owner.session.calls == []


def test_peer_uid_and_directory_permissions_are_checked(live_control, monkeypatch):
    directory, owner = live_control
    monkeypatch.setattr(control, 'peer_uid', lambda _: os.getuid() + 1)
    assert wire(directory, b'{"op":"observe"}\n')['error'] == 'permission_denied'
    assert not owner.session.calls
    directory.chmod(0o755)
    with pytest.raises(control.ControlError, match='权限'):
        control.client_request('status', state_dir=directory)
    directory.chmod(0o700)


def test_estop_interrupts_inflight_action_and_discards_late_result(live_control):
    directory, owner = live_control
    owner.session.block = True
    result = []
    def move():
        try:
            control.client_request('move', state_dir=directory, x=15, y=15)
        except control.ControlError as error:
            result.append(str(error))
    thread = threading.Thread(target=move)
    thread.start()
    assert owner.session.entered.wait(1)
    assert control.client_request('estop', state_dir=directory)['stopped']
    thread.join(timeout=2)
    assert not thread.is_alive() and result and '取消' in result[0]
    assert owner.session.closed.is_set()
    assert not control.client_request('status', state_dir=directory)['ready']


def test_run_preserves_exact_steam_arguments_and_cleans_only_owned_session(monkeypatch, process_ownership):
    monkeypatch.setenv('SteamAppId', '4348910')
    monkeypatch.delenv('SteamGameId', raising=False)
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', 'preserved-fixture-bus')
    process, signals = process_ownership
    captured, errors = {}, []
    with tempfile.TemporaryDirectory(prefix='dfy-launch-') as temporary:
        directory = Path(temporary)
        arguments = [sys.executable, '-c', 'never executed', 'space argument', '$literal']
        def spawn(command, **options):
            captured.update(command=command, options=options)
            return process
        def run():
            try:
                control.run_game(arguments, state_dir=directory, sdk_root=directory,
                    session_factory=FakeSession, process_factory=spawn, install_signals=False)
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 2
        while not (directory / 'control.sock').exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert control.client_request('status', state_dir=directory)['running']
        with pytest.raises(control.ControlError, match='已有运行'):
            with control.instance_lock(directory):
                pytest.fail('second instance admitted')
        control.client_request('estop', state_dir=directory)
        thread.join(timeout=2)
        assert not thread.is_alive() and not errors
        assert captured['command'] == arguments
        assert captured['options']['env']['DISPLAY'] == ':199'
        assert captured['options']['env']['DBUS_SESSION_BUS_ADDRESS'] == 'preserved-fixture-bus'
        assert captured['options']['start_new_session'] is True
        assert captured['options']['close_fds'] is False
        assert signals and all(pid == process.pid for pid, _ in signals)
        assert not (directory / 'control.sock').exists()
        receipt_file = next(directory.glob('session-*/exit.json'))
        receipt = json.loads(receipt_file.read_text())
        assert receipt['reason'] == 'operator_stop'
        assert receipt['after_cleanup']['launch_process_returncode'] == -15
        assert receipt_file.stat().st_mode & 0o777 == 0o600
        assert 'preserved-fixture-bus' not in receipt_file.read_text()


def test_missing_steam_context_and_changed_pid_fail_closed(monkeypatch, process_ownership):
    with pytest.raises(ValueError, match='Steam'):
        control.validate_launch([sys.executable], {})
    with tempfile.TemporaryDirectory(prefix='dfy-owned-') as temporary:
        session = FakeSession(state_dir=Path(temporary) / 'session').start()
        owner = control.GameControl(session, Path(temporary))
        owner.attach(process_ownership[0])
        monkeypatch.setattr(control, '_process_start', lambda pid: 'different-start')
        with pytest.raises(control.ControlError, match='身份'):
            owner.close()
        assert session.closed.is_set() and not process_ownership[1]


def test_cli_keeps_all_arguments_after_double_dash_and_masks_upstream_errors(monkeypatch, tmp_path, capsys):
    captured = {}
    def run(arguments, **options):
        captured.update(arguments=arguments, options=options)
        return 0
    monkeypatch.setattr(control, 'run_game', run)
    assert probe.main(['run', '--state-dir', str(tmp_path), '--', sys.executable, 'space argument', '--sdk-root', '$literal']) == 0
    assert captured['arguments'] == [sys.executable, 'space argument', '--sdk-root', '$literal']
    assert captured['options']['state_dir'] == tmp_path
    def broken(*a, **kw):
        raise RuntimeError('PRIVATE_UPSTREAM_ENVIRONMENT')
    monkeypatch.setattr(control, 'run_game', broken)
    assert probe.main(['run', '--', sys.executable]) == 1
    assert 'PRIVATE_UPSTREAM_ENVIRONMENT' not in capsys.readouterr().out


def test_unstarted_server_thread_cannot_hang_shutdown(monkeypatch, process_ownership):
    monkeypatch.setenv('SteamAppId', '4348910')
    monkeypatch.delenv('SteamGameId', raising=False)
    def fail_start(_):
        raise RuntimeError('thread unavailable')
    monkeypatch.setattr(control.threading.Thread, 'start', fail_start)
    with tempfile.TemporaryDirectory(prefix='dfy-start-') as temporary:
        directory = Path(temporary)
        with pytest.raises(RuntimeError, match='thread unavailable'):
            control.run_game([sys.executable], state_dir=directory, sdk_root=directory,
                session_factory=FakeSession, process_factory=lambda *a, **kw: process_ownership[0], install_signals=False)
        assert not (directory / 'control.sock').exists()
        assert process_ownership[0].returncode is not None
        receipt = json.loads(next(directory.glob('session-*/exit.json')).read_text())
        assert receipt['reason'] == 'start_failure'


def test_socket_constructor_failure_removes_only_its_new_socket(monkeypatch, process_ownership):
    def deny_chmod(*_):
        raise PermissionError('fixture')
    monkeypatch.setattr(control.os, 'chmod', deny_chmod)
    with tempfile.TemporaryDirectory(prefix='dfy-bind-') as temporary:
        directory = Path(temporary)
        session = FakeSession(state_dir=directory / 'session').start()
        owner = control.GameControl(session, directory)
        with pytest.raises(PermissionError):
            control.ControlServer(directory / 'control.sock', owner)
        assert not (directory / 'control.sock').exists()


def test_normal_launcher_exit_records_complete_descendant_scope_before_driver_cleanup(monkeypatch, process_ownership):
    monkeypatch.setenv('SteamAppId', '4348910')
    monkeypatch.delenv('SteamGameId', raising=False)
    process_ownership[0].returncode = 0
    with tempfile.TemporaryDirectory(prefix='dfy-exit-') as temporary:
        directory = Path(temporary)
        assert control.run_game([sys.executable], state_dir=directory, sdk_root=directory,
            session_factory=FakeSession, process_factory=lambda *a, **kw: process_ownership[0], install_signals=False) == 0
        receipt = json.loads(next(directory.glob('session-*/exit.json')).read_text())
        assert receipt['reason'] == 'normalgame_exit'
        assert receipt['process_scope'] == 'steam_launch_descendants_subreaper'
        assert receipt['descendants_tracked'] and receipt['game_exit_confirmed']
        assert receipt['before_cleanup']['ready'] is True
        assert receipt['before_cleanup']['launch_process_returncode'] == 0
        assert receipt['before_cleanup']['owned_children'][0]['returncode'] is None
        assert receipt['after_cleanup']['owned_children'][0]['returncode'] == -15


def test_driver_failure_receipt_is_bounded_and_written_once(live_control):
    directory, owner = live_control
    before = owner.exit_snapshot()
    owner.close('driver_unavailable')
    control.write_exit_receipt(owner, 'normalgame_exit', before, time.monotonic())
    file = owner.session.state_dir / 'exit.json'
    first = file.read_bytes()
    control.write_exit_receipt(owner, 'operator_stop', {}, time.monotonic())
    assert file.read_bytes() == first and len(first) <= 4096
    assert json.loads(first)['reason'] == 'driver_unavailable'


def test_cancel_failure_still_stops_game_and_closes_display(live_control, monkeypatch):
    _, owner = live_control
    def fail_cancel():
        raise RuntimeError('driver already exited')
    with monkeypatch.context() as patch:
        patch.setattr(owner.session, 'cancel', fail_cancel)
        with pytest.raises(RuntimeError, match='already exited'):
            owner.close('operator_stop')
    assert owner.game_exit_confirmed and owner.process.poll() == -signal.SIGTERM
    assert owner.session.closed.is_set()


def test_pidfd_identity_change_never_signals_reused_pid(monkeypatch):
    sent, closed = [], []
    with monkeypatch.context() as patch:
        patch.setattr(control.os, 'pidfd_open', lambda pid: 12345)
        patch.setattr(control, '_process_start', lambda pid: 'reused-start')
        patch.setattr(control.signal, 'pidfd_send_signal', lambda *args: sent.append(args))
        patch.setattr(control.os, 'close', closed.append)
        with pytest.raises(control.ControlError, match='身份'):
            control._signal_owned(999999, 'original-start', signal.SIGTERM)
    assert not sent and closed == [12345]


def test_estop_waits_for_double_fork_new_sid_and_preserves_unrelated_process():
    # Run the subreaper in a dedicated wrapper, never in the pytest process.
    with tempfile.TemporaryDirectory(prefix='dfy-fork-') as temporary:
        directory = Path(temporary)
        launcher = directory / 'launcher.py'
        launcher.write_text(textwrap.dedent('''
            import os, signal, sys, time
            from pathlib import Path
            if os.fork():
                os._exit(0)
            os.setsid()
            if os.fork():
                os._exit(0)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            Path(sys.argv[1]).write_text(str(os.getpid()))
            while True:
                time.sleep(.1)
        '''))
        harness = directory / 'wrapper.py'
        harness.write_text(textwrap.dedent('''
            import os, subprocess, sys
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            from utils.probably_stolen_control import run_game
            class Session:
                def __init__(self, *, state_dir, width, height, **_):
                    self.state_dir, self.width, self.height = Path(state_dir), width, height
                    self.display, self.window_title, self.closed = ':199', 'No GUI fixture', False
                def start(self):
                    self.state_dir.mkdir(mode=0o700)
                    self.baseline = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
                def environment(self, **_):
                    return dict(os.environ)
                def status(self):
                    return {'ready': not self.closed, 'closed': self.closed,
                            'children': [{'role': 'fixture', 'pid': self.baseline.pid,
                                          'running': self.baseline.poll() is None,
                                          'returncode': self.baseline.poll()}]}
                def cancel(self):
                    pass
                def close(self):
                    if not self.closed:
                        assert self.baseline.poll() is None, 'non-game child was stopped'
                        (self.state_dir / 'baseline-preserved').write_text('yes')
                        self.baseline.terminate()
                        self.baseline.wait(timeout=2)
                        self.closed = True
            raise SystemExit(run_game([sys.executable, sys.argv[3], sys.argv[4], 'PRIVATE_TEST_ARG'],
                state_dir=Path(sys.argv[2]), sdk_root=Path(sys.argv[2]), session_factory=Session))
        '''))
        state, pidfile = directory / 'control', directory / 'descendant.pid'
        environment = {**os.environ, 'SteamAppId': '4348910', 'PRIVATE_TEST_ENV': 'PRIVATE_TEST_SECRET'}
        environment.pop('SteamGameId', None)
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True)
        wrapper = subprocess.Popen([sys.executable, str(harness), str(Path(control.__file__).parents[1]),
            str(state), str(launcher), str(pidfile)], env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        descendant = identity = None
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not (pidfile.exists() and (state / 'control.sock').exists()):
                assert wrapper.poll() is None, wrapper.communicate(timeout=1)[1].decode()
                time.sleep(.02)
            assert pidfile.exists() and (state / 'control.sock').exists()
            descendant = int(pidfile.read_text())
            identity = control._process_start(descendant)
            assert identity and os.getsid(descendant) != wrapper.pid
            # The original launch root has exited, but its adopted game is still online.
            time.sleep(.25)
            assert wrapper.poll() is None
            assert control.client_request('status', state_dir=state)['running']
            assert control.client_request('estop', state_dir=state)['stopped']
            assert control._process_start(descendant) is None
            wrapper.communicate(timeout=3)
            assert wrapper.returncode == 0 and unrelated.poll() is None
            receipt_file = next(state.glob('session-*/exit.json'))
            receipt = json.loads(receipt_file.read_text())
            assert receipt['descendants_tracked'] and receipt['game_exit_confirmed']
            assert receipt['after_cleanup']['owned_game_alive'] == 0
            assert any(item['pid'] == descendant and item['returncode'] == -signal.SIGKILL
                       for item in receipt['after_cleanup']['owned_game_children'])
            assert (receipt_file.parent / 'baseline-preserved').read_text() == 'yes'
            assert 'PRIVATE_TEST_' not in receipt_file.read_text()
        finally:
            if wrapper.poll() is None:
                wrapper.terminate()
                try:
                    wrapper.communicate(timeout=6)
                except subprocess.TimeoutExpired:
                    wrapper.kill()
                    wrapper.communicate(timeout=2)
            if descendant is not None and identity and control._process_start(descendant) == identity:
                control._signal_owned(descendant, identity, signal.SIGKILL)
            unrelated.terminate()
            unrelated.wait(timeout=2)
