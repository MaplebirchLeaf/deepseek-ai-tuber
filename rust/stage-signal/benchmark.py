"""Isolated fixed-rate A/B; never targets the real 5500/12345/core or audio."""
import argparse
from functools import partial
from http.server import ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
BINARY = Path(__file__).resolve().parent / 'target/release/dafeiyu-stage-signal'


def python_child(folder, kind):
    threading.Thread(target=lambda: (sys.stdin.buffer.read(), os._exit(0)), daemon=True).start()
    from tools import caption_printer as stage
    stage.OUT = folder / 'out/songroom'
    if kind == 'state':
        stage.emit = lambda event: print(json.dumps(event), flush=True)
        handler = stage.Handler
    else:
        from tools import serve_linux_live2d as renderer
        renderer.ROOT = folder
        renderer.get_store = lambda: None
        handler = partial(renderer.RendererHandler, directory=str(folder))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    print(json.dumps({'port': server.server_port}), flush=True)
    server.serve_forever()


def usage(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    status = Path(f'/proc/{pid}/status').read_text().splitlines()
    return ((int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'),
            int(next(line.split()[1] for line in status if line.startswith('VmRSS:'))))


class Server:
    def __init__(self, backend, folder, kind):
        self.output = folder / 'out/songroom'
        self.output.mkdir(parents=True)
        self.payload = {'peak': .25, 'session_count': 1, 'speaker': 'pet', 'updated_at': 123.4,
                        'source_pid': 123, 'source': 'linux-pygame-pcm-estimate'}
        (self.output / 'mouth.json').write_text(json.dumps(self.payload))
        args = ([sys.executable, __file__, '--python-child', str(folder), '--kind', kind]
                if backend == 'python' else [str(BINARY), '--port', '0', '--out', str(self.output), '--watch-stdin'])
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.port = json.loads(self.process.stdout.readline())['port']
        self.reader = threading.Thread(target=lambda: list(self.process.stdout), daemon=True)
        self.reader.start()

    def get(self, path):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        connection.request('GET', path)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        assert response.status == 200
        return raw

    def close(self):
        self.process.terminate()
        self.process.wait(timeout=3)
        self.reader.join(timeout=2)
        self.process.stdout.close()
        self.process.stdin.close()


def benchmark():
    if not BINARY.is_file():
        raise SystemExit('Build the optional Rust binary with cargo build --offline --release first.')
    results = []
    with tempfile.TemporaryDirectory(prefix='dafeiyu-stage-bench-') as temporary:
        for kind, path, rate in [('state', '/state', 20), ('mouth', '/out/songroom/mouth.json', 60)]:
            servers = []
            try:
                for backend in ('python', 'rust'):
                    servers.append(Server(backend, Path(temporary) / kind / backend, kind))
                for server in servers:
                    if kind == 'mouth':
                        assert json.loads(server.get(path)) == server.payload
                    else:
                        # Representative caption payload, confined to these isolated instances.
                        from urllib.parse import urlencode
                        server.get('/send_message?' + urlencode({'content':'鱼🐳e\u0301'*250,'speaker':'pet'}))
                for mode, count, hz in [('fixed_rate',120,rate), ('burst',1000,0)]:
                    for backend, server in zip(('python', 'rust'), servers):
                        for _ in range(20):
                            server.get(path)
                        cpu, _ = usage(server.process.pid)
                        latencies = []
                        started = time.perf_counter()
                        for index in range(count):
                            delay = started + index / hz - time.perf_counter() if hz else 0
                            if delay > 0:
                                time.sleep(delay)
                            before = time.perf_counter()
                            raw = server.get(path)
                            latencies.append((time.perf_counter() - before) * 1000)
                        wall = time.perf_counter() - started
                        final_cpu, rss = usage(server.process.pid)
                        results.append({'route':kind, 'backend':backend, 'mode':mode, 'rps':hz,
                            'requests':count, 'wall_s':round(wall,4), 'cpu_s':round(final_cpu-cpu,4),
                            'rss_kib':rss, 'response_bytes':len(raw),
                            'p50_ms':round(statistics.median(latencies),4),
                            'p95_ms':round(sorted(latencies)[int(count*.95)-1],4)})
            finally:
                for server in servers:
                    server.close()
    print(json.dumps({'schema':1, 'transport':'new HTTP connection per request', 'results':results}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python-child', type=Path)
    parser.add_argument('--kind', choices=('state','mouth'), default='state')
    args = parser.parse_args()
    if args.python_child:
        python_child(args.python_child, args.kind)
    else:
        benchmark()
