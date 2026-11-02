#!/usr/bin/env python3
"""Prepare a local profile; online Edge TTS requires explicit --speech opt-in."""
import json
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "src"))
DEST = ROOT / '.local/config.json'


def local_profile(original):
    def sanitize(value):
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, item in value.items():
            lower = key.lower()
            if lower in {'api_key', 'password', 'secret', 'cookie', 'cookies', 'token', 'access_token', 'refresh_token', 'authorization', 'appid', 'appkey', 'secret_key'}:
                result[key] = [] if isinstance(item, list) else ''
            elif lower == 'enable' or lower.endswith('_enable') or lower == 'auto_play':
                result[key] = False
            else:
                result[key] = sanitize(item)
        return result
    config = sanitize(original)
    config.update(platform='talk', chat_type='reread', audio_synthesis_type='test_tone',
                  api_ip='127.0.0.1', api_port=8082, before_prompt='', after_prompt='')
    config['test_tone'] = {}
    config['openai']['api_key'] = []
    config['webui'].update(ip='127.0.0.1', port=8081, auto_run=False, title='大肥鱼 · Linux 本地验证')
    config['talk'].update(key_listener_enable=False, direct_run_talk=False, device_index=None)
    config['play_audio'].update(enable=True, player='pygame', out_path='out/')
    config['captions'].update(enable=True, file_path='log/local-caption.txt', raw_file_path='log/local-caption-raw.txt')
    config['key_mapping']['img_path_trigger_type'] = '不启用'
    config['copywriting'].update(auto_play=False, config=[])
    config['coordination_program'] = []
    config['live2d']['name'] = 'DeepSeekChan'
    config['webui']['local_dir_to_endpoint']['enable'] = False
    config['filter']['voice_tmp_path_queue_min_start_play'] = 1
    config['database']['path'] = '.local/events.db'
    config['runtime_storage'] = {'enabled': False}
    config['local_qa']['text']['file_path'] = '.local/qa.json'
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--speech', action='store_true', help='显式切换为在线免费 Edge TTS，已有配置仅修改 TTS 选择和音色')
    parser.add_argument('--storage', action='store_true', help='启用本机 SQLite 记录和媒体索引，保留其他配置')
    args = parser.parse_args()
    DEST.parent.mkdir(exist_ok=True)
    exists = DEST.exists()
    if exists and not (args.speech or args.storage):
        raise SystemExit(f'已有本地配置，未覆盖：{DEST}')
    profile = json.loads(DEST.read_text(encoding='utf-8')) if exists else local_profile(json.loads((ROOT / 'configs/default.json').read_text(encoding='utf-8')))
    if args.speech:
        profile['audio_synthesis_type'] = 'edge-tts'
        profile['edge-tts'].update(voice='zh-CN-XiaoyiNeural', rate='+0%', volume='+0%', proxy='')
    if args.storage:
        profile['runtime_storage'] = {'enabled': True}
    with DEST.open('w' if exists else 'x', encoding='utf-8') as output:
        json.dump(profile, output, ensure_ascii=False, indent=2)
    if not exists:
        (DEST.parent / 'qa.json').write_text('[]\n', encoding='utf-8')
    DEST.chmod(0o600)
    status = '已启用本机 SQLite 记录' if args.storage else ('已启用在线 Edge TTS，合成文本会发送给微软服务' if args.speech else '已生成离线配置')
    print(f'{status}：{DEST}')
    print('LUNA_CONFIG_PATH="$PWD/.local/config.json" .venv/bin/python webui.py')


if __name__ == '__main__':
    main()
