"""Move a stopped local profile's SQLite data to private storage without deleting originals."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from utils.character_memory import memory_settings
from utils.config_write import write_config
from utils.runtime_store import RuntimeStore


def prepare(config_path, target):
    config_path, target = Path(config_path), Path(target)
    data = json.loads(config_path.read_text(encoding='utf-8'))
    original = Path(data['database']['path'])
    original = original if original.is_absolute() else ROOT / original
    if original.resolve() != target.resolve():
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        if original.exists():
            with closing(sqlite3.connect(original.as_uri() + '?mode=ro', uri=True)) as source, closing(sqlite3.connect(target)) as destination:
                source.backup(destination)
    store = RuntimeStore(target)
    with store.connection() as connection:
        if connection.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('数据库完整性检查未通过，原配置未修改。')
    data['database']['path'] = str(target)
    data['runtime_storage'] = {'enabled': True}
    for section in ('chatgpt', 'small_character'):
        data.setdefault(section, {}).setdefault('memory', memory_settings({'persist': True}))
    backup = write_config(config_path, data)
    return {'database': str(target), 'config_backup': str(backup),
            'original_database_retained': str(original), 'integrity': 'ok'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path.home() / '.config/dafeiyu/api-test.json')
    parser.add_argument('--database', type=Path, default=Path.home() / '.local/share/dafeiyu/events.db')
    args = parser.parse_args()
    print(json.dumps(prepare(args.config, args.database), ensure_ascii=False))


if __name__ == '__main__':
    main()
