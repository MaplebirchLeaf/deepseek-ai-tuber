"""Own one fixed loopback SRT-to-UDP stream-copy relay. No OBS or platform calls."""
import argparse
from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import threading
import time
import secrets

CALLER_URL = 'srt://127.0.0.1:17533?mode=caller&transtype=live&latency=120000&pkt_size=1316&connect_timeout=3000'
LISTENER_URL = 'srt://127.0.0.1:17533?mode=listener&transtype=live&latency=120000&pkt_size=1316&listen_timeout=15000000'
OUTPUT_URL = 'udp://127.0.0.1:17532?pkt_size=1316&bitrate=12000000&burst_bits=673792'
COMMAND = ('/usr/bin/ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'warning',
           '-fflags', 'nobuffer', '-analyzeduration', '200000', '-probesize', '131072',
           '-i', LISTENER_URL, '-map', '0:v:0', '-map', '0:a:0',
           '-c', 'copy', '-f', 'mpegts', '-mpegts_flags', '+resend_headers',
           '-flush_packets', '1', '-muxpreload', '0', '-muxdelay', '0', OUTPUT_URL)
_THREAD_LOCK = threading.Lock()
_BRIDGE_THREAD_LOCK = threading.Lock()
_CHILDREN = {}
_START_TIMEOUT = 3.0
_INITIAL_IDENTITY_TIMEOUT = 0.5
_TERM_TIMEOUT = 2.0
_KILL_TIMEOUT = 1.0


class RelayError(RuntimeError):
    """Fixed public codes; never expose argv, media URLs, credentials or raw logs."""


def _require(ok, code):
    if not ok:
        raise RelayError(code)


def _state_directory():
    home = Path.home()
    _require(home.is_absolute() and '..' not in home.parts, 'relay_state_unsafe')
    directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in home.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
            os.close(directory); directory = child
        _require(os.fstat(directory).st_uid == os.getuid(), 'relay_state_unsafe')
        for part in ('.local', 'state', 'deepseek-ai-tuber', 'companion-relay'):
            try:
                os.mkdir(part, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
            os.close(directory); directory = child
            info = os.fstat(directory)
            _require(info.st_uid == os.getuid() and not (info.st_mode & 0o022), 'relay_state_unsafe')
        _require(stat.S_IMODE(info.st_mode) == 0o700, 'relay_state_unsafe')
        return directory
    except BaseException:
        os.close(directory)
        raise


def _private_file(directory, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=directory)
    info = os.fstat(fd)
    if not (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1):
        os.close(fd)
        raise RelayError('relay_state_unsafe')
    return fd


@contextmanager
def _locked_file(name, thread_lock):
    _require(name in ('lock', 'bridge.lock'), 'relay_state_unsafe')
    _require(thread_lock.acquire(blocking=False), 'relay_busy')
    try:
        directory = lock = None
        try:
            directory = _state_directory()
            lock = _private_file(directory, name, os.O_RDWR | os.O_CREAT)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RelayError('relay_busy') from None
            yield directory
        except OSError:
            raise RelayError('relay_state_unsafe') from None
        finally:
            if lock is not None:
                os.close(lock)
            if directory is not None:
                os.close(directory)
    finally:
        thread_lock.release()


def bridge_lock():
    """Separate nonblocking lock for the whole bridge start/stop transaction."""
    return _locked_file('bridge.lock', _BRIDGE_THREAD_LOCK)


def _locked_state():
    return _locked_file('lock', _THREAD_LOCK)


def _load(directory):
    try:
        fd = _private_file(directory, 'process.json', os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        raw = os.read(fd, 8193)
    finally:
        os.close(fd)
    try:
        _require(len(raw) <= 8192, 'relay_state_invalid')
        value = json.loads(raw)
        _require(isinstance(value, dict) and set(value) == {'pid','uid','start_ticks','exe','argv'}, 'relay_state_invalid')
        _require(type(value['pid']) is int and value['pid'] > 1
                 and type(value['start_ticks']) is int and value['start_ticks'] > 0
                 and type(value['uid']) is int and value['uid'] == os.getuid()
                 and value['argv'] == list(COMMAND) and value['exe'] == str(Path(COMMAND[0]).resolve()), 'relay_state_invalid')
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise RelayError('relay_state_invalid') from None


def _result(identity=None, ready=False):
    return {'running': identity is not None, 'ready': ready,
            'pid': identity['pid'] if identity else None,
            'local_only': True, 'transport': 'srt_to_udp'}


def _start_result(identity, created):
    return {**_result(identity, True), 'created_here': created,
            'start_ticks': identity['start_ticks']}


def _process(pid):
    try:
        proc = Path('/proc') / str(pid)
        info = proc.stat()
        fields = (proc/'stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        argv = (proc/'cmdline').read_bytes()
        _require(len(argv) <= 65536 and argv.endswith(b'\0'), 'relay_identity_unavailable')
        return {'pid': pid, 'uid': info.st_uid, 'start_ticks': int(fields[19]),
                'exe': os.readlink(proc/'exe'),
                'argv': [item.decode() for item in argv[:-1].split(b'\0')]}
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ESRCH):
            return None
        raise RelayError('relay_identity_unavailable') from None
    except (ValueError, UnicodeError, IndexError):
        raise RelayError('relay_identity_unavailable') from None


def _socket_bound(identity, port=17533):
    """Read only. Connecting a readiness probe would consume the one SRT peer."""
    try:
        proc = Path('/proc') / str(identity['pid'])
        inodes = set()
        for entry in (proc/'fd').iterdir():
            try:
                target = os.readlink(entry)
            except FileNotFoundError:
                continue
            if target.startswith('socket:[') and target.endswith(']'):
                inodes.add(target[8:-1])
        for line in (proc/'net/udp').read_text().splitlines()[1:]:
            fields = line.split()
            if (len(fields) >= 10 and fields[1] == f'0100007F:{port:04X}'
                    and fields[7] == str(identity['uid']) and fields[9] in inodes):
                return _process(identity['pid']) == identity
        return False
    except FileNotFoundError:
        return False
    except OSError:
        raise RelayError('relay_probe_unavailable') from None


def _current(directory):
    identity = _load(directory)
    if identity is None:
        return None
    current = _process(identity['pid'])
    if current is None:
        os.unlink('process.json', dir_fd=directory)
        child = _CHILDREN.pop(identity['pid'], None)
        if child is not None:
            child.wait(timeout=0)
        return None
    _require(current == identity, 'relay_identity_mismatch')
    return identity


def _write(directory, identity):
    name = '.process-' + secrets.token_hex(12)
    fd = _private_file(directory, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        raw = json.dumps(identity, separators=(',', ':')).encode()
        with os.fdopen(fd, 'wb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        os.replace(name, 'process.json', src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


def _wait_exit(fd, timeout):
    poll = select.poll(); poll.register(fd, select.POLLIN)
    return bool(poll.poll(round(timeout * 1000)))


def _end(fd):
    for sig, timeout in ((signal.SIGTERM, _TERM_TIMEOUT), (signal.SIGKILL, _KILL_TIMEOUT)):
        try:
            signal.pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            return
        if _wait_exit(fd, timeout):
            return
    raise RelayError('relay_stop_timeout')


def _pin(identity):
    _require(hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'), 'relay_pidfd_unavailable')
    try:
        fd = os.pidfd_open(identity['pid'])
    except ProcessLookupError:
        return None
    try:
        current = _process(identity['pid'])
    except BaseException:
        os.close(fd)
        raise
    if current != identity:
        os.close(fd)
        _require(current is None, 'relay_identity_mismatch')
        return None
    return fd


def _reap(pid):
    child = _CHILDREN.pop(pid, None)
    if child is not None:
        child.wait(timeout=0)


def _initial_identity(child, deadline):
    """Only this unreaped Popen child may have an exec-time empty /proc view."""
    until = min(deadline, time.monotonic() + _INITIAL_IDENTITY_TIMEOUT)
    while True:
        _require(child.poll() is None, 'relay_start_failed')
        try:
            return _process(child.pid)
        except RelayError as error:
            remaining = until - time.monotonic()
            if str(error) != 'relay_identity_unavailable' or remaining <= 0:
                raise
            time.sleep(min(0.01, remaining))


def _start(directory):
    _require(hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'), 'relay_pidfd_unavailable')
    log = _private_file(directory, 'relay.log', os.O_WRONLY | os.O_CREAT)
    child = None; fd = None; registered = False
    try:
        os.ftruncate(log, 0)
        child = subprocess.Popen(COMMAND, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, close_fds=True, start_new_session=True,
                                 env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','LC_ALL':'C.UTF-8'})
        _CHILDREN[child.pid] = child
        fd = os.pidfd_open(child.pid)
        deadline = time.monotonic() + _START_TIMEOUT
        identity = _initial_identity(child, deadline)
        _require(identity is not None and identity['uid'] == os.getuid()
                 and identity['argv'] == list(COMMAND)
                 and identity['exe'] == str(Path(COMMAND[0]).resolve()), 'relay_start_failed')
        _write(directory, identity); registered = True
        while time.monotonic() < deadline:
            _require(_process(child.pid) == identity, 'relay_start_failed')
            if _socket_bound(identity):
                return _start_result(identity, True)
            time.sleep(0.025)
        raise RelayError('relay_listener_not_ready')
    except BaseException:
        if child is not None:
            if fd is not None:
                _end(fd)
            else:
                # Direct, unreaped Popen child: no PID can be reused before wait.
                child.terminate()
                try:
                    child.wait(timeout=_TERM_TIMEOUT)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait(timeout=_KILL_TIMEOUT)
            _reap(child.pid)
        if registered:
            os.unlink('process.json', dir_fd=directory)
        raise
    finally:
        if fd is not None:
            os.close(fd)
        os.close(log)


def _stop(directory, identity):
    fd = _pin(identity)
    try:
        if fd is not None:
            _end(fd)
        _reap(identity['pid'])
        os.unlink('process.json', dir_fd=directory)
        return _result()
    finally:
        if fd is not None:
            os.close(fd)


def stop_created(receipt):
    """Cleanup only a process created by this exact successful start receipt."""
    _require(isinstance(receipt, dict) and set(receipt) == {
        'running','ready','pid','local_only','transport','created_here','start_ticks'}, 'relay_receipt_invalid')
    _require(receipt['running'] is True and receipt['ready'] is True
             and receipt['local_only'] is True and receipt['transport'] == 'srt_to_udp'
             and type(receipt['created_here']) is bool
             and type(receipt['pid']) is int and receipt['pid'] > 1
             and type(receipt['start_ticks']) is int and receipt['start_ticks'] > 0,
             'relay_receipt_invalid')
    if not receipt['created_here']:
        return {'stopped':False}
    with _locked_state() as directory:
        identity = _current(directory)
        if (identity is None or identity['pid'] != receipt['pid']
                or identity['start_ticks'] != receipt['start_ticks']):
            return {'stopped':False}
        _stop(directory, identity)
        return {'stopped':True}


def run(action):
    _require(isinstance(action, str) and action in ('start', 'status', 'stop'), 'relay_action_invalid')
    with _locked_state() as directory:
        identity = _current(directory)
        if identity is None and action in ('status', 'stop'):
            return _result()
        if action == 'status':
            return _result(identity, _socket_bound(identity))
        if action == 'start':
            if identity is not None:
                _require(_socket_bound(identity), 'relay_listener_not_ready')
                return _start_result(identity, False)
            return _start(directory)
        return _stop(directory, identity)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('start','status','stop'))
    try:
        print(json.dumps(run(parser.parse_args().action)))
    except (RelayError, OSError, subprocess.SubprocessError) as error:
        # No raw child logs, exception bodies, URLs or environment are public.
        print(json.dumps({'ok':False,'error':str(error) if isinstance(error, RelayError) else 'relay_failed'}))
        raise SystemExit(1)
