"""The offline profile must keep the original pipeline without cloud/platform calls."""
import asyncio
import json
import wave
from pathlib import Path

from tools.prepare_linux_local import local_profile
from utils.audio import Audio


def test_offline_profile_does_not_modify_original_or_leave_services_enabled():
    original = json.loads(Path('configs/default.json').read_text())
    before = json.dumps(original, sort_keys=True)
    profile = local_profile(original)
    assert json.dumps(original, sort_keys=True) == before
    assert profile['platform'] == 'talk'
    assert profile['chat_type'] == 'reread'
    assert profile['audio_synthesis_type'] == 'test_tone'
    assert profile['openai']['api_key'] == []
    for section in ['bgm', 'live2d', 'translate', 'choose_song', 'idle_time_task', 'web_captions_printer']:
        assert not profile[section]['enable']
    assert not profile['talk']['key_listener_enable']
    assert not profile['talk']['direct_run_talk']
    assert not profile['webui']['local_dir_to_endpoint']['enable']


def test_test_tone_uses_existing_synthesis_dispatch(tmp_path):
    profile = local_profile(json.loads(Path('configs/default.json').read_text()))
    profile['play_audio']['out_path'] = str(tmp_path)
    config_file = tmp_path / 'config.json'
    config_file.write_text(json.dumps(profile))
    audio = Audio(str(config_file), type=2)
    result = asyncio.run(audio.tts_handle({'tts_type': 'test_tone', 'data': {}, 'content': '本地验证'}))
    assert result['result']['code'] == 200
    path = result['result']['audio_path']
    with wave.open(path) as sound:
        assert sound.getnchannels() == 1
        assert sound.getsampwidth() == 2
        assert 1 <= sound.getnframes() / sound.getframerate() <= 3


def test_missing_model_directory_does_not_prevent_webui_start(tmp_path):
    from utils.common import Common
    assert Common().get_folder_names(str(tmp_path / 'models-not-installed')) == []


def test_storage_opt_in_preserves_existing_settings(tmp_path, monkeypatch):
    from tools import prepare_linux_local as prepare
    profile = local_profile(json.loads(Path('configs/default.json').read_text()))
    destination = tmp_path / 'config.json'
    destination.write_text(json.dumps(profile))
    monkeypatch.setattr(prepare, 'DEST', destination)
    monkeypatch.setattr('sys.argv', ['prepare_linux_local.py', '--storage'])
    prepare.main()
    updated = json.loads(destination.read_text())
    assert updated['runtime_storage']['enabled'] is True
    for key in profile.keys() - {'runtime_storage'}:
        assert updated[key] == profile[key]


def test_speech_opt_in_preserves_other_config_and_existing_qa(tmp_path, monkeypatch):
    from tools import prepare_linux_local as prepare
    profile = local_profile(json.loads(Path('configs/default.json').read_text()))
    profile['custom_setting'] = {'preserve': True}
    destination = tmp_path / 'config.json'
    destination.write_text(json.dumps(profile))
    qa = tmp_path / 'qa.json'
    qa.write_text('["user data"]')
    monkeypatch.setattr(prepare, 'DEST', destination)
    monkeypatch.setattr('sys.argv', ['prepare_linux_local.py', '--speech'])
    prepare.main()
    updated = json.loads(destination.read_text())
    assert updated['audio_synthesis_type'] == 'edge-tts'
    assert updated['edge-tts']['voice'] == 'zh-CN-XiaoyiNeural'
    assert qa.read_text() == '["user data"]'
    for key in profile.keys() - {'audio_synthesis_type', 'edge-tts'}:
        assert updated[key] == profile[key]
