# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 maplebirchleaf
"""GPU-backed child X11 session; keeps the existing bounded SDK protocol and stop path."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

from project_paths import ROOT
from utils.isolated_game_session import APP_ID, IsolatedGameSession, _private, _process_start


class GamescopeSession(IsolatedGameSession):
    def __init__(self, *, sdk_root, state_dir=None, width=960, height=540, gamescope_root=None):
        super().__init__(sdk_root=sdk_root, state_dir=state_dir, width=width, height=height)
        self.gamescope_root = Path(gamescope_root or Path.home() / '.local/lib/dafeiyu-toolchains/gamescope')
        self._capture_prefix = Path.home() / '.local/lib/dafeiyu-toolchains/obs-vkcapture'
        self._nonce = secrets.token_hex(16)
        self._extras = {}
        self._endpoints = {}
        self._compositor = None
        self._compositor_runtime = None
        self.window_title = 'Probably Stolen'

    def environment(self, *, driver=True):
        env = super().environment(driver=driver)
        if driver:
            env['LD_LIBRARY_PATH'] = str(self.gamescope_root / 'usr/lib/x86_64-linux-gnu')
            preload = re.split(r'[:\s]+', env.get('LD_PRELOAD', ''))
            env['LD_PRELOAD'] = ':'.join(item for item in preload if item and Path(item).name != 'gameoverlayrenderer.so')
        else:
            # Remove only the Xephyr adapter's injection; keep explicit caller choices.
            if 'PROTON_USE_WINED3D' in os.environ:
                env['PROTON_USE_WINED3D'] = os.environ['PROTON_USE_WINED3D']
            else:
                env.pop('PROTON_USE_WINED3D', None)
            # Capture the game's DXVK swapchain, not gamescope's direct Wayland DMA-BUF output.
            env = self._capture_environment(env)
        return env

    def _capture_environment(self, env):
        prefix = self._capture_prefix
        marker = prefix / 'READY.json'
        try:
            marker.lstat()
        except FileNotFoundError:
            return env  # Building/installing the optional client alone never enables capture.
        if not prefix.is_absolute():
            raise ValueError('捕获客户端目录必须为绝对路径。')
        _private(prefix, directory=True)
        _private(marker)
        if marker.stat().st_size > 4096:
            raise ValueError('捕获启用标记过大。')
        enabled = json.loads(marker.read_text())
        if not isinstance(enabled, dict) or enabled.get('enabled') is not True:
            return env
        manifest = prefix / 'share/vulkan/implicit_layer.d/obs_vkcapture_64.json'
        library = prefix / 'lib/libVkLayer_obs_vkcapture.so'
        for path in (manifest, library):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                    or not path.resolve().is_relative_to(prefix.resolve())):
                raise ValueError('捕获客户端文件权限或路径无效。')
        if manifest.stat().st_size > 16384:
            raise ValueError('捕获层manifest过大。')
        value = json.loads(manifest.read_text())
        layer = value.get('layer') if isinstance(value, dict) else None
        if (not isinstance(layer, dict) or layer.get('name') != 'VK_LAYER_OBS_vkcapture_64'
                or layer.get('library_path') != str(library)
                or layer.get('enable_environment') != {'OBS_VKCAPTURE': '1'}):
            raise ValueError('捕获层名称或本地库路径不匹配。')
        key = 'VK_IMPLICIT_LAYER_PATH' if 'VK_IMPLICIT_LAYER_PATH' in env else 'VK_ADD_IMPLICIT_LAYER_PATH'
        paths = [str(manifest.parent), *filter(None, env.get(key, '').split(os.pathsep))]
        env[key] = os.pathsep.join(dict.fromkeys(paths))
        env.update(OBS_VKCAPTURE='1', OBS_VKCAPTURE_NAME='DFY-ProbablyStolen')
        return env

    def _parent_environment(self):
        env = os.environ.copy()
        runtime, display = env.get('XDG_RUNTIME_DIR'), env.get('WAYLAND_DISPLAY')
        if not runtime or not display:
            raise RuntimeError('需要已运行的Wayland桌面；不会回退主X11显示。')
        socket = Path(display) if Path(display).is_absolute() else Path(runtime) / display
        info = socket.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError('Wayland宿主socket身份无法核验。')
        prefix = self.gamescope_root
        required = [prefix / 'usr/games/gamescope', prefix / 'usr/share/gamescope/scripts',
                    prefix / 'usr/lib/x86_64-linux-gnu/libwlroots-0.18.so']
        if not prefix.is_absolute() or not all(item.exists() for item in required):
            raise RuntimeError('缺少已核验的用户级gamescope运行时；不会自动下载或安装。')
        child_runtime = self.state_dir / 'gs'
        if len(os.fsencode(child_runtime / 'gamescope-127')) >= 108:
            child_runtime = Path(tempfile.mkdtemp(prefix='dfy-gs-'))
        else:
            child_runtime.mkdir(mode=0o700)
        self._compositor_runtime = child_runtime
        env.pop('DISPLAY', None)
        env.pop('WAYLAND_SOCKET', None)
        env.pop('GAMESCOPE_WAYLAND_DISPLAY', None)
        env.update(WAYLAND_DISPLAY=str(socket), XDG_RUNTIME_DIR=str(child_runtime),
                   XAUTHORITY=str(self.authority), WLR_XWAYLAND=str(ROOT / 'tools/gamescope_xwayland.py'),
                   DFY_GAMESCOPE_STATE=str(self.state_dir), DFY_GAMESCOPE_NONCE=self._nonce,
                   GAMESCOPE_SCRIPT_PATH=str(prefix / 'usr/share/gamescope/scripts'),
                   LD_LIBRARY_PATH=str(prefix / 'usr/lib/x86_64-linux-gnu'),
                   PATH=str(prefix / 'usr/games') + os.pathsep + env.get('PATH', ''))
        preload = re.split(r'[:\s]+', env.get('LD_PRELOAD', ''))
        env['LD_PRELOAD'] = ':'.join(item for item in preload if item and Path(item).name != 'gameoverlayrenderer.so')
        return env

    def _is_child(self, pid):
        ancestor = self._compositor.pid if self._compositor else None
        identity = next((identity for child, identity in self._owned if child is self._compositor), None)
        if not ancestor or ancestor <= 1 or not identity or _process_start(ancestor) != identity:
            return False
        try:
            if os.getsid(pid) == ancestor and os.getpgid(pid) == ancestor:
                return True  # wlroots double-forks Xwayland; the owned session/group survives reparenting.
        except ProcessLookupError:
            return False
        for _ in range(64):
            if not ancestor or pid <= 1 or pid == ancestor:
                return False
            try:
                fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
                parent = int(fields[1])
            except (OSError, ValueError):
                return False
            if parent == ancestor:
                return True
            pid = parent
        return False

    def _metadata(self, name):
        path = self.state_dir / name
        _private(path)
        if path.stat().st_size > 4096:
            raise RuntimeError('隔离进程元数据过大。')
        value = json.loads(path.read_text())
        pid = value.get('pid')
        if value.get('nonce') != self._nonce or type(pid) is not int or pid <= 1 or _process_start(pid) != value.get('start') or not self._is_child(pid):
            raise RuntimeError('隔离进程身份无法核验。')
        return value

    def _wait_children(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self._stopped.is_set() and self._compositor.poll() is None:
            if all((self.state_dir / name).exists() for name in ('xwayland.json', 'bootstrap.json')):
                server, bootstrap = self._metadata('xwayland.json'), self._metadata('bootstrap.json')
                if not re.fullmatch(r':\d+', server.get('display', '')) or bootstrap.get('display') != server['display'] or bootstrap.get('authority') != str(self.authority):
                    raise RuntimeError('隔离Xwayland显示或认证不匹配。')
                self.display = server['display']
                self._extras = {'xwayland': server, 'bootstrap': bootstrap}
                return
            time.sleep(.05)
        raise RuntimeError('隔离gamescope未就绪；未尝试主桌面。')

    def _display_identity(self):
        if not self.display or not self._compositor:
            return False
        number = self.display[1:]
        lock, socket = Path(f'/tmp/.X{number}-lock'), Path(f'/tmp/.X11-unix/X{number}')
        try:
            info, socket_info = lock.lstat(), socket.lstat()
            value = lock.read_bytes()
            return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_ISSOCK(socket_info.st_mode) and socket_info.st_uid == os.getuid()
                    and re.fullmatch(rb'\s*\d+[\s\x00]*', value) is not None
                    and int(value.rstrip(b'\x00\n ')) == self._compositor.pid)
        except (OSError, ValueError):
            return False

    def start(self):
        with self._lifecycle:
            if self._stopped.is_set() or self._owned:
                raise RuntimeError('会话只能启动一次；停止后请创建新会话。')
            try:
                programs = {name: shutil.which(name) for name in ('xauth', 'xdpyinfo', 'node', 'Xwayland')}
                if not all(programs.values()):
                    raise RuntimeError('缺少Xwayland/xauth/xdpyinfo/Node；不会自动安装。')
                env = self._parent_environment()
                self.authority.touch(mode=0o600)
                (self.state_dir / 'runtime').mkdir(mode=0o700)
                self._compositor = self._spawn([str(self.gamescope_root / 'usr/games/gamescope'), '--backend', 'wayland',
                    '-w', str(self.width), '-h', str(self.height), '-W', str(self.width), '-H', str(self.height),
                    '-r', '30', '-C', '600000', '--xwayland-count', '1', '--', sys.executable,
                    str(ROOT / 'tools/gamescope_xwayland.py'), 'bootstrap'], env=env, log='gamescope.log')
                self._wait_children()
                if not self._display_identity():
                    raise RuntimeError('隔离显示锁与compositor身份不匹配。')
                self._record_endpoints()
                check = subprocess.run([programs['xdpyinfo'], '-display', self.display], env=self.environment(),
                                       capture_output=True, text=True, timeout=3)
                if check.returncode or not re.search(rf'dimensions:\s+{self.width}x{self.height} pixels', check.stdout):
                    raise RuntimeError('隔离显示认证或尺寸不匹配。')
                empty_auth = self.state_dir / 'unauthorized'
                empty_auth.touch(mode=0o600)
                try:
                    denied = subprocess.run([programs['xdpyinfo'], '-display', self.display],
                        env={**self.environment(), 'XAUTHORITY': str(empty_auth)}, capture_output=True, timeout=3)
                    if denied.returncode == 0:
                        raise RuntimeError('隔离Xwayland未拒绝空认证。')
                finally:
                    empty_auth.unlink(missing_ok=True)
                config = {**self._input_metadata(), 'mode': 'gamescope', 'app_id': APP_ID, 'display': self.display,
                          'authority': str(self.authority), 'state_dir': str(self.state_dir),
                          'sdk_root': str(self.sdk_root), 'width': self.width, 'height': self.height,
                          'compositor_pid': self._compositor.pid, 'compositor_start': _process_start(self._compositor.pid),
                          'xwayland_pid': self._extras['xwayland']['pid'], 'xwayland_start': self._extras['xwayland']['start']}
                self._write('session.json', config)
                self._driver = self._spawn([programs['node'], str(ROOT / 'tools/game_cursor.mjs'),
                    str(self.state_dir / 'session.json')], env=self.environment(), log='cursor.log', protocol=True)
                self.ready = self._reply(0, 10)
                if not self.ready.get('session_ready'):
                    raise RuntimeError('隔离SDK未完成显示握手。')
                return self
            except BaseException as startup_error:
                try:
                    self.close()
                except RuntimeError as cleanup_error:
                    raise cleanup_error from startup_error
                raise

    def _input_metadata(self):
        # This directory was created for this compositor. Discover its exact EIS
        # endpoint once; actions never guess a display name or use a host default.
        candidates = [path for path in self._compositor_runtime.iterdir()
                      if re.fullmatch(r'gamescope-\d+-ei', path.name) and stat.S_ISSOCK(path.lstat().st_mode)]
        if len(candidates) != 1:
            raise RuntimeError('隔离gamescope缺少唯一的原生EIS输入端点。')
        endpoint = candidates[0]
        info = endpoint.lstat()
        if info.st_uid != os.getuid():
            raise RuntimeError('隔离EIS端点所属用户不匹配。')
        return {'ei_runtime': str(self._compositor_runtime), 'ei_socket': str(endpoint),
                'ei_socket_dev': info.st_dev, 'ei_socket_ino': info.st_ino}

    def _record_endpoints(self):
        paths = [Path(f'/tmp/.X{self.display[1:]}-lock'), Path(f'/tmp/.X11-unix/X{self.display[1:]}')]
        paths += list(self._compositor_runtime.iterdir())
        self._endpoints = {path: (path.lstat().st_dev, path.lstat().st_ino) for path in paths
                           if stat.S_ISREG(path.lstat().st_mode) or stat.S_ISSOCK(path.lstat().st_mode)}

    def status(self):
        children = [{'role': 'compositor' if child is self._compositor else 'node', 'pid': child.pid,
                     'returncode': child.poll(), 'running': child.poll() is None and _process_start(child.pid) == identity}
                    for child, identity in self._owned]
        for role, child in self._extras.items():
            children.append({'role': role, 'pid': child['pid'], 'returncode': None,
                             'running': _process_start(child['pid']) == child['start']})
        return {'app_id': APP_ID, 'backend': 'gamescope', 'display': self.display, 'window_title': self.window_title,
                'width': self.width, 'height': self.height, 'closed': self._stopped.is_set(),
                'degraded': self._input_revoked.is_set() and not self._stopped.is_set(),
                'ready': bool(self.ready) and not self._stopped.is_set() and len(children) == 4
                         and all(item['running'] for item in children) and self._display_identity(),
                'cursor_visibility_verified': False, 'children': children}

    def close(self):
        self.cancel()
        with self._lifecycle:
            errors = []
            try:
                super().close()
            except (OSError, RuntimeError) as error:
                errors.append(error)
            # These are individually identified children of our compositor, never Steam/game processes.
            for child in self._extras.values():
                pid, identity = child['pid'], child['start']
                try:
                    if _process_start(pid) == identity:
                        os.kill(pid, signal.SIGTERM)
                        deadline = time.monotonic() + 1
                        while _process_start(pid) == identity and time.monotonic() < deadline:
                            time.sleep(.02)
                        if _process_start(pid) == identity:
                            os.kill(pid, signal.SIGKILL)
                            deadline = time.monotonic() + 1
                            while _process_start(pid) == identity and time.monotonic() < deadline:
                                time.sleep(.02)
                            if _process_start(pid) == identity:
                                raise RuntimeError('已识别的隔离子进程未能停止。')
                except (OSError, RuntimeError) as error:
                    errors.append(error)
            if not errors:
                for path, identity in self._endpoints.items():
                    try:
                        info = path.lstat()
                        if info.st_uid == os.getuid() and (info.st_dev, info.st_ino) == identity:
                            path.unlink()
                    except FileNotFoundError:
                        pass
                    except OSError as error:
                        errors.append(error)
                if self._compositor_runtime:
                    try:
                        _private(self._compositor_runtime, directory=True)
                        if self._compositor and self._compositor.poll() is None:
                            raise RuntimeError('compositor仍运行，保留其私有目录。')
                        shutil.rmtree(self._compositor_runtime)
                    except FileNotFoundError:
                        pass
                    except OSError as error:
                        errors.append(error)
            self._write('closed.json', {'app_id': APP_ID, 'closed': not errors})
            if errors:
                raise RuntimeError('隔离gamescope未能全部安全关闭。') from errors[0]
