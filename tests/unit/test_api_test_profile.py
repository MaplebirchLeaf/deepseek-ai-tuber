"""Actual-use profile must not activate unrelated services or hidden canned replies."""
import json
from pathlib import Path

from tools.prepare_api_test import api_test_profile
from utils.runtime_control import RuntimeControl


def test_public_default_starts_the_runtime_paused():
    public = json.loads(Path('configs/default.json').read_text())
    assert RuntimeControl(public.get('runtime_control') or {}).status()['mode'] == 'paused'


def test_prepared_test_profile_forces_pause_without_mutating_original_runtime_limits():
    original = json.loads(Path('configs/default.json').read_text())
    original['runtime_control'] = {'start_paused': False, 'max_pending': 3}
    profile = api_test_profile(original, 'https://example.test/v1', '')
    assert RuntimeControl(profile['runtime_control']).status()['mode'] == 'paused'
    assert profile['runtime_control']['max_pending'] == 3
    assert original['runtime_control']['start_paused'] is False


def test_api_profile_is_local_explicit_and_preserves_original():
    original = json.loads(Path('configs/default.json').read_text())
    before = json.dumps(original, sort_keys=True)
    profile = api_test_profile(original, 'https://example.test/v1', '')
    assert json.dumps(original, sort_keys=True) == before
    assert profile['openai'] == {'api': 'https://example.test/v1', 'api_key': []}
    assert profile['platform'] == 'talk' and profile['chat_type'] == 'chatgpt'
    assert profile['chatgpt']['request_limit'] == 1
    assert profile['chatgpt']['max_tokens'] == 4096
    assert profile['chatgpt']['minimal_request'] is True
    assert profile['chatgpt']['retry_unsupported_params'] is False
    assert RuntimeControl(profile.get('runtime_control') or {}).status()['mode'] == 'paused'
    assert profile['small_character']['name'] == '小鲸鱼'
    assert profile['small_character']['preset'] == Path('configs/characters/xiaofeiyu.txt').read_text().strip()
    assert profile['small_character']['preset'] != profile['chatgpt']['preset']
    assert profile['webui']['compact'] is True
    assert profile['web_captions_printer']['enable'] is True
    assert profile['runtime_storage']['enabled'] is True
    assert profile['chatgpt']['memory']['persist'] is True
    assert not profile['local_qa']['text']['enable']
    assert not profile['local_qa']['audio']['enable']
    assert not profile['game_agent']['enable']
    assert not profile['idle_time_task']['enable']
    assert profile['copywriting']['config'] == []
    assert '陈平安' not in profile['chatgpt']['preset']
