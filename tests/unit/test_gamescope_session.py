"""Gamescope boundaries without Steam, a real game, or native SDK imports."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from utils.gamescope_session import GamescopeSession
from utils.isolated_game_session import _process_start


@pytest.fixture
def session(tmp_path):
    sdk = tmp_path / 'sdk'
    (sdk / 'dist').mkdir(parents=True)
    (sdk / 'package.json').write_text('{"name":"@trycua/cua-driver","version":"0.28.0"}')
    (sdk / 'dist/index.js').write_text("throw Error('native must not load')")
    value = GamescopeSession(sdk_root=sdk, state_dir=tmp_path / 'state')
    value._capture_prefix = tmp_path / 'capture'
    return value


def test_gpu_game_environment_keeps_steam_ipc_and_removes_only_xephyr_injection(session, monkeypatch):
    monkeypatch.delenv('PROTON_USE_WINED3D', raising=False)
    monkeypatch.setenv('SteamAppId', '4348910')
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', 'unix:path=/original-bus')
    monkeypatch.setenv('LD_PRELOAD', '/steam/gameoverlayrenderer.so:/own/helper.so')
    monkeypatch.setenv('LD_LIBRARY_PATH', '/steam/old-runtime')
    monkeypatch.setenv('WAYLAND_DISPLAY', 'host-wayland')
    session.display = ':199'
    game = session.environment(driver=False)
    assert game['SteamAppId'] == '4348910' and game['DBUS_SESSION_BUS_ADDRESS'] == 'unix:path=/original-bus'
    assert 'PROTON_USE_WINED3D' not in game and 'WAYLAND_DISPLAY' not in game
    assert game['LD_PRELOAD'] == '/own/helper.so'
    assert game['LD_LIBRARY_PATH'] == '/steam/old-runtime'
    assert session.environment()['LD_LIBRARY_PATH'] == str(session.gamescope_root / 'usr/lib/x86_64-linux-gnu')
    assert session.environment()['DBUS_SESSION_BUS_ADDRESS'].endswith('/no-bus')
    monkeypatch.setenv('PROTON_USE_WINED3D', 'caller-choice')
    assert session.environment(driver=False)['PROTON_USE_WINED3D'] == 'caller-choice'


def test_missing_wayland_never_falls_back_to_host_display(session, monkeypatch):
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    monkeypatch.setenv('DISPLAY', ':0')
    with pytest.raises(RuntimeError, match='不会回退'):
        session.start()
    assert not session._owned and not session.authority.exists()


def test_private_compositor_runtime_uses_absolute_host_wayland_socket(session, monkeypatch, tmp_path, capture):
    host = tmp_path / 'host-wayland'
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(host))
    prefix = tmp_path / 'runtime'
    for path in ('usr/games/gamescope', 'usr/lib/x86_64-linux-gnu/libwlroots-0.18.so'):
        file = prefix / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    (prefix / 'usr/share/gamescope/scripts').mkdir(parents=True)
    session.gamescope_root = prefix
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    monkeypatch.setenv('WAYLAND_DISPLAY', host.name)
    monkeypatch.setenv('DISPLAY', ':0')
    try:
        env = session._parent_environment()
        assert env['WAYLAND_DISPLAY'] == str(host)
        assert env['XDG_RUNTIME_DIR'] == str(session._compositor_runtime)
        assert len(os.fsencode(session._compositor_runtime / 'gamescope-127')) < 108
        assert 'DISPLAY' not in env and env['XAUTHORITY'] == str(session.authority)
        assert 'OBS_VKCAPTURE' not in env and 'OBS_VKCAPTURE_NAME' not in env
        assert env['GAMESCOPE_SCRIPT_PATH'].endswith('/usr/share/gamescope/scripts')
    finally:
        server.close()
        session.close()


def test_metadata_does_not_adopt_an_unrelated_same_uid_process(session):
    value = {'pid': os.getpid(), 'start': _process_start(os.getpid()), 'nonce': session._nonce}
    session._write('unrelated.json', value)
    session._compositor = SimpleNamespace(pid=1)
    with pytest.raises(RuntimeError, match='身份无法核验'):
        session._metadata('unrelated.json')
    assert not session._extras


def test_close_only_terminates_owned_renderer_children(session):
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(20)'], start_new_session=True)
    try:
        renderer = session._spawn([sys.executable, '-c', 'import time;time.sleep(20)'], env=os.environ.copy(), log='renderer.log')
        node = session._spawn([sys.executable, '-c', 'import time;time.sleep(20)'], env=os.environ.copy(), log='node.log')
        session._compositor, session._driver = renderer, node
        session.authority.touch(mode=0o600)
        session.cancel()
        node.wait(timeout=3)
        assert renderer.poll() is None and unrelated.poll() is None
        session.close()
        assert renderer.poll() is not None and unrelated.poll() is None
        assert not session.authority.exists() and not session.status()['ready']
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=3)


def test_xwayland_helper_preserves_argv_and_adds_private_auth_without_logging_cookie(tmp_path, monkeypatch):
    file = Path(__file__).parents[2] / 'tools/gamescope_xwayland.py'
    spec = importlib.util.spec_from_file_location('gamescope_helper', file)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    tmp_path.chmod(0o700)
    (tmp_path / 'authority').touch(mode=0o600)
    monkeypatch.setenv('DFY_GAMESCOPE_NONCE', 'fixture')
    calls = []
    monkeypatch.setattr(helper.subprocess, 'run', lambda argv, **kw: calls.append((argv, kw)))
    def execv(file, argv):
        calls.append((file, argv))
        raise SystemExit(17)
    monkeypatch.setattr(helper.os, 'execv', execv)
    original = [':199', '-listenfd', '7', '-displayfd', '8', '-rootless']
    with pytest.raises(SystemExit) as stopped:
        helper.xwayland(tmp_path, original)
    assert stopped.value.code == 17
    assert calls[1] == ('/usr/bin/Xwayland', ['/usr/bin/Xwayland', *original, '-auth', str(tmp_path / 'authority'), '-nolisten', 'tcp'])
    metadata = json.loads((tmp_path / 'xwayland.json').read_text())
    assert metadata['display'] == ':199' and metadata['pid'] == os.getpid()
    assert 'cookie' not in metadata and len(calls[0][1]['input'].split()[-1]) == 32
    with pytest.raises(RuntimeError):
        helper.xwayland(tmp_path, [':0', ':199'])


def test_failed_renderer_shutdown_keeps_its_endpoints_for_inspection(session):
    marker = session.state_dir / 'renderer-endpoint'
    marker.write_text('owned marker')
    info = marker.stat()
    session._endpoints = {marker: (info.st_dev, info.st_ino)}
    fake = SimpleNamespace(pid=os.getpid(), poll=lambda: None, stdin=None, stdout=None)
    session._compositor = fake
    session._owned.append((fake, 'forged-start'))
    with pytest.raises(RuntimeError, match='未能全部安全关闭'):
        session.close()
    assert marker.exists()
    assert json.loads((session.state_dir / 'closed.json').read_text())['closed'] is False


def test_live_extra_after_kill_cannot_be_reported_as_closed(session, monkeypatch):
    marker = session.state_dir / 'renderer-endpoint'
    marker.write_text('owned marker')
    info = marker.stat()
    session._endpoints = {marker: (info.st_dev, info.st_ino)}
    session._extras = {'xwayland': {'pid': 999999, 'start': '77'}}
    monkeypatch.setattr('utils.gamescope_session._process_start', lambda pid: '77' if pid == 999999 else None)
    monkeypatch.setattr('utils.gamescope_session.os.kill', lambda *_: None)
    with pytest.raises(RuntimeError, match='未能全部安全关闭'):
        session.close()
    assert marker.exists()
    assert json.loads((session.state_dir / 'closed.json').read_text())['closed'] is False


def test_focus_helper_rejects_host_environment_before_loading_x11(tmp_path, monkeypatch):
    import ctypes
    file = Path(__file__).parents[2] / 'tools/gamescope_xwayland.py'
    spec = importlib.util.spec_from_file_location('gamescope_focus_helper', file)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    tmp_path.chmod(0o700)
    auth = tmp_path / 'authority'
    auth.touch(mode=0o600)
    config = tmp_path / 'session.json'
    config.write_text(json.dumps({'app_id': 4348910, 'mode': 'gamescope', 'display': ':199', 'state_dir': str(tmp_path), 'authority': str(auth)}))
    config.chmod(0o600)
    monkeypatch.setenv('DISPLAY', ':0')
    monkeypatch.setenv('XAUTHORITY', str(auth))
    monkeypatch.setattr(ctypes, 'CDLL', lambda *_: pytest.fail('must not load X11 for the host environment'))
    with pytest.raises(RuntimeError, match='已认证的隔离'):
        helper.focus(config, '123')


def test_metadata_is_invisible_until_complete_and_never_overwrites(tmp_path, monkeypatch):
    file = Path(__file__).parents[2] / 'tools/gamescope_xwayland.py'
    spec = importlib.util.spec_from_file_location('gamescope_atomic_helper', file)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.setenv('DFY_GAMESCOPE_NONCE', 'fixture')
    target = tmp_path / 'xwayland.json'
    original_dump = helper.json.dump
    def staged_dump(value, stream):
        encoded = json.dumps(value)
        stream.write(encoded[:8])
        stream.flush()
        assert not target.exists(), 'readers must not see partial metadata'
        stream.write(encoded[8:])
    monkeypatch.setattr(helper.json, 'dump', staged_dump)
    helper.metadata(tmp_path, target.name, display=':199')
    saved = target.read_bytes()
    assert json.loads(saved)['display'] == ':199'
    assert target.stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(helper.json, 'dump', original_dump)
    with pytest.raises(FileExistsError):
        helper.metadata(tmp_path, target.name, display=':200')
    assert target.read_bytes() == saved
    def failed_dump(_value, stream):
        stream.write('{')
        raise OSError('simulated write failure')
    monkeypatch.setattr(helper.json, 'dump', failed_dump)
    with pytest.raises(OSError, match='simulated write failure'):
        helper.metadata(tmp_path, 'bootstrap.json')
    assert list(tmp_path.iterdir()) == [target]


def test_eis_metadata_mints_exact_runtime_endpoint_and_rejects_ambiguity(session, tmp_path):
    runtime = tmp_path / 'short-runtime'
    runtime.mkdir(mode=0o700)
    session._compositor_runtime = runtime
    first, second = socket.socket(socket.AF_UNIX), socket.socket(socket.AF_UNIX)
    try:
        first.bind(str(runtime / 'gamescope-27-ei'))
        value = session._input_metadata()
        assert value['ei_runtime'] == str(runtime)
        assert value['ei_socket'] == str(runtime / 'gamescope-27-ei')
        assert value['ei_socket_ino'] == (runtime / 'gamescope-27-ei').stat().st_ino
        second.bind(str(runtime / 'gamescope-28-ei'))
        with pytest.raises(RuntimeError, match='唯一'):
            session._input_metadata()
    finally:
        first.close()
        second.close()


def test_gamescope_launch_keeps_native_cursor_visible_for_ten_minutes(session, monkeypatch):
    calls = []
    monkeypatch.setattr('utils.gamescope_session.shutil.which', lambda name: '/installed/' + name)
    monkeypatch.setattr(session, '_parent_environment', lambda: {})
    def spawn(arguments, **_kwargs):
        calls.append(arguments)
        raise RuntimeError('fixture stops before any GUI process')
    monkeypatch.setattr(session, '_spawn', spawn)
    with pytest.raises(RuntimeError, match='fixture stops'):
        session.start()
    assert len(calls) == 1
    assert calls[0][calls[0].index('-C') + 1] == '600000'
    assert '--force-grab-cursor' not in calls[0]


@pytest.fixture
def capture(session):
    prefix = session._capture_prefix
    prefix.mkdir(mode=0o700)
    marker = prefix / 'READY.json'
    marker.write_text('{"enabled":true}')
    marker.chmod(0o600)
    library = prefix / 'lib/libVkLayer_obs_vkcapture.so'
    library.parent.mkdir()
    library.write_bytes(b'fixture only, never loaded')
    library.chmod(0o644)
    manifest = prefix / 'share/vulkan/implicit_layer.d/obs_vkcapture_64.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'layer': {'name': 'VK_LAYER_OBS_vkcapture_64', 'library_path': str(library), 'enable_environment': {'OBS_VKCAPTURE': '1'}}}))
    manifest.chmod(0o644)
    return prefix, marker, manifest, library


def test_capture_is_disabled_without_explicit_private_enabled_marker(session):
    original = {'VK_ADD_IMPLICIT_LAYER_PATH': '/caller/path'}
    assert session._capture_environment(original.copy()) == original
    session._capture_prefix.mkdir(mode=0o700)
    marker = session._capture_prefix / 'READY.json'
    marker.write_text('{"enabled":false}')
    marker.chmod(0o600)
    assert session._capture_environment(original.copy()) == original


@pytest.mark.parametrize('override', [False, True])
def test_capture_environment_preserves_paths_and_only_hooks_original_game(session, capture, monkeypatch, override):
    prefix, _, manifest, _ = capture
    for name in ('OBS_VKCAPTURE', 'OBS_VKCAPTURE_NAME', 'VK_ADD_IMPLICIT_LAYER_PATH', 'VK_IMPLICIT_LAYER_PATH'):
        monkeypatch.delenv(name, raising=False)
    key = 'VK_IMPLICIT_LAYER_PATH' if override else 'VK_ADD_IMPLICIT_LAYER_PATH'
    original = {key: '/caller/path', 'XDG_RUNTIME_DIR': '/private/gamescope-runtime'}
    result = session._capture_environment(original.copy())
    assert result[key].split(os.pathsep) == [str(manifest.parent), '/caller/path']
    assert result['OBS_VKCAPTURE'] == '1' and result['OBS_VKCAPTURE_NAME'] == 'DFY-ProbablyStolen'
    assert result['XDG_RUNTIME_DIR'] == original['XDG_RUNTIME_DIR']
    assert original == {key: '/caller/path', 'XDG_RUNTIME_DIR': '/private/gamescope-runtime'}
    monkeypatch.setenv(key, '/caller/path')
    monkeypatch.setenv('LD_LIBRARY_PATH', '/original-steam-runtime')
    monkeypatch.setenv('SteamAppId', '4348910')
    session.display = ':199'
    game = session.environment(driver=False)
    assert game['LD_LIBRARY_PATH'] == '/original-steam-runtime' and game['SteamAppId'] == '4348910'
    assert game['OBS_VKCAPTURE'] == '1' and game['OBS_VKCAPTURE_NAME'] == 'DFY-ProbablyStolen'
    assert game[key].split(os.pathsep) == [str(manifest.parent), '/caller/path']
    for env in (session.environment(), os.environ):
        assert 'OBS_VKCAPTURE' not in env and 'OBS_VKCAPTURE_NAME' not in env
        assert str(prefix) not in env.get(key, '')


def test_capture_refuses_a_manifest_that_loads_a_different_library(session, capture):
    _, _, manifest, _ = capture
    value = json.loads(manifest.read_text())
    value['layer']['library_path'] = '/some/other/program.so'
    manifest.write_text(json.dumps(value))
    with pytest.raises((ValueError, RuntimeError), match='路径'):
        session._capture_environment({})


def test_capture_marker_must_be_private_and_vendor_files_cannot_be_writable_by_others(session, capture):
    _, marker, manifest, _ = capture
    marker.chmod(0o644)
    with pytest.raises((ValueError, RuntimeError)):
        session._capture_environment({})
    marker.chmod(0o600)
    manifest.chmod(0o666)
    with pytest.raises((ValueError, RuntimeError)):
        session._capture_environment({})
