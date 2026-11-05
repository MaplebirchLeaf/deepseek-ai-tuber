"""A private, bounded control socket around the original Steam launch command."""
# Copyright (C) 2026 maplebirchleaf. SPDX-License-Identifier: GPL-3.0-only
from contextlib import contextmanager
import ctypes
import fcntl
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import threading
import time

from project_paths import ROOT
from utils.isolated_game_session import SDK_VERSION, _process_start
from utils.gamescope_session import GamescopeSession
from utils.game_audio import GameAudioPolicy

APP_ID = 4348910
MAX_REQUEST = 4096
MAX_RESPONSE = 65536
ERRORS = {'invalid_request': '控制请求字段或范围无效。', 'busy': '已有鼠标动作执行中，未排队或重试。',
          'permission_denied': '仅当前用户可以访问隔离游戏控制。',
          'session_unavailable': '真实隔离会话不可用，已停止本次能力。',
          'cancelled': '动作已取消，旧结果未返回。'}
_SUBREAPER_LOCK = threading.Lock()


class ControlError(RuntimeError):
    pass


@contextmanager
def child_subreaper():
    """Process-scoped, only for this dedicated Steam wrapper; restore its old flag."""
    with _SUBREAPER_LOCK:
        libc = ctypes.CDLL(None, use_errno=True)
        old = ctypes.c_int()
        if libc.prctl(37, ctypes.byref(old), 0, 0, 0) != 0 or libc.prctl(36, 1, 0, 0, 0) != 0:
            raise ControlError('无法建立本次游戏后代的Linux归属边界。')
        try:
            yield
        finally:
            if libc.prctl(36, old.value, 0, 0, 0) != 0:
                raise ControlError('无法恢复wrapper的进程回收设置。')


def _process_info(pid):
    """Only kernel identity/ancestry; never read command lines or environments."""
    try:
        folder = Path(f'/proc/{pid}')
        uid = folder.stat().st_uid
        fields = (folder / 'stat').read_text().rsplit(')', 1)[1].split()
        return {'pid': pid, 'start': fields[19], 'uid': uid,
                'parent': int(fields[1]), 'state': fields[0]}
    except (FileNotFoundError, ProcessLookupError):
        return None


def _child_pids(pid):
    result = set()
    try:
        tasks = list(Path(f'/proc/{pid}/task').iterdir())
    except FileNotFoundError:
        return result
    for task in tasks:
        try:
            result.update(int(value) for value in (task / 'children').read_text().split())
        except FileNotFoundError:
            pass
    return result


def _subtree(roots):
    result, pending = {}, [(pid, start, None) for pid, start in roots.items()]
    while pending:
        pid, start, parent = pending.pop()
        if pid in result:
            continue
        info = _process_info(pid)
        if (info is not None and info['uid'] == os.getuid() and info['start'] == start
                and (parent is None or info['parent'] == parent)):
            result[pid] = info
            pending.extend((child, identity, pid) for child, identity in _direct_children(pid).items())
    return result


def _direct_children(pid):
    return {child: info['start'] for child in _child_pids(pid)
            if (info := _process_info(child)) is not None
            and info['parent'] == pid and info['uid'] == os.getuid()}


def _running(pid, start):
    info = _process_info(pid)
    if info is not None:
        return info['start'] == start and info['state'] not in ('Z', 'X')
    return _process_start(pid) == start


def _signal_owned(pid, start, signum):
    # The fd pins this process across the final identity check and signal.
    descriptor = os.pidfd_open(pid)
    try:
        if _process_start(pid) != start:
            raise ControlError('游戏进程身份不匹配，未发送信号。')
        signal.pidfd_send_signal(descriptor, signum)
    finally:
        os.close(descriptor)


def private_directory(value=None, *, create=False):
    path = Path(value) if value is not None else Path.home() / '.local/state/dafeiyu/probably-stolen'
    if not path.is_absolute() or path.is_symlink():
        raise ValueError('控制目录必须是当前用户的绝对路径，不能是符号链接。')
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('控制目录必须由当前用户拥有，权限为0700。')
    if len(os.fsencode(path / 'control.sock')) >= 108:
        raise ValueError('控制目录路径过长，无法使用本机Unix socket。')
    return path


@contextmanager
def instance_lock(directory):
    descriptor = os.open(directory / 'controller.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('实例锁权限无效。')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ControlError('该控制目录已有运行实例。') from None
        yield
    finally:
        os.close(descriptor)


def discover_sdk(explicit=None):
    configured = explicit or os.environ.get('DAFEIYU_CUA_SDK_ROOT')
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise ValueError('SDK目录必须是绝对路径。')
        return path
    modules = ROOT.parent / 'deepseek-harness/node_modules'
    candidates = [modules / '@trycua/cua-driver',
                  *sorted((modules / '.pnpm').glob(f'@trycua+cua-driver@{SDK_VERSION}*/node_modules/@trycua/cua-driver'))]
    for path in candidates:
        if (path / 'package.json').is_file() and (path / 'dist/index.js').is_file():
            return path.resolve()
    raise ValueError('未找到现有Cua Driver，请用--sdk-root或DAFEIYU_CUA_SDK_ROOT指定；不会自动下载。')


def validate_launch(arguments, environment):
    ids = [environment[key] for key in ('SteamAppId', 'SteamGameId') if environment.get(key)]
    if not ids or any(value != str(APP_ID) for value in ids):
        raise ValueError('必须由Steam的4348910游戏上下文启动；不会自行启动Steam。')
    if (not arguments or len(arguments) > 256
            or any(not isinstance(item, str) or '\x00' in item or '%command%' in item for item in arguments)
            or sum(len(os.fsencode(item)) for item in arguments) > 131072):
        raise ValueError('请使用run -- %command%提供完整Steam启动命令。')
    executable = shutil.which(arguments[0])
    if not executable or not Path(executable).is_file():
        raise ValueError('Steam启动命令入口不存在或不可执行。')


def peer_uid(connection):
    return struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def decode_request(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate field')
            result[key] = value
        return result
    result = json.loads(raw, object_pairs_hook=pairs,
                        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))
    if not isinstance(result, dict):
        raise ValueError('object required')
    return result


class GameControl:
    def __init__(self, session, control_dir):
        self.session, self.control_dir = session, control_dir
        self.process = None
        self.process_start = None
        self.stop_reason = None
        self.descendants_tracked = False
        self.game_exit_confirmed = False
        self.game_children, self.excluded_children, self.child_returncodes = {}, {}, {}
        self.children_lock = threading.RLock()
        self.stopped = threading.Event()
        self.input_revoked = threading.Event()
        self.action_lock, self.close_lock = threading.Lock(), threading.Lock()

    def attach(self, process):
        self.process, self.process_start = process, _process_start(process.pid)
        if not self.process_start and (not self.descendants_tracked or process.poll() is None):
            raise ControlError('无法核验本次Steam启动子进程。')
        if self.process_start:
            self.game_children[process.pid] = self.process_start
        self.game_alive()

    def prepare_launch(self):
        # Session Popen children already exist. They and their subtrees are not games.
        with self.children_lock:
            self.excluded_children = {pid: info['start'] for pid, info in _subtree(_direct_children(os.getpid())).items()}
            self.descendants_tracked = True

    def game_alive(self):
        with self.children_lock:
            if self.process is None:
                return False
            self.process.poll()  # Reap the Popen root through Popen, never waitpid(-1).
            if self.descendants_tracked:
                self.excluded_children.update({pid: info['start'] for pid, info in _subtree(self.excluded_children).items()})
                # A double-forked/setsid game can become a direct child of the subreaper.
                # No non-game processes are spawned by this wrapper after prepare_launch.
                adopted = {pid: start for pid, start in _direct_children(os.getpid()).items()
                           if self.excluded_children.get(pid) != start}
                roots = {pid: start for pid, start in self.game_children.items() if _process_start(pid) == start}
                for pid, info in _subtree({**roots, **adopted}).items():
                    if self.excluded_children.get(pid) != info['start']:
                        self.game_children[pid] = info['start']
                for pid, start in self.game_children.items():
                    if pid == self.process.pid:
                        continue
                    info = _process_info(pid)
                    if info is not None and info['start'] == start and info['parent'] == os.getpid():
                        try:
                            waited, value = os.waitpid(pid, os.WNOHANG)
                            if waited:
                                self.child_returncodes[pid] = os.waitstatus_to_exitcode(value)
                        except ChildProcessError:
                            pass
            return any(self._member_running(pid, start) for pid, start in self.game_children.items())

    def _member_running(self, pid, start):
        return (pid != self.process.pid or self.process.poll() is None) and _running(pid, start)

    def _stop_game_children(self):
        failures = set()
        for signum, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 1)):
            deadline, quiet, sent = time.monotonic() + seconds, 0, set()
            while time.monotonic() < deadline:
                alive = self.game_alive()
                if not alive:
                    quiet += 1
                    if quiet >= 2:
                        if failures:
                            raise ControlError('游戏进程身份不匹配，未确认完整退出。')
                        self.game_exit_confirmed = self.descendants_tracked
                        return
                else:
                    quiet = 0
                with self.children_lock:
                    for pid, start in list(self.game_children.items()):
                        if (pid, start) in sent or (pid == self.process.pid and self.process.poll() is not None):
                            continue
                        current = _process_start(pid)
                        if current is None:
                            if _running(pid, start):
                                failures.add(pid)
                            continue
                        if current != start:
                            if pid == self.process.pid and self.process.poll() is None:
                                failures.add(pid)
                            continue
                        try:
                            _signal_owned(pid, start, signum)  # A private SID is not an escape.
                            sent.add((pid, start))
                        except ProcessLookupError:
                            pass
                time.sleep(.02)
        raise ControlError('本次游戏后代尚未全部退出，急停未确认。')

    def _session_status(self):
        try:
            return self.session.status()
        except Exception:
            self.revoke_input()
            return {'ready': False}

    def status(self):
        session = self._session_status()
        running = bool(self.game_alive() and not self.stopped.is_set())
        degraded = running and (self.input_revoked.is_set() or not session['ready'])
        return {'app_id': APP_ID, 'backend': 'isolated_' + session.get('backend', 'xephyr'), 'simulated': False,
                'running': running, 'mode': 'degraded' if degraded else 'running' if running else 'stopped',
                'degraded': degraded, 'input_enabled': running and not degraded,
                'game_pid': self.process.pid if self.process is not None else None,
                'display': self.session.display, 'state_dir': str(self.session.state_dir),
                'control_dir': str(self.control_dir), 'width': self.session.width, 'height': self.session.height,
                'window_title': self.session.window_title, 'ready': session['ready'] and running and not degraded}

    def revoke_input(self):
        """Keep the game alive after a driver fault; only explicit close kills its tree."""
        self.input_revoked.set()
        try:
            return self.session.revoke_input()
        except Exception:
            return False  # Controller still rejects every later input; keep game/display intact.

    def dispatch(self, request):
        op = request.get('op')
        fields = {'status': (), 'observe': (), 'estop': (), 'move': ('x', 'y'), 'click': ('x', 'y'),
                  'right_click': ('x', 'y'),
                  'drag': ('fromX', 'fromY', 'toX', 'toY', 'duration_ms')}
        if not isinstance(op, str) or op not in fields or set(request) - {'op', *fields[op]}:
            raise ValueError('invalid request')
        if op == 'right_click' and self._session_status().get('backend') != 'gamescope':
            raise ValueError('right_click requires private Gamescope')
        parameters = {key: value for key, value in request.items() if key != 'op'}
        expected = set(fields[op]) - ({'duration_ms'} if op == 'drag' else set())
        if not expected <= parameters.keys():
            raise ValueError('missing coordinates')
        for key, value in parameters.items():
            limit = self.session.width if key in ('x', 'fromX', 'toX') else self.session.height
            if key == 'duration_ms':
                if type(value) is not int or not 100 <= value <= 1200:
                    raise ValueError('invalid duration')
            elif type(value) is not int or not 0 <= value < limit:
                raise ValueError('invalid coordinate')
        if op == 'status':
            return self.status()
        if op == 'estop':
            self.close('operator_stop')
            if not self.game_exit_confirmed:
                raise ControlError('session_unavailable')
            return {'stopped': True, 'app_id': APP_ID}
        if self.stopped.is_set() or not self.status()['ready']:
            raise ControlError('session_unavailable')
        if not self.action_lock.acquire(blocking=False):
            raise ControlError('busy')
        try:
            result = self.session.request(op, **parameters)
            if self.stopped.is_set():
                raise ControlError('cancelled')
            return result
        except ControlError:
            raise
        except Exception:
            self.revoke_input()
            raise ControlError('session_unavailable') from None
        finally:
            self.action_lock.release()

    def close(self, reason=None):
        self.stopped.set()
        with self.close_lock:
            if reason and self.stop_reason is None:
                self.stop_reason = reason
            try:
                self.session.cancel()
            finally:
                try:
                    if self.process is not None:
                        self._stop_game_children()
                finally:
                    self.session.close()

    def exit_snapshot(self):
        try:
            self.game_alive()
            with self.children_lock:
                members, returncodes = list(self.game_children.items()), dict(self.child_returncodes)
            session = self.session.status()
            children = [{key: item.get(key) for key in ('role', 'pid', 'running', 'returncode')}
                        for item in session.get('children', [])[:8]]
            return {'ready': session.get('ready') is True, 'closed': session.get('closed') is True,
                    'launch_process_pid': self.process.pid if self.process is not None else None,
                    'launch_process_returncode': self.process.poll() if self.process is not None else None,
                    'owned_children': children, 'owned_game_count': len(members),
                    'owned_game_alive': sum(self._member_running(pid, start) for pid, start in members),
                    'owned_game_children': [{'pid': pid, 'start': start, 'running': self._member_running(pid, start),
                        'returncode': self.process.poll() if self.process is not None and pid == self.process.pid
                                      else returncodes.get(pid)}
                        for pid, start in members[-8:]]}
        except Exception:
            return {'status_available': False}


def write_exit_receipt(control, reason, before, started):
    receipt = {'app_id': APP_ID, 'reason': control.stop_reason or reason,
               'process_scope': 'steam_launch_descendants_subreaper', 'descendants_tracked': control.descendants_tracked,
               'game_exit_confirmed': control.game_exit_confirmed,
               'elapsed_seconds': round(time.monotonic() - started, 3),
               'before_cleanup': before, 'after_cleanup': control.exit_snapshot()}
    data = json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode()
    if len(data) > 4096:
        return
    try:
        descriptor = os.open(control.session.state_dir / 'exit.json',
                             os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'wb') as output:
            output.write(data + b'\n')
    except OSError:
        pass  # A diagnostic failure must not replace the original exit or cleanup result.


class ControlServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = False
    request_queue_size = 4

    def __init__(self, path, control):
        self.control, self.slots = control, threading.BoundedSemaphore(8)
        super().__init__(str(path), ControlHandler, bind_and_activate=False)
        identity = None
        try:
            self.server_bind()
            identity = path.lstat().st_ino
            os.chmod(path, 0o600)
            self.server_activate()
        except BaseException:
            self.server_close()
            if identity is not None and path.exists() and path.lstat().st_ino == identity:
                path.unlink()
            raise

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        pass  # Neither request bodies nor upstream exceptions enter logs.


class ControlHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(2)
        try:
            if peer_uid(self.connection) != os.getuid():
                raise ControlError('permission_denied')
            raw = self.rfile.readline(MAX_REQUEST + 1)
            if len(raw) > MAX_REQUEST or not raw.endswith(b'\n'):
                raise ValueError('request size')
            result = self.server.control.dispatch(decode_request(raw))
            reply = {'ok': True, 'result': result}
        except ControlError as error:
            reply = {'ok': False, 'error': str(error) if str(error) in ERRORS else 'session_unavailable'}
        except (ValueError, UnicodeError, TimeoutError, OSError):
            reply = {'ok': False, 'error': 'invalid_request'}
        except Exception:
            reply = {'ok': False, 'error': 'session_unavailable'}
        data = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode() + b'\n'
        if len(data) > MAX_RESPONSE:
            data = b'{"ok":false,"error":"session_unavailable"}\n'
        try:
            self.wfile.write(data)
        except OSError:
            pass


def client_request(op, *, state_dir=None, timeout=8, **parameters):
    try:
        if type(timeout) not in (int, float) or not 0.1 <= timeout <= 8:
            raise ValueError("控制连接等待时间无效。")
        directory = private_directory(state_dir)
        path = directory / 'control.sock'
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ControlError('控制socket的类型、所有者或权限无效。')
        raw = json.dumps({'op': op, **parameters}, allow_nan=False).encode() + b'\n'
        if len(raw) > MAX_REQUEST:
            raise ValueError('控制请求过大。')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(path))
            if peer_uid(connection) != os.getuid():
                raise ControlError('控制服务不属于当前用户。')
            connection.sendall(raw)
            with connection.makefile('rb') as reader:
                data = reader.readline(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE or not data.endswith(b'\n'):
            raise ControlError('控制响应过大或不完整。')
        response = decode_request(data)
        if response.get('ok') is not True or not isinstance(response.get('result'), dict):
            raise ControlError(ERRORS.get(response.get('error'), '控制请求未完成。'))
        return response['result']
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ControlError('隔离游戏控制未连接；不会操作主桌面。') from None
    except (ValueError, TypeError):
        raise ControlError('控制目录权限或请求协议格式无效。') from None


def run_game(arguments, *, state_dir=None, sdk_root=None, width=1280, height=720,
             session_factory=GamescopeSession, process_factory=None, install_signals=True):
    validate_launch(arguments, os.environ)
    directory = private_directory(state_dir, create=True)
    path = directory / 'control.sock'
    with instance_lock(directory), child_subreaper():
        if path.exists() or path.is_symlink():
            raise ControlError('已有控制socket，未接管或删除；请先核对前次运行。')
        session = session_factory(sdk_root=discover_sdk(sdk_root),
                                  state_dir=directory / ('session-' + secrets.token_hex(8)), width=width, height=height)
        control = GameControl(session, directory)
        try:
            game_audio = GameAudioPolicy()
        except (OSError, ValueError):
            game_audio = None  # An optional gain preference must not stop the game.
        reason, started = 'start_failure', time.monotonic()
        old_signals = {}
        signal_threads = []
        def on_signal(*_):
            if not control.stopped.is_set():
                control.stopped.set()
                def stop():
                    try:
                        control.close('operator_stop')
                    except Exception:
                        pass  # Main cleanup repeats ownership checks and reports failures.
                worker = threading.Thread(target=stop, name='game-signal-stop')
                signal_threads.append(worker)
                worker.start()
        if install_signals:
            for name in (signal.SIGTERM, signal.SIGINT):
                old_signals[name] = signal.signal(name, on_signal)
        server, thread, socket_identity = None, None, None
        try:
            session.start()
            if control.stopped.is_set() or not session.status()['ready']:
                reason = 'operator_stop' if control.stopped.is_set() else 'driver_unavailable'
                return 1
            with control.close_lock:
                if control.stopped.is_set():
                    return 1
                control.prepare_launch()
                with os.fdopen(os.open(session.state_dir / 'game.log', os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600), 'wb') as log:
                    # Preserve Steam's intentional inherited FDs, as an exec wrapper would.
                    # Python-created controller FDs are non-inheritable (PEP 446).
                    process = (process_factory or subprocess.Popen)(list(arguments), env=session.environment(driver=False),
                        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=False)
                control.attach(process)
            server = ControlServer(path, control)
            socket_identity = path.lstat().st_ino
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .1})
            thread.start()
            reason = 'normalgame_exit'
            quiet = 0
            while not control.stopped.wait(.1):
                if control.game_alive():
                    quiet = 0
                else:
                    quiet += 1
                    if quiet >= 2:
                        break
                if game_audio is not None:
                    with control.children_lock:
                        owned_audio_processes = dict(control.game_children)
                    gain = game_audio.poll(owned_audio_processes)
                    if gain['changed']:
                        try:
                            with os.fdopen(os.open(session.state_dir / 'audio-volume.json',
                                    os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600), 'w') as target:
                                json.dump(gain, target)
                        except OSError:
                            pass
                if not control._session_status()['ready'] and not control.input_revoked.is_set():
                    control.revoke_input()
            return process.returncode if process.returncode is not None else 1
        finally:
            before = control.exit_snapshot()
            try:
                control.close()
            finally:
                try:
                    if server:
                        if thread and thread.is_alive():
                            server.shutdown()
                        server.server_close()
                    if thread and thread.ident is not None:
                        thread.join(timeout=2)
                    for worker in signal_threads:
                        worker.join(timeout=1)
                    if socket_identity is not None and path.exists() and path.lstat().st_ino == socket_identity:
                        path.unlink()
                    for name, handler in old_signals.items():
                        signal.signal(name, handler)
                finally:
                    write_exit_receipt(control, reason, before, started)
