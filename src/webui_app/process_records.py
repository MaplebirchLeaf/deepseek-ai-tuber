"""Private Linux child identities for reopening the existing WebUI after a crash."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
from uuid import UUID

from project_paths import ROOT

LINUX = sys.platform.startswith('linux')


def record_path(root=ROOT):
    fallback = Path.home() / '.local/state'
    state_home = Path(os.environ.get('XDG_STATE_HOME') or fallback)
    if not state_home.is_absolute():  # XDG paths must be absolute.
        state_home = fallback
    checkout = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:16]
    return state_home / 'dafeiyu' / checkout / 'children.json'


RECORD = record_path()


def _private(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('运行记录目录须为当前用户的0700目录，文件须为0600普通文件')


def _start(pid):
    try:
        path = Path(f'/proc/{pid}')
        if path.stat().st_uid != os.getuid():
            raise ValueError('进程不属于当前用户')
        fields = (path / 'stat').read_text().rsplit(')', 1)[1].split()
        return None if fields[0] in ('Z', 'X') else fields[19]
    except FileNotFoundError:
        return None


@contextmanager
def locked():
    if not LINUX:
        yield
        return
    import fcntl
    RECORD.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(RECORD.parent, directory=True)
    descriptor = os.open(RECORD.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('运行记录锁的权限不安全')
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


class RecoveredProcess:
    def __init__(self, pid, start):
        self.pid, self.start = pid, start

    def poll(self):
        return None if _start(self.pid) == self.start else 0

    def _signal(self, value):
        if self.poll() is None:
            os.kill(self.pid, value)

    def terminate(self):
        self._signal(signal.SIGTERM)

    def kill(self):
        self._signal(signal.SIGKILL)

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while self.poll() is None:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired('recorded child', timeout)
            time.sleep(.02)
        return 0


def recover():
    if not LINUX:
        return {}
    try:
        if not RECORD.exists() and not RECORD.is_symlink():
            return {}
        _private(RECORD.parent, directory=True)
        _private(RECORD)
        with RECORD.open('rb') as source:
            raw = source.read(32769)
        if len(raw) > 32768:
            raise ValueError('记录过大')
        value = json.loads(raw)
        if type(value['version']) is not int or value['version'] != 1 or not isinstance(value['processes'], dict):
            raise ValueError('记录格式无效')
        UUID(value['boot'])
        if value['boot'] != Path('/proc/sys/kernel/random/boot_id').read_text().strip():
            return {}
        result = {}
        for name, item in value['processes'].items():
            pid, start = item['pid'], item['start']
            if not isinstance(name, str) or type(pid) is not int or pid <= 1 or not isinstance(start, str) or not start.isdigit():
                raise ValueError('进程身份无效')
            if _start(pid) != start:
                continue
            if os.getpgid(pid) != pid or pid == os.getpgrp():
                raise ValueError('已记录进程不再处于独立进程组')
            result[name] = RecoveredProcess(pid, start)
        return result
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
        raise RuntimeError(f'无法核验本机运行记录，已拒绝启动或接管：{error}') from error


def save(processes):
    if not LINUX:
        return
    entries = {}
    for name, process in processes.items():
        start = _start(process.pid)
        if start is not None and start == getattr(process, 'start', start):
            if os.getpgid(process.pid) != process.pid:
                raise RuntimeError('拒绝登记未隔离的进程')
            entries[name] = {'pid': process.pid, 'start': start}
    value = {'version': 1, 'boot': Path('/proc/sys/kernel/random/boot_id').read_text().strip(), 'processes': entries}
    descriptor, temporary = tempfile.mkstemp(prefix='.children-', dir=RECORD.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as destination:
            json.dump(value, destination)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, RECORD)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
