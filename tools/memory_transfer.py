#!/usr/bin/env python3
"""Export, verify and restore character memories without replacing live data."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from uuid import uuid4
from zipfile import BadZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

from tools.prepare_api_test import api_test_profile
from utils.memory_transfer import export_memories, inspect_memories, restore_memories


def restore_profile(archive, destination):
    """Restore into a new folder and create a paused, credential-free profile."""
    result = restore_memories(archive, destination)
    folder = Path(result['directory'])
    config = folder / 'profile.json'
    try:
        characters = json.loads(Path(result['characters']).read_text(encoding='utf-8'))
        template = json.loads((ROOT / 'configs/default.json').read_text(encoding='utf-8'))
        profile = api_test_profile(template, 'https://api.deepseek.com', '')
        for actor, section in [('main', 'chatgpt'), ('pet', 'small_character')]:
            profile[section].update(characters[actor])
        profile['database']['path'] = str(Path(result['database']).resolve())
        profile.setdefault('runtime_control', {})['start_paused'] = True
        profile.setdefault('music_agent', {})['enable'] = False
        profile['audio_synthesis_type'] = 'test_tone'
        profile['test_tone'] = {}
        for program in profile['coordination_program']:
            program['executable'] = sys.executable
        with os.fdopen(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as output:
            json.dump(profile, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        shutil.rmtree(folder)
        raise
    return {**result, 'config': str(config)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    export = actions.add_parser('export', help='导出完整数据库和两角色已保存的人设、词库')
    export.add_argument('--config', type=Path,
        default=Path(os.environ.get('LUNA_CONFIG_PATH') or Path.home() / '.config/deepseek-ai-tuber/config.json'))
    export.add_argument('--output', type=Path)
    inspect = actions.add_parser('inspect', help='校验便携包，只显示统计，不显示私人对话')
    inspect.add_argument('archive', type=Path)
    restore = actions.add_parser('restore', help='恢复到全新目录，不覆盖当前配置或数据库')
    restore.add_argument('archive', type=Path)
    restore.add_argument('--destination', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'export':
            output = args.output or Path.home() / '.local/share/deepseek-ai-tuber/memory-backups' / (
                f'memories-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}.zip')
            result = export_memories(args.config, output)
        elif args.action == 'inspect':
            result = inspect_memories(args.archive)
        else:
            result = restore_profile(args.archive, args.destination)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, sqlite3.Error, BadZipFile) as error:
        print(f'记忆操作未完成：{type(error).__name__}。原数据和运行配置未修改。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
