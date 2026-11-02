#!/usr/bin/env python3
"""Prepare the original broadcaster for one explicit real API reply; never store a key here."""
import argparse
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from tools.prepare_linux_local import local_profile
from utils.character_memory import memory_settings


def api_test_profile(original, base_url, model):
    parsed = urlsplit(base_url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('请使用无凭据、无查询参数的 HTTPS API Base URL。')
    profile = local_profile(original)
    profile.update(chat_type='chatgpt', before_prompt='', after_prompt='')
    profile['openai'] = {'api': base_url.rstrip('/'), 'api_key': []}
    profile['chatgpt'].update(model=model, preset=(ROOT / "configs/personality.txt").read_text().strip(), stream=False, max_tokens=4096,
        request_limit=1, minimal_request=True, retry_unsupported_params=False)
    profile['chatgpt']['memory'] = memory_settings({'persist': True})
    profile['small_character'] = {'name': '小鲸鱼', 'preset': (ROOT / 'configs/characters/xiaofeiyu.txt').read_text().strip(),
                                  'memory': memory_settings({'persist': True})}
    profile['game_agent'] = {'enable': False}
    profile.setdefault('runtime_control', {})['start_paused'] = True
    profile['webui'].update(compact=True, title='大鲸鱼 · deepseek 本地测试')
    for category, cards in profile['webui']['show_card'].items():
        if isinstance(cards, dict):
            for key in cards: cards[key] = False
    for category, key in [('llm','chatgpt'), ('tts','edge-tts'), ('visual_body','live2d'),
                          ('common_config','play_audio'), ('common_config','log')]:
        profile['webui']['show_card'].setdefault(category, {})[key] = True
    profile['audio_synthesis_type'] = 'edge-tts'
    profile['web_captions_printer'].update(enable=True, api_ip_port='http://127.0.0.1:5500')
    profile['edge-tts'].update(voice='zh-CN-XiaoyiNeural', rate='+0%', volume='+0%', proxy='')
    profile['database']['path'] = str(Path.home() / '.local/share/deepseek-ai-tuber/events.db')
    profile['runtime_storage'] = {'enabled': True}
    profile['coordination_program'] = [{'enable': True, 'name': 'linux-stage',
        'executable': str(ROOT/'.venv/bin/python'), 'parameters': [str(ROOT/'tools/serve_linux_live2d.py')]}]
    profile['local_qa']['text']['file_path'] = '.local/api-test/qa.json'
    profile['captions'].update(file_path='.local/api-test/caption.txt', raw_file_path='.local/api-test/caption-raw.txt')
    return profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--model', default='')
    parser.add_argument('--config', type=Path, default=Path.home()/'.config/deepseek-ai-tuber/config.json')
    args = parser.parse_args()
    folder = ROOT / '.local/api-test'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    args.config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    profile = api_test_profile(json.loads((ROOT/'configs/default.json').read_text()), args.base_url, args.model)
    with os.fdopen(os.open(args.config, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), 'w') as file:
        json.dump(profile, file, ensure_ascii=False, indent=2)
    if not (folder/'qa.json').exists(): (folder/'qa.json').write_text('[]\n')
    print(f'已生成本机受保护配置：{args.config}。请在后台填写 Key 并搜索准确模型 ID，最多请求一条回复，不自动重试。')


if __name__ == '__main__':
    main()
