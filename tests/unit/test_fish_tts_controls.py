"""The existing sound page saves Fish settings without generating any audio."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from nicegui import Client
from nicegui.page import page

from utils.config import Config
from webui_app.config_store import update_config
from webui_app.fields import value_text
from webui_app.pages.tts import build_tts_tab


@pytest.fixture
def sound_form(tmp_path, monkeypatch, request):
    monkeypatch.delenv('FISH_API_KEY', raising=False)
    settings = getattr(request, 'param', {})
    original = {
        'audio_synthesis_type': settings.get('provider', 'edge-tts'),
        'webui': {'compact': settings.get('compact', True), 'show_card': {'tts': {'edge-tts': True}}},
        'edge-tts': {'voice': 'zh-CN-XiaoxiaoNeural', 'rate': '+0%', 'volume': '+0%', 'proxy': ''},
        'small_character': {'name': '小鲸鱼', 'preset': '小鲸鱼的人设', 'speech': {
            'voice': 'zh-CN-XiaoyiNeural', 'rate': '+8%', 'volume': '-5%'}},
        'fish_audio': {},
    }
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(original), encoding='utf-8')
    config = Config(path)
    calls = []

    async def synthesize(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('Saving settings must not synthesize speech')

    client = Client(page('/fish-sound-unit-test'))
    try:
        with client:
            form = build_tts_tab(config, SimpleNamespace(),
                SimpleNamespace(audio_synthesis_use_local_config=synthesize), '', '', '', '')
        fields = {getattr(el, 'label', None): el for el in client.elements.values()}

        def save():
            data = update_config(form.mapping, config, deepcopy(original), None)
            if form.on_save:
                form.on_save(data)
            return data

        yield fields, save, calls, original, path
    finally:
        client.delete()


def test_fish_settings_save_in_original_sound_page_and_preserve_pet(sound_form):
    fields, save, calls, original, path = sound_form
    key = fields['Fish API Key']
    assert key.is_secret
    assert key._props['type'] == 'password'
    key.value = 'unit-fish-key'
    assert value_text(key) == '••••（已填写）'
    fields['大鲸鱼语音服务'].value = 'fish_audio'
    fields['Fish 语速'].value = 1.15
    saved = save()
    assert saved['audio_synthesis_type'] == 'fish_audio'
    assert saved['fish_audio'] == {'api_key': 'unit-fish-key',
        'reference_id': 'fe50cdf3040449298470d58ff0991e1d',
        'model': 's2.1-pro-free', 'speed': 1.15}
    assert saved['small_character'] == original['small_character']
    assert calls == []
    assert json.loads(path.read_text()) == original


def test_fish_parameters_can_be_saved_before_key_without_switching_main_voice(sound_form):
    fields, save, calls, _, _ = sound_form
    fields['Fish 音色 ID'].value = '  unit-voice-id  '
    saved = save()
    assert saved['audio_synthesis_type'] == 'edge-tts'
    assert saved['fish_audio']['reference_id'] == 'unit-voice-id'
    assert saved['fish_audio']['model'] == 's2.1-pro-free'
    assert calls == []


def test_switching_main_voice_to_fish_without_key_is_a_clear_error(sound_form):
    fields, save, calls, _, _ = sound_form
    fields['大鲸鱼语音服务'].value = 'fish_audio'
    with pytest.raises(ValueError, match='Fish API Key'):
        save()
    assert calls == []


def test_existing_environment_key_can_enable_fish_without_copying_it_to_config(sound_form, monkeypatch):
    fields, save, calls, _, _ = sound_form
    monkeypatch.setenv('FISH_API_KEY', 'unit-environment-key')
    fields['大鲸鱼语音服务'].value = 'fish_audio'
    saved = save()
    assert saved['audio_synthesis_type'] == 'fish_audio'
    assert saved['fish_audio']['api_key'] == ''
    assert calls == []


@pytest.mark.parametrize('sound_form', [{'compact': False}], indirect=True)
def test_noncompact_preview_selection_does_not_switch_saved_main_provider(sound_form):
    fields, save, calls, _, _ = sound_form
    fields['语音合成'].value = 'fish_audio'
    assert save()['audio_synthesis_type'] == 'edge-tts'
    assert calls == []


@pytest.mark.parametrize('sound_form', [{'provider': 'test_tone'}], indirect=True)
def test_existing_other_provider_is_preserved_in_compact_choices(sound_form):
    fields, save, calls, _, _ = sound_form
    assert set(fields['大鲸鱼语音服务'].options) == {'fish_audio', 'edge-tts', 'none', 'test_tone'}
    assert save()['audio_synthesis_type'] == 'test_tone'
    assert calls == []


def test_compact_provider_choices_are_limited_to_used_services(sound_form):
    fields, _, _, _, _ = sound_form
    assert set(fields['大鲸鱼语音服务'].options) == {'fish_audio', 'edge-tts', 'none'}
    assert set(fields['Fish 模型'].options) == {'s2.1-pro-free'}
    assert fields['Fish 模型']._props['disable'] is True


@pytest.mark.parametrize('speed', [None, 0.4, 2.1, float('nan')])
def test_invalid_fish_speed_cannot_be_saved(sound_form, speed):
    fields, save, _, _, _ = sound_form
    with pytest.raises(ValueError, match='Fish 语速|NaN'):
        fields['Fish 语速'].value = speed
        save()
