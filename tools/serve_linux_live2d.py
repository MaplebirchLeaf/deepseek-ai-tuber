"""Loopback-only server for existing Live2D assets and its mouth signal."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
import json
import argparse
import os
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from utils.live2d_assets import MODEL_URL, model_profile, whale_profile
from utils.runtime_store import get_store
from utils.stage_settings import public_settings
from project_paths import stage_signal_dir


class RendererHandler(SimpleHTTPRequestHandler):
    def log_request(self, code='-', size='-'):
        # Per-frame mouth polling is state transport, not an event history.
        if str(code) == '200' and urlsplit(self.path).path in {'/out/songroom/mouth.json', '/Live2D/stage-settings.json'}:
            return
        super().log_request(code, size)

    def log_message(self, format, *args):
        store = get_store()
        if store is not None:
            store.append('log', format % args)
        else:
            super().log_message(format, *args)

    def do_GET(self):
        path = PurePosixPath(unquote(urlsplit(self.path).path)).as_posix()
        if path == '/Live2D/stage-settings.json':
            try:
                data = json.dumps(public_settings(), ensure_ascii=False).encode('utf-8')
            except (OSError, ValueError, TypeError):
                self.send_error(503, 'Display settings unavailable')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path in (MODEL_URL, '/Live2D/live2d-model/DSWhale/DSWhale.model3.json'):
            try:
                profile = model_profile() if path == MODEL_URL else whale_profile()
                data = json.dumps(profile, ensure_ascii=False).encode('utf-8')
            except (OSError, ValueError, KeyError) as error:
                self.send_error(404, f'Model inventory unavailable: {type(error).__name__}')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == '/out/songroom/mouth.json':
            try:
                folder = stage_signal_dir() if os.environ.get('LUNA_STAGE_SIGNAL_DIR') else ROOT / 'out/songroom'
                signal = folder / 'mouth.json'
                if signal.is_symlink() or not signal.is_file():
                    raise ValueError('Mouth signal is not a regular file')
                with signal.open('rb') as source:
                    data = source.read(16385)
                if len(data) > 16384:
                    raise ValueError('Mouth signal exceeds size limit')
            except (OSError, ValueError):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        resolved = (ROOT / path.lstrip("/")).resolve()
        assets = ROOT / "Live2D"
        if not resolved.is_relative_to(assets) or not resolved.is_file():
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self):
        self.send_error(405)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=12345, help='Loopback renderer port')
    parser.add_argument('--signal-port', type=int, default=5500, help='Loopback caption and mouth signal port')
    parser.add_argument('--stage-backend', choices=('python', 'rust'), default='python',
                        help='Optional 5500 signal backend; startup/process failures fall back to Python')
    args = parser.parse_args()
    if not all(1 <= port <= 65535 for port in (args.port, args.signal_port)) or args.port == args.signal_port:
        parser.error('画面和信号端口须为有效且不同的端口')
    from tools.stage_signal_backend import StageSignals
    server = ThreadingHTTPServer(("127.0.0.1", args.port), partial(RendererHandler, directory=str(ROOT)))
    try:
        stage = StageSignals(args.stage_backend, port=args.signal_port)
    except OSError:
        server.server_close()
        raise SystemExit(f'{args.signal_port} 端口被占用，请先停止旧字幕服务；未启动重复服务。')
    model = "DeepSeekChan" if (ROOT / "Live2D/live2d-model/DeepSeekChan/大肥鱼.model3.json").is_file() else "DSWhale"
    print(f"本地模型测试：http://127.0.0.1:{args.port}/Live2D/index.html?model={model}&stage_port={args.signal_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        stage.close()
