"""Launch the Go-owned capability process, never the legacy UI or audio core."""
import argparse
import os
from pathlib import Path
import sys
import threading

import uvicorn

from project_paths import ROOT
from .app import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--fd', type=int, help='Inherited loopback listening socket from the Go controller')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--watch-stdin', action='store_true')
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error('port must be within 0..65535')
    if args.fd is not None and args.fd < 0:
        parser.error('fd must be non-negative')
    token = os.environ.get('DAFEIYU_WORKER_TOKEN', '')
    if len(token) < 16:
        parser.error('DAFEIYU_WORKER_TOKEN is required')
    os.environ['LUNA_CONFIG_PATH'] = str(args.config.resolve())
    app = create_app(args.config, token, root=args.root, state_dir=args.state_dir)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port, fd=args.fd,
        access_log=False, log_level='warning', timeout_graceful_shutdown=3))
    if args.watch_stdin:
        def watch():
            while sys.stdin.buffer.read(1):
                pass
            server.should_exit = True
        threading.Thread(target=watch, name='controller-parent', daemon=True).start()
    server.run()


if __name__ == '__main__':
    main()
