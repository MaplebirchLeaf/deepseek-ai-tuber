#!/usr/bin/env python3
"""Create a separate offline test profile for the original WebUI/core, never overwrite."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from tools.prepare_linux_local import local_profile


def main():
    destination = ROOT / '.local/game-agent/config.json'
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    profile = local_profile(json.loads((ROOT / 'configs/default.json').read_text()))
    profile['chat_type'] = 'chatgpt'
    profile['chatgpt']['stream'] = False
    profile['game_agent'] = {'enable': True, 'provider': 'mock', 'backend': 'mock',
        'stages': ['1-7'], 'max_runs_per_call': 2, 'session_run_limit': 4, 'step_seconds': 1}
    profile['api_port'] = 8182
    profile['database']['path'] = '.local/game-agent/events.db'
    profile['webui'].update(port=8181, title='大肥鱼 · 主播游戏工具 Mock 验证')
    profile['captions'].update(file_path='.local/game-agent/caption.txt',
                                raw_file_path='.local/game-agent/caption-raw.txt')
    with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as file:
        json.dump(profile, file, ensure_ascii=False, indent=2)
    print(f'已创建原项目 Mock 配置：{destination}')
    print('LUNA_CONFIG_PATH="$PWD/.local/game-agent/config.json" .venv/bin/python webui.py')


if __name__ == '__main__':
    main()
