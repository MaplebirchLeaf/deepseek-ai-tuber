"""Compatibility launcher: exec the Rust broadcaster without a Python parent."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main():
    executable = ROOT / 'rust/broadcaster-core/target/release/deepseek-broadcaster'
    if not executable.is_file() or not os.access(executable, os.X_OK):
        print('缺少 Rust 主播核心，请先运行：bash tools/build_core.sh', file=sys.stderr)
        return 1
    config = Path(os.environ.get('LUNA_CONFIG_PATH') or
                  Path.home() / '.config/deepseek-ai-tuber/config.json').absolute()
    os.chdir(ROOT)
    os.execv(str(executable), [str(executable), '--root', str(ROOT),
                             '--config', str(config), '--python', sys.executable,
                             *sys.argv[1:]])


if __name__ == '__main__':
    raise SystemExit(main())
