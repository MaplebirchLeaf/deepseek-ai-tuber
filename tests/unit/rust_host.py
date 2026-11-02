"""Owned Rust/Mock HTTP fixture; all data and callbacks stay in an isolated temp root."""
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO = Path(__file__).resolve().parents[2]
BINARY = REPO / 'rust/broadcaster-core/target/release/deepseek-broadcaster'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Host:
    def __init__(self, *, request_limit=20, start_paused=False):
        self.temporary = tempfile.TemporaryDirectory(prefix='rust-http-contract-')
        self.root = Path(self.temporary.name)
        self.process = None
        self.port = free_port()
        callback_port = free_port()
        while callback_port == self.port:
            callback_port = free_port()
        (self.root / 'configs').mkdir()
        shutil.copyfile(REPO / 'configs/broadcast_rules.json', self.root / 'configs/broadcast_rules.json')
        (self.root / 'src').symlink_to(REPO / 'src', target_is_directory=True)
        self.database = self.root / 'events.db'
        with sqlite3.connect(self.database) as db:
            db.execute('CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY, character_id TEXT NOT NULL, '
                       'channel TEXT NOT NULL, session_id TEXT NOT NULL, question TEXT NOT NULL, '
                       'answer TEXT NOT NULL, created_at REAL NOT NULL)')
        self.database.chmod(0o600)
        self.profile = self.root / 'profile.json'
        self.profile.write_text(json.dumps({
            'api_ip': '127.0.0.1', 'api_port': self.port,
            'webui': {'ip': '127.0.0.1', 'port': callback_port},
            'database': {'path': str(self.database)}, 'runtime_storage': {'enabled': True},
            'runtime_control': {'start_paused': start_paused, 'min_interval_seconds': 0},
            'chatgpt': {'model': 'mock', 'preset': '大鲸鱼合成测试角色卡', 'max_tokens': 128,
                        'request_limit': request_limit, 'memory': {'enabled': True, 'persist': True}},
            'small_character': {'preset': '小鲸鱼独立合成测试角色卡', 'autonomy': {'enabled': False}},
            'game_agent': {'autonomy': {'enabled': False}},
            'content_safety': {'private_terms': ['PRIVATE_SENTINEL']},
            'openai': {'api': 'https://never-contact.invalid/v1', 'api_key': 'SYNTHETIC_NEVER_USED'},
        }, ensure_ascii=False), encoding='utf-8')
        self.profile.chmod(0o600)
        self.command = [str(BINARY), '--root', str(self.root), '--config', str(self.profile),
                        '--python', sys.executable, '--mock-provider', '--no-audio']
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __enter__(self):
        try:
            assert BINARY.is_file(), 'Build the Rust host first: bash tools/build_core.sh'
            migrated = subprocess.run([*self.command, '--migrate-memory'], capture_output=True, timeout=15)
            assert migrated.returncode == 0, 'Synthetic memory migration failed'
            with (self.root / 'stderr.log').open('wb') as stderr:
                self.process = subprocess.Popen(self.command, stdout=subprocess.DEVNULL,
                                                stderr=stderr, start_new_session=True)
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                assert self.process.poll() is None, 'Isolated Rust host exited during startup'
                try:
                    status, value = self.request('/runtime/status')
                    if status == 200 and value['data']['ready']:
                        assert value['data']['brain_backend'] == 'rust'
                        return self
                except (OSError, urllib.error.URLError):
                    pass
                time.sleep(.03)
            raise AssertionError('Isolated Rust host did not become ready')
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def request(self, path, payload=None, *, origin=None, method=None):
        headers = {'X-Dafeiyu-Operator': '1'}
        raw = None
        if payload is not None:
            raw = json.dumps(payload, ensure_ascii=False).encode()
            headers['Content-Type'] = 'application/json'
        if origin is not None:
            headers['Origin'] = origin
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=raw,
                                         headers=headers, method=method)
        try:
            response = self.http.open(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def status(self):
        return self.request('/runtime/status')[1]['data']

    def __exit__(self, *args):
        if self.process is not None:
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.wait(timeout=3)
        self.temporary.cleanup()
