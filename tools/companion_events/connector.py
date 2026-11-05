"""Fixed poll/ack over an already running official companion. Disabled by default.

No cookies, platform HTTP, app launch, arbitrary SDK method or raw IM storage.
Only a separately reviewed app shim can produce live receipts. Import is inert.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time
import uuid

CHANNEL = 'MEDIASDK_CALL_FROM_RENDERER_ASYNC'
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_BATCH = re.compile(r'[A-Za-z0-9_-]{1,96}\Z')
_KEYS = {'connection', 'source_instance', 'room_key', 'heartbeat_at', 'degraded', 'batch_id', 'events'}

def disconnected():
    return {'connection': 'disconnected', 'source_instance': '', 'room_key': None,
            'heartbeat_at': 0, 'degraded': False, 'batch_id': '', 'events': []}

def _private_json(path):
    path = Path(path)
    parent = path.parent.stat()
    if not path.is_absolute() or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError('invalid_owner_file')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096:
            raise ValueError('invalid_owner_file')
        value = json.loads(os.read(fd, 4097))
    finally:
        os.close(fd)
    if not isinstance(value, dict):
        raise ValueError('invalid_owner_file')
    return value

class CompanionEvents:
    def __init__(self, root, config):
        self.root = Path(root)
        section = config.get('companion_events') or {}
        self.enabled = isinstance(section, dict) and section.get('enabled') is True
        self.owner_file = section.get('owner_file') if self.enabled else None
        self._lock = threading.Lock()
        self._process = None
        self._closed = False

    def _invoke(self, transport, env, method, arguments, deadline):
        call_id = str(uuid.uuid4())
        packet = {'type': 'invoke', 'channel': CHANNEL, 'callId': call_id, 'data': [method, arguments]}
        with self._lock:
            if self._closed or self._process is not None or time.monotonic() >= deadline:
                raise ValueError('source_unavailable')
            proc = subprocess.Popen([str(transport), '500'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            self._process = proc
        try:
            try:
                stdout, _ = proc.communicate(json.dumps(packet, separators=(',', ':')).encode(), timeout=max(0.001, min(0.6, deadline-time.monotonic())))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise ValueError('source_unavailable') from None
            with self._lock:
                if self._closed or time.monotonic() > deadline:
                    raise ValueError('source_unavailable')
            if proc.returncode or len(stdout) > 262145:
                raise ValueError('source_unavailable')
            frame = json.loads(stdout)
            if frame.get('type') != 'invoke-res' or frame.get('callId') != call_id or frame.get('channel') != CHANNEL:
                raise ValueError('invalid_source_reply')
            return frame.get('data')
        finally:
            with self._lock:
                if self._process is proc:
                    self._process = None

    def _request(self, method, batch_id=None):
        deadline = time.monotonic()+1.0
        owner = _private_json(self.owner_file)
        if set(owner) != {'protocol', 'token', 'transport_path', 'runtime_env_path'} or type(owner.get('protocol')) is not int or owner.get('protocol') != 1 or not isinstance(owner.get('token'), str) or not _HEX.fullmatch(owner['token']):
            raise ValueError('invalid_owner_file')
        transport = Path(owner['transport_path'])
        if not transport.is_absolute() or transport.name != 'pipe_client.exe' or not transport.is_file():
            raise ValueError('invalid_transport')
        from tools.companion_local.client import app_running, display_environment
        env_path = Path(owner['runtime_env_path'])
        if not env_path.is_absolute() or not env_path.is_file() or env_path.stat().st_size > 32768:
            raise ValueError('source_unavailable')
        runtime = json.loads(env_path.read_bytes())
        prefix = runtime.get('WINEPREFIX')
        if not isinstance(prefix, str) or not Path(prefix).is_absolute() or not app_running(prefix):
            raise ValueError('source_unavailable')
        if not all(isinstance(runtime.get(k), str) and Path(runtime[k]).is_absolute() and Path(runtime[k]).is_file() for k in ('WINELOADER', 'WINESERVER')):
            raise ValueError('source_unavailable')
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'TMPDIR', 'DBUS_SESSION_BUS_ADDRESS') if key in os.environ}
        for key in ('WINEPREFIX', 'WINEARCH', 'WINELOADER', 'WINESERVER', 'WINEDLLPATH', 'LD_LIBRARY_PATH', 'PULSE_SINK', 'PULSE_SOURCE'):
            if key in runtime:
                if not isinstance(runtime[key], str):
                    raise ValueError('source_unavailable')
                env[key] = runtime[key]
        env.update(display_environment(prefix))
        env['WINEDEBUG'] = '-all'
        # An old unpatched SDK gets only this credential-free probe, never the token.
        probe = self._invoke(transport, env, 'DFY_PUBLIC_EVENTS_PROBE', [], deadline)
        if probe != {'protocol': 1, 'adapter': 'deepseek-public-im-v1'}:
            raise ValueError('source_unavailable')
        arguments = {'token': owner['token']}
        if batch_id is not None:
            arguments['batch_id'] = batch_id
        return self._invoke(transport, env, method, [arguments], deadline)

    def poll(self):
        if not self.enabled or self._closed:
            return disconnected()
        try:
            value = self._request('DFY_PUBLIC_EVENTS_POLL')
            if not isinstance(value, dict) or set(value) != _KEYS or value['connection'] not in ('disconnected', 'attached', 'waiting_live', 'live') or not isinstance(value['degraded'], bool):
                raise ValueError('invalid_source_reply')
            if not isinstance(value['source_instance'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}', value['source_instance']):
                raise ValueError('invalid_source_reply')
            if value['room_key'] is not None and (not isinstance(value['room_key'], str) or not _HEX.fullmatch(value['room_key'])):
                raise ValueError('invalid_source_reply')
            if type(value['heartbeat_at']) is not int or not 0 <= value['heartbeat_at'] <= 1e11 or not isinstance(value['batch_id'], str) or (value['batch_id'] and not _BATCH.fullmatch(value['batch_id'])):
                raise ValueError('invalid_source_reply')
            if not isinstance(value['events'], list) or len(value['events']) > 32 or bool(value['batch_id']) != bool(value['events']):
                raise ValueError('invalid_source_reply')
            if value['connection'] != 'live' and value['events'] or value['degraded'] and value['connection'] == 'live':
                raise ValueError('invalid_source_reply')
            # Rust validates event schemas, guard policy and all per-event identities before commit.
            return value
        except (OSError, ValueError, TypeError, KeyError):
            return disconnected()

    def ack(self, batch_id):
        if not self.enabled or self._closed or not isinstance(batch_id, str) or not _BATCH.fullmatch(batch_id):
            return {'acknowledged': False}
        try:
            value = self._request('DFY_PUBLIC_EVENTS_ACK', batch_id)
            return {'acknowledged': isinstance(value, dict) and set(value) == {'acknowledged'} and value['acknowledged'] is True}
        except (OSError, ValueError, TypeError, KeyError):
            return {'acknowledged': False}

    def close(self):
        with self._lock:
            self._closed = True
            process = self._process
        if process is not None:
            try:
                process.terminate()  # Only our one-shot transport PID, never the official app.
            except OSError:
                pass
