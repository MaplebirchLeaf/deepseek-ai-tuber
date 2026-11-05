"""Optional Rust signal child, original Python handler and event storage fallback."""
import json
import math
from http.server import ThreadingHTTPServer
from pathlib import Path
import subprocess
import threading
from urllib.parse import urlparse

from tools import caption_printer as stage

ROOT = Path(__file__).resolve().parents[1]
RUST_BINARY = ROOT / 'rust/stage-signal/target/release/dafeiyu-stage-signal'
MOUTH_PATH = '/out/songroom/mouth.json'
MOUTH_LIMIT = 16384


def mouth_snapshot():
    path = stage.OUT / 'mouth.json'
    if path.is_symlink():
        raise ValueError('Mouth symlink is not served')
    with path.open('rb') as source:
        raw = source.read(MOUTH_LIMIT + 1)
    if len(raw) > MOUTH_LIMIT:
        raise ValueError('Mouth signal too large')
    value = json.loads(raw)
    numbers = {'updated_at', 'peak', 'source_pid', 'session_count'}
    if not isinstance(value, dict) or not set(value) <= numbers | {'source', 'speaker', 'playback_id'} or 'peak' not in value:
        raise ValueError('Invalid mouth schema')
    for key in numbers & value.keys():
        if type(value[key]) not in (int, float) or not math.isfinite(value[key]) or value[key] < 0:
            raise ValueError('Invalid mouth number')
    if value['peak'] > 1 or ('speaker' in value and value['speaker'] not in ('main', 'pet')):
        raise ValueError('Invalid mouth actor or peak')
    if 'source' in value and value['source'] not in ('linux-pygame-pcm-estimate', 'isolated-demo'):
        raise ValueError('Invalid mouth source')
    if 'playback_id' in value and not stage.valid_playback_id(value['playback_id']):
        raise ValueError('Invalid playback identity')
    return value


class SignalHandler(stage.Handler):
    def do_GET(self):
        if urlparse(self.path).path != MOUTH_PATH:
            return super().do_GET()
        origin = self.headers.get('Origin', '')
        try:
            if origin and urlparse(origin).hostname not in ('127.0.0.1', 'localhost'):
                self.send_error(403)
                return
            raw = json.dumps(mouth_snapshot(), ensure_ascii=False).encode('utf-8')
        except (OSError, ValueError, TypeError, OverflowError):
            self.send_error(503, 'Mouth signal unavailable')
            return
        self.send_response(200)
        for key, value in [('Content-Type', 'application/json; charset=utf-8'), ('Content-Length', str(len(raw))),
                           ('Cache-Control', 'no-store'), ('Vary', 'Origin')]:
            self.send_header(key, value)
        if origin:
            self.send_header('Access-Control-Allow-Origin', origin)
        self.end_headers()
        self.wfile.write(raw)


class StageSignals:
    def __init__(self, backend='python', port=5500, binary=RUST_BINARY, startup_timeout=2):
        if backend not in ('python', 'rust'):
            raise ValueError('Unknown stage backend')
        self.port, self.backend = port, 'python'
        self.child = self.server = self.thread = self.reader = self.monitor = None
        self.closing = False
        self.lock = threading.Lock()
        self.ready = threading.Event()
        if backend == 'rust':
            try:
                self.child = subprocess.Popen([str(binary), '--port', str(port), '--out', str(stage.OUT), '--watch-stdin'],
                    cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding='utf-8', errors='replace', bufsize=1)
                self.reader = threading.Thread(target=self._read_events, daemon=True, name='stage-rust-events')
                self.reader.start()
                if not self.ready.wait(startup_timeout) or self.child.poll() is not None:
                    raise OSError('Rust stage did not become ready')
                self.backend = 'rust'
                self.monitor = threading.Thread(target=self._watch_child, daemon=True, name='stage-rust-watch')
                self.monitor.start()
                return
            except OSError:
                self._stop_child()
                stage.emit({'event': 'STAGE_BACKEND_FALLBACK', 'reason': 'Rust unavailable at startup'})
        self._start_python()

    def _start_python(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', self.port), SignalHandler)
        self.port = self.server.server_port
        self.backend = 'python'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name='stage-python')
        self.thread.start()

    def _read_events(self):
        for line in iter(lambda: self.child.stdout.readline(65537), ''):
            if len(line) > 65536:
                continue
            try:
                event = json.loads(line)
                name = event.get('event')
                if name == 'CAPTION_PRINTER_READY':
                    port = event['port']
                    if type(port) is int and 1 <= port <= 65535 and self.port in (0, port):
                        self.port = port
                        self.ready.set()
                    continue
                # Keep ephemeral state for a crash fallback before persisting its event.
                with stage.LOCK:
                    if name == 'CAPTION_RECEIVED' and event['id'] >= stage.STATE['id']:
                        stage.STATE.pop('playback_id', None)
                        stage.STATE.update({key: event[key] for key in ('id', 'text', 'at', 'speaker')})
                        if stage.valid_playback_id(event.get('playback_id')):
                            stage.STATE['playback_id'] = event['playback_id']
                    elif name == 'THINKING' and event['at'] >= stage.THINKING['at']:
                        stage.THINKING.update(on=event['on'], at=event['at'], actor=event['actor'])
                    elif name == 'EFFECT' and event['seq'] >= stage.EFFECT['seq']:
                        stage.EFFECT.update({key: event[key] for key in ('name', 'seq', 'at', 'actor')})
                    elif name == 'STAGE_INTERACTION':
                        item = event['item']
                        items = {value['id']: value for value in stage.INTERACTIONS}
                        items[item['id']] = item
                        stage.INTERACTIONS.clear()
                        stage.INTERACTIONS.extend(sorted(items.values(), key=lambda value: value['id'])[-12:])
                        stage.INTERACTION_SEQ = max(stage.INTERACTION_SEQ, item['id'])
                if name == 'THINKING':
                    stage.emit({'event': name, 'on': event['on']})
                elif name in ('CAPTION_RECEIVED', 'EFFECT'):
                    stage.emit(event)
                # Interaction/state polling still creates no event history rows.
            except (ValueError, TypeError, KeyError, AttributeError):
                continue

    def _watch_child(self):
        self.child.wait()
        # Drain and persist final events before Python can accept newer ids.
        self.reader.join()
        with self.lock:
            if self.closing:
                return
            try:
                self._start_python()
            except OSError:
                self.backend = 'failed'
        stage.emit({'event': 'STAGE_BACKEND_FALLBACK', 'reason': 'Rust process exited', 'backend': self.backend})

    def _stop_child(self):
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=2)
            if self.reader is not None:
                self.reader.join()
            self.child.stdout.close()
            self.child.stdin.close()

    def close(self):
        with self.lock:
            self.closing = True
        self._stop_child()
        if self.monitor is not None:
            self.monitor.join()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=2)
