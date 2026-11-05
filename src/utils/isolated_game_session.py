# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 maplebirchleaf
"""One private Xephyr display and existing Cua Driver; never starts Steam or an Agent."""
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time

from project_paths import ROOT

APP_ID = 4348910
SDK_VERSION = '0.28.0'
TWM_CONFIG = 'NoTitle\nBorderWidth 0\nRandomPlacement\nNoGrabServer\nNoDefaults\n'


def _private(path, directory=False):
    info = path.lstat()
    correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not correct_type or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('隔离状态须为当前用户的0700目录和0600普通文件。')


def _process_start(pid):
    try:
        folder = Path(f'/proc/{pid}')
        if folder.stat().st_uid != os.getuid():
            return None
        fields = (folder / 'stat').read_text().rsplit(')', 1)[1].split()
        return None if fields[0] in ('Z', 'X') else fields[19]
    except FileNotFoundError:
        return None


def _window_manager():
    installed = shutil.which('twm')
    if installed:
        return installed
    local = Path.home() / '.local/lib/dafeiyu-toolchains/twm/usr/bin/twm'
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    raise RuntimeError('缺少已安装的twm窗口管理器；不会自动安装。')


class IsolatedGameSession:
    """Single-use context: start, environment, request, close. A stop cannot be resumed."""
    app_id = APP_ID

    def __init__(self, *, sdk_root, state_dir=None, width=960, height=540):
        if any(type(value) is not int or not 64 <= value <= 4096 for value in (width, height)):
            raise ValueError('隔离分辨率须为64至4096的整数。')
        self.sdk_root = Path(sdk_root)
        if not self.sdk_root.is_absolute():
            raise ValueError('SDK目录须为显式绝对路径。')
        package = json.loads((self.sdk_root / 'package.json').read_text())
        if package.get('name') != '@trycua/cua-driver' or package.get('version') != SDK_VERSION:
            raise ValueError('需要已安装的Cua Driver 0.28.0，不会自动下载。')
        self.sdk_root = self.sdk_root.resolve()
        if not (self.sdk_root / 'dist/index.js').is_file():
            raise ValueError('已安装SDK入口缺失。')
        self.state_dir = Path(state_dir) if state_dir else Path(tempfile.mkdtemp(prefix='dfy-game-4348910-'))
        if not self.state_dir.is_absolute():
            raise ValueError('隔离状态目录须为绝对路径。')
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(self.state_dir, directory=True)
        self.state_dir = self.state_dir.resolve()
        if any(self.state_dir.iterdir()):
            raise ValueError('请使用全新空目录；不接管原隔离会话。')
        self.width, self.height = width, height
        self.window_title = f'DFY Game {APP_ID} - {secrets.token_hex(8)}'
        self.authority = self.state_dir / 'authority'
        self.display = None
        self.ready = None
        self._owned = []
        self._wm = None
        self._driver = None
        self._buffer = b''
        self._sequence = 0
        self._stopped = threading.Event()
        self._input_revoked = threading.Event()
        self._lifecycle = threading.RLock()
        self._io = threading.Lock()

    def _write(self, name, value):
        with os.fdopen(os.open(self.state_dir / name, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600), 'w') as target:
            json.dump(value, target, ensure_ascii=False)

    def environment(self, *, driver=True):
        """Game keeps Steam/audio IPC; only the input driver gets the sealed bus/runtime."""
        if not self.display or self._stopped.is_set():
            raise RuntimeError('隔离会话未启动或已经停止。')
        env = os.environ.copy()
        for key in ('WAYLAND_DISPLAY', 'WAYLAND_SOCKET'):
            env.pop(key, None)
        env.update(DISPLAY=self.display, XAUTHORITY=str(self.authority), XDG_SESSION_TYPE='x11',
                   GDK_BACKEND='x11', QT_QPA_PLATFORM='xcb', SDL_VIDEODRIVER='x11')
        if driver:
            for key in ('AT_SPI_BUS_ADDRESS', 'XDG_CURRENT_DESKTOP', 'DESKTOP_SESSION', 'NODE_USE_ENV_PROXY'):
                env.pop(key, None)
            env.update(CUA_DRIVER_RS_ENABLE_WAYLAND='0', NO_AT_BRIDGE='1',
                       DBUS_SESSION_BUS_ADDRESS=f'unix:path={self.state_dir}/no-bus',
                       XDG_RUNTIME_DIR=str(self.state_dir / 'runtime'))
            # SDK 0.28.0 defaults to 300s idle; retain explicit caller choices for this private driver.
            # https://github.com/trycua/cua/blob/cua-driver-rs-v0.28.0/libs/cua-driver/rust/crates/cua-driver-sdk/src/runtime.rs#L478-L524
            env.setdefault('CUA_DRIVER_RS_SESSION_IDLE_TTL_SECS', '7200')
        else:
            # Xephyr has no DRI3 on this host. Keep Unity's D3D11 API and use
            # Proton's supported OpenGL translation instead of forcing an API
            # whose shaders were not built into the Windows game.
            env['PROTON_USE_WINED3D'] = '1'
            # Keep Steam's account/runtime context, without injecting its host
            # overlay into this nested OpenGL display or its helper processes.
            preload = re.split(r'[:\s]+', env.get('LD_PRELOAD', ''))
            env['LD_PRELOAD'] = ':'.join(item for item in preload if item and Path(item).name != 'gameoverlayrenderer.so')
        return env

    def _spawn(self, arguments, *, env, log, protocol=False):
        if self._stopped.is_set():
            raise RuntimeError('隔离会话已停止。')
        descriptor = os.open(self.state_dir / log, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'wb') as output:
            child = subprocess.Popen(arguments, env=env, stdin=subprocess.PIPE if protocol else subprocess.DEVNULL,
                stdout=subprocess.PIPE if protocol else output, stderr=output, bufsize=0, start_new_session=True)
        self._owned.append((child, _process_start(child.pid)))
        return child

    def start(self):
        with self._lifecycle:
            if self._stopped.is_set() or self._owned:
                raise RuntimeError('会话只能启动一次；停止后请创建新会话。')
            try:
                programs = {name: shutil.which(name) for name in ('Xephyr', 'xauth', 'xdpyinfo', 'xwininfo', 'node')}
                if not all(programs.values()):
                    raise RuntimeError('缺少Xephyr/xauth/xdpyinfo/xwininfo/Node；不会自动安装。')
                programs['twm'] = _window_manager()
                number = next((n for n in range(91, 291) if not Path(f'/tmp/.X{n}-lock').exists()
                               and not Path(f'/tmp/.X11-unix/X{n}').exists()), None)
                if number is None:
                    raise RuntimeError('没有可用的隔离显示编号。')
                self.display = f':{number}'
                self.authority.touch(mode=0o600)
                subprocess.run([programs['xauth'], '-q', '-f', str(self.authority)],
                    input=f'add {self.display} . {secrets.token_hex(16)}\n'.encode(),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=3)
                _private(self.authority)
                (self.state_dir / 'runtime').mkdir(mode=0o700)
                xephyr = self._spawn([programs['Xephyr'], self.display, '-auth', str(self.authority),
                    '-sw-cursor', '-no-host-grab', '-nolisten', 'tcp', '-noreset',
                    '-screen', f'{self.width}x{self.height}', '-title', self.window_title],
                    env=os.environ.copy(), log='xephyr.log')
                self._wait_display(xephyr, number, programs['xdpyinfo'])
                twmrc = self.state_dir / 'twmrc'
                with os.fdopen(os.open(twmrc, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), 'w') as target:
                    target.write(TWM_CONFIG)
                wm_env = {**self.environment(), 'LC_ALL': 'C'}
                self._wm = self._spawn([programs['twm'], '-display', self.display, '-s', '-f', str(twmrc)],
                                       env=wm_env, log='twm.log')
                self._wait_window_manager(self._wm, programs['xwininfo'])
                config = {'app_id': APP_ID, 'display': self.display, 'authority': str(self.authority),
                          'state_dir': str(self.state_dir), 'sdk_root': str(self.sdk_root),
                          'width': self.width, 'height': self.height,
                          'xephyr_pid': xephyr.pid, 'xephyr_start': _process_start(xephyr.pid),
                          'wm_pid': self._wm.pid, 'wm_start': _process_start(self._wm.pid)}
                self._write('session.json', config)
                self._driver = self._spawn([programs['node'], str(ROOT / 'tools/game_cursor.mjs'),
                    str(self.state_dir / 'session.json')], env=self.environment(), log='cursor.log', protocol=True)
                self.ready = self._reply(0, 10)
                return self
            except BaseException:
                self.close()
                raise

    def _wait_display(self, child, number, program):
        deadline = time.monotonic() + 5
        while not self._stopped.is_set() and child.poll() is None and time.monotonic() < deadline:
            check = subprocess.run([program, '-display', self.display], env=self.environment(),
                                   capture_output=True, text=True, timeout=1)
            if check.returncode == 0:
                if int(Path(f'/tmp/.X{number}-lock').read_text().strip()) != child.pid:
                    raise RuntimeError('隔离显示锁不属于本次进程。')
                if not re.search(rf'dimensions:\s+{self.width}x{self.height} pixels', check.stdout):
                    raise RuntimeError('隔离显示尺寸不匹配。')
                return
            time.sleep(.05)
        raise RuntimeError('隔离显示未就绪；未尝试主桌面。')

    def _wait_window_manager(self, child, program):
        deadline = time.monotonic() + 3
        while not self._stopped.is_set() and child.poll() is None and time.monotonic() < deadline:
            check = subprocess.run([program, '-display', self.display, '-root', '-events'],
                env={**self.environment(), 'LC_ALL': 'C'}, capture_output=True, text=True, timeout=1)
            if check.returncode == 0 and 'SubstructureRedirect' in check.stdout:
                return
            time.sleep(.05)
        raise RuntimeError('隔离窗口管理器未就绪；未启动输入驱动。')

    def _reply(self, expected_id, timeout):
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(self._driver.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline and not self._stopped.is_set():
                if b'\n' not in self._buffer:
                    if not selector.select(max(0, deadline - time.monotonic())):
                        break
                    chunk = os.read(self._driver.stdout.fileno(), 65536)
                    if not chunk:
                        raise RuntimeError('隔离驱动已退出。')
                    self._buffer += chunk
                    if len(self._buffer) > 65536:
                        raise RuntimeError('隔离驱动响应过大。')
                    continue
                line, self._buffer = self._buffer.split(b'\n', 1)
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    raise RuntimeError('隔离驱动返回无效JSON。') from None
                if not isinstance(value, dict):
                    raise RuntimeError('隔离驱动响应格式无效。')
                if value.get('id') != expected_id or value.get('ok') is not True:
                    raise RuntimeError(value.get('error', '隔离驱动协议错误。'))
                result = value.get('result')
                if not isinstance(result, dict):
                    raise RuntimeError('隔离驱动结果格式无效。')
                if result.get('image_path'):
                    image = Path(result['image_path'])
                    if not image.is_absolute() or image.is_symlink() or not image.resolve().is_relative_to(self.state_dir):
                        raise RuntimeError('隔离截图路径无效。')
                return result
        raise TimeoutError('隔离动作超时或已取消；不会重试旧动作。')

    def request(self, op, **parameters):
        if op == 'release':
            self.close()
            return {'released': True, 'session_closed': True}
        if op not in ('observe', 'move', 'click', 'right_click', 'drag'):
            raise ValueError('仅支持observe/move/click/right_click/drag/release。')
        if op == 'right_click' and self.status().get('backend') != 'gamescope':
            raise RuntimeError('右键只支持私有Gamescope游戏会话。')
        with self._io:
            if self._stopped.is_set() or self._input_revoked.is_set() or not self.ready:
                raise RuntimeError('隔离会话未就绪或已经停止。')
            self._sequence += 1
            try:
                data = json.dumps({**parameters, 'id': self._sequence, 'op': op}, allow_nan=False).encode() + b'\n'
                if len(data) > 4096:
                    raise ValueError('隔离动作参数过大。')
                self._driver.stdin.write(data)
                return self._reply(self._sequence, 5)
            except BaseException as error:
                try:
                    self._write('driver-error.json', {'operation': op, 'error': type(error).__name__,
                                                     'message': str(error)[:300]})
                finally:
                    self.revoke_input()
                raise

    def status(self):
        """Observe owned process identities; never capture, restart or mutate the display."""
        children = []
        for index, (child, start) in enumerate(self._owned):
            code = child.poll()
            children.append({'pid': child.pid, 'returncode': code,
                             'role': 'node' if child is self._driver else 'wm' if child is self._wm else 'xephyr' if index == 0 else 'owned',
                             'running': bool(start) and code is None and _process_start(child.pid) == start})
        return {'app_id': APP_ID, 'display': self.display, 'window_title': self.window_title,
                'width': self.width, 'height': self.height, 'closed': self._stopped.is_set(),
                'degraded': self._input_revoked.is_set() and not self._stopped.is_set(),
                'ready': bool(self.ready) and not self._stopped.is_set() and len(children) == 3
                         and {child['role'] for child in children} == {'xephyr', 'wm', 'node'}
                         and all(child['running'] for child in children), 'children': children}

    def revoke_input(self):
        """Latch driver input off; capture failure must not close the game's display."""
        self._input_revoked.set()
        self.ready = None
        child = self._driver
        if child is None or child.poll() is not None:
            return True
        start = next((start for owned, start in self._owned if owned is child), None)
        try:
            if not start or _process_start(child.pid) != start or os.getpgid(child.pid) != child.pid:
                return False
            os.killpg(child.pid, signal.SIGTERM)
            return True
        except ProcessLookupError:
            return True
        except OSError:
            return False

    def cancel(self):
        """Explicit stop latches the session before graceful game/display shutdown."""
        self._stopped.set()
        return self.revoke_input()

    def close(self):
        self.cancel()  # Never wait for the request lock before interrupting native input.
        with self._lifecycle:
            errors = []
            for child, start in reversed(self._owned):
                try:
                    if child.poll() is not None:
                        continue
                    current = _process_start(child.pid)
                    if current is None:
                        child.wait(timeout=1)
                        continue
                    if not start or current != start or os.getpgid(child.pid) != child.pid:
                        raise RuntimeError('子进程身份无法核验，拒绝结束其他进程。')
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        if _process_start(child.pid) == start and os.getpgid(child.pid) == child.pid:
                            os.killpg(child.pid, signal.SIGKILL)
                        child.wait(timeout=1)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                    errors.append(error)
            for child, _ in self._owned:
                for stream in (child.stdin, child.stdout):
                    if stream:
                        stream.close()
            self.authority.unlink(missing_ok=True)
            self._write('closed.json', {'app_id': APP_ID, 'closed': not errors})
            if errors:
                raise RuntimeError('隔离进程未能全部安全关闭；未结束身份不符的进程。') from errors[0]

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()
