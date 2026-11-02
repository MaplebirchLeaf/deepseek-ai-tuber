"""Rust-owned stdio worker. Only the duplicated original stdout carries JSONL."""
import argparse
import asyncio
import os
from pathlib import Path
import stat
import sys


def private_config(path):
    """The owned worker may read credentials only from an owner-only file."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError('private_config_required')
    return path.resolve()


def main():
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), 'wb', buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    os.environ['LUNA_CAPABILITY_WORKER'] = '1'
    os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('mock', 'live'), default='mock')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--mock-provider-delay-ms', type=int, default=0)
    args = parser.parse_args()
    if args.mode == 'live' and args.config is None: parser.error('live mode requires --config')
    if not 0 <= args.mock_provider_delay_ms <= 60000 or (args.mode != 'mock' and args.mock_provider_delay_ms):
        parser.error('mock delay requires mock mode and 0..60000 milliseconds')
    from .live import MediaPorts, MockProvider
    from .stdio import MAX_FRAME, serve
    config = None
    async def run():
        ports = MediaPorts(config, mock=args.mode == 'mock', root=args.root,
            provider=MockProvider(args.mock_provider_delay_ms/1000) if args.mode == 'mock' else None)
        reader = asyncio.StreamReader(limit=MAX_FRAME)
        await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
        await serve(reader, protocol.write, ports)
    try:
        if args.mode == 'live':
            config_path = private_config(args.config)
            os.environ['LUNA_CONFIG_PATH'] = str(config_path)
            from utils.config import Config
            config = Config(str(config_path)); config.config_path = config_path
        asyncio.run(run())
    except (Exception, KeyboardInterrupt):
        print('capability_worker_stopped', file=sys.stderr)
        return 1
    finally:
        protocol.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
