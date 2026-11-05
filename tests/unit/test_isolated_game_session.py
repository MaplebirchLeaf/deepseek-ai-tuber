"""Isolation boundaries without loading native code, a game, or the real desktop."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from utils.isolated_game_session import IsolatedGameSession, _process_start, _window_manager


@pytest.fixture
def session(tmp_path):
    sdk = tmp_path / 'sdk'
    (sdk / 'dist').mkdir(parents=True)
    (sdk / 'package.json').write_text(json.dumps({'name': '@trycua/cua-driver', 'version': '0.28.0'}))
    (sdk / 'dist/index.js').write_text("throw Error('native must not load in unit tests')")
    return IsolatedGameSession(sdk_root=sdk, state_dir=tmp_path / 'private-state')


def test_environment_cannot_inherit_host_display_wayland_or_bus(session, monkeypatch):
    monkeypatch.setenv('DISPLAY', ':0')
    monkeypatch.setenv('XAUTHORITY', '/host/authority')
    for key in ('WAYLAND_DISPLAY', 'WAYLAND_SOCKET', 'AT_SPI_BUS_ADDRESS', 'DBUS_SESSION_BUS_ADDRESS'):
        monkeypatch.setenv(key, 'host-only')
    session.display = ':199'
    env = session.environment()
    assert env['DISPLAY'] == ':199' and env['XAUTHORITY'] == str(session.authority)
    assert env['DBUS_SESSION_BUS_ADDRESS'] == f'unix:path={session.state_dir}/no-bus'
    assert env['CUA_DRIVER_RS_ENABLE_WAYLAND'] == '0' and env['XDG_SESSION_TYPE'] == 'x11'
    assert env['NO_AT_BRIDGE'] == '1'
    assert not any(key in env for key in ('WAYLAND_DISPLAY', 'WAYLAND_SOCKET', 'AT_SPI_BUS_ADDRESS'))
    assert os.environ['DISPLAY'] == ':0' and os.environ['DBUS_SESSION_BUS_ADDRESS'] == 'host-only'
    assert session.state_dir.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize('configured', [None, '900'])
def test_sdk_idle_ttl_defaults_only_in_private_driver_and_preserves_caller(session, monkeypatch, configured):
    key = 'CUA_DRIVER_RS_SESSION_IDLE_TTL_SECS'
    if configured is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, configured)
    session.display = ':199'
    assert session.environment()[key] == (configured or '7200')
    assert session.environment(driver=False).get(key) == configured
    assert os.environ.get(key) == configured


def test_missing_runtime_stops_without_installing_or_starting_a_child(session, monkeypatch):
    monkeypatch.setattr('utils.isolated_game_session.shutil.which', lambda _name: None)
    with pytest.raises(RuntimeError, match='不会自动安装'):
        session.start()
    assert session._owned == []
    assert json.loads((session.state_dir / 'closed.json').read_text())['closed'] is True
    assert not session.authority.exists()


def test_game_environment_keeps_steam_audio_ipc_without_relaxing_driver(session, monkeypatch):
    monkeypatch.setenv('XDG_RUNTIME_DIR', '/run/user/fixture')
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', 'unix:path=/run/user/fixture/bus')
    monkeypatch.setenv('SteamAppId', '4348910')
    monkeypatch.setenv('WAYLAND_DISPLAY', 'wayland-0')
    for key in ('GDK_BACKEND', 'QT_QPA_PLATFORM', 'SDL_VIDEODRIVER'):
        monkeypatch.setenv(key, 'wayland')
    session.display = ':199'
    game = session.environment(driver=False)
    assert game['DISPLAY'] == ':199' and game['XAUTHORITY'] == str(session.authority)
    assert 'WAYLAND_DISPLAY' not in game
    assert game['XDG_RUNTIME_DIR'] == '/run/user/fixture' and game['SteamAppId'] == '4348910'
    assert game['DBUS_SESSION_BUS_ADDRESS'] == 'unix:path=/run/user/fixture/bus'
    assert game['PROTON_USE_WINED3D'] == '1'
    assert game['GDK_BACKEND'] == 'x11' and game['QT_QPA_PLATFORM'] == 'xcb' and game['SDL_VIDEODRIVER'] == 'x11'
    assert os.environ['SDL_VIDEODRIVER'] == 'wayland'
    assert session.environment()['DBUS_SESSION_BUS_ADDRESS'].endswith('/no-bus')


def test_nested_game_disables_only_steam_overlay_preload(session, monkeypatch):
    original = '/steam/ubuntu12_32/gameoverlayrenderer.so:/custom/helper.so /steam/ubuntu12_64/gameoverlayrenderer.so'
    monkeypatch.setenv('LD_PRELOAD', original)
    session.display = ':199'
    assert session.environment(driver=False)['LD_PRELOAD'] == '/custom/helper.so'
    assert os.environ['LD_PRELOAD'] == original


def test_release_latches_session_and_never_replays_a_late_action(session):
    assert session.request('release') == {'released': True, 'session_closed': True}
    with pytest.raises(RuntimeError, match='已经停止'):
        session.request('click', x=10, y=10)
    with pytest.raises(RuntimeError, match='只能启动一次'):
        session.start()
    with pytest.raises(RuntimeError):
        session.environment()


def test_right_click_is_forwarded_only_for_a_gamescope_session(session, monkeypatch):
    import io
    from types import SimpleNamespace
    stream = io.BytesIO()
    session._driver, session.ready = SimpleNamespace(stdin=stream), {'ready': True}
    monkeypatch.setattr(session, 'status', lambda: {'backend': 'xephyr'})
    with pytest.raises(RuntimeError, match='Gamescope'):
        session.request('right_click', x=10, y=10)
    assert stream.getvalue() == b''
    monkeypatch.setattr(session, 'status', lambda: {'backend': 'gamescope'})
    monkeypatch.setattr(session, '_reply', lambda sequence, timeout: {'ready': True})
    assert session.request('right_click', x=10, y=10)['ready']
    assert json.loads(stream.getvalue()) == {'id': 1, 'op': 'right_click', 'x': 10, 'y': 10}


def test_close_stops_only_children_started_by_this_adapter(session):
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True)
    try:
        owned = session._spawn([sys.executable, '-c', 'import time; time.sleep(20)'], env=os.environ.copy(), log='owned.log')
        assert _process_start(owned.pid)
        session.close()
        assert owned.poll() is not None
        assert unrelated.poll() is None
        session.close()  # Idempotent; an old PID is never searched or signalled again.
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=3)


def test_foreign_screenshot_path_fails_closed(session, tmp_path):
    read, write = os.pipe()
    class Driver:
        stdin = open(os.devnull, 'wb', buffering=0)
        stdout = os.fdopen(read, 'rb', buffering=0)
        def poll(self): return 0  # Exited child can still have a buffered protocol reply.
    driver = Driver()
    session._driver, session.ready = driver, {'width': 960, 'height': 540}
    os.write(write, json.dumps({'id': 1, 'ok': True, 'result': {'image_path': str(tmp_path / 'foreign.png')}}).encode() + b'\n')
    try:
        with pytest.raises(RuntimeError, match='截图路径无效'):
            session.request('observe')
        error = json.loads((session.state_dir / 'driver-error.json').read_text())
        assert error['operation'] == 'observe' and error['error'] == 'RuntimeError'
        assert '截图路径无效' in error['message']
        assert (session.state_dir / 'driver-error.json').stat().st_mode & 0o077 == 0
        with pytest.raises(RuntimeError, match='已经停止'):
            session.request('observe')
    finally:
        os.close(write)
        driver.stdin.close()
        driver.stdout.close()


def test_existing_state_and_foreign_sdk_are_not_adopted(session, tmp_path):
    (session.state_dir / 'existing.json').write_text('{}')
    with pytest.raises(ValueError, match='全新空目录'):
        IsolatedGameSession(sdk_root=session.sdk_root, state_dir=session.state_dir)
    metadata = session.sdk_root / 'package.json'
    metadata.write_text('{"name":"@trycua/cua-driver","version":"99.0.0"}')
    with pytest.raises(ValueError, match='0.28.0'):
        IsolatedGameSession(sdk_root=session.sdk_root, state_dir=tmp_path / 'other')


def test_foreign_identity_does_not_prevent_other_owned_children_from_closing(session):
    owned = session._spawn([sys.executable, '-c', 'import time; time.sleep(20)'], env=os.environ.copy(), log='owned.log')
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True)
    session._owned.append((unrelated, 'forged-start'))
    try:
        with pytest.raises(RuntimeError, match='未能全部安全关闭'):
            session.close()
        assert owned.poll() is not None and unrelated.poll() is None
        assert json.loads((session.state_dir / 'closed.json').read_text())['closed'] is False
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=3)


def test_status_does_not_mistake_last_snapshot_for_live_children(session):
    children = [session._spawn([sys.executable, '-c', 'import time; time.sleep(20)'],
                env=os.environ.copy(), log=f'owned-{index}.log') for index in range(3)]
    session._wm, session._driver = children[1:]
    session.ready = {'width': 960, 'height': 540}
    try:
        assert session.status()['ready'] is True
        assert [child['role'] for child in session.status()['children']] == ['xephyr', 'wm', 'node']
        children[1].terminate()
        children[1].wait(timeout=3)
        assert children[0].poll() is None and children[2].poll() is None
        assert session.ready and session.status()['ready'] is False
    finally:
        session.close()
    assert session.status()['closed'] is True and session.status()['ready'] is False


def test_cancel_interrupts_owned_driver_without_waiting_for_action_or_closing_display(session):
    display = session._spawn([sys.executable, '-c', 'import time; time.sleep(20)'], env=os.environ.copy(), log='display.log')
    wm = session._spawn([sys.executable, '-c', 'import time; time.sleep(20)'], env=os.environ.copy(), log='wm.log')
    driver = session._spawn([sys.executable, '-c', 'import time; time.sleep(20)'], env=os.environ.copy(), log='driver.log')
    session._wm, session._driver, session.ready = wm, driver, {'width': 960, 'height': 540}
    try:
        with session._io:
            assert session.cancel() is True
        driver.wait(timeout=3)
        assert display.poll() is None and wm.poll() is None
        assert session.status()['ready'] is False
        with pytest.raises(RuntimeError, match='已经停止'):
            session.request('click', x=10, y=10)
    finally:
        session.close()
    assert display.poll() is not None and wm.poll() is not None


def test_window_manager_prefers_path_then_exact_user_toolchain(monkeypatch, tmp_path):
    monkeypatch.setattr('utils.isolated_game_session.shutil.which', lambda _: '/installed/twm')
    assert _window_manager() == '/installed/twm'
    monkeypatch.setattr('utils.isolated_game_session.shutil.which', lambda _: None)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    with pytest.raises(RuntimeError, match='不会自动安装'):
        _window_manager()
    local = tmp_path / '.local/lib/dafeiyu-toolchains/twm/usr/bin/twm'
    local.parent.mkdir(parents=True)
    local.write_text('#!/bin/sh\nexit 0\n')
    local.chmod(0o700)
    assert _window_manager() == str(local)


def test_missing_wm_is_rejected_before_starting_the_display(session, monkeypatch):
    monkeypatch.setattr('utils.isolated_game_session.shutil.which', lambda name: '/installed/' + name)
    def unavailable():
        raise RuntimeError('twm unavailable')
    monkeypatch.setattr('utils.isolated_game_session._window_manager', unavailable)
    with pytest.raises(RuntimeError, match='twm unavailable'):
        session.start()
    assert session._owned == [] and not session.authority.exists()


def test_exited_wm_never_counts_as_ready(session):
    class Exited:
        def poll(self): return 1
    session.display = ':199'
    with pytest.raises(RuntimeError, match='未启动输入驱动'):
        session._wait_window_manager(Exited(), '/unused/xwininfo')
