from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from nicegui import Client
from nicegui.page import page

from utils.config import Config
from webui_app.character_controls import build_character_controls


def test_character_form_saves_only_its_role_and_preserves_provider(tmp_path):
    original = {'openai': {'api': 'https://example.test/v1', 'api_key': ['unit-key']},
        'chatgpt': {'preset': '大鲸鱼原人设', 'model': 'mock', 'max_tokens': 4096, 'request_limit': 1},
        'small_character': {'preset': '小鲸鱼原人设', 'memory': {'facts': '小鲸鱼的偏好'}}}
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(original))
    client = Client(page('/character-unit-test'))
    try:
        with client:
            form = build_character_controls(Config(path), SimpleNamespace(is_url_check=lambda value: True))
        fields = {getattr(el, 'label', None): el for el in client.elements.values()}
        fields['大鲸鱼人设'].value = '只修改大鲸鱼'
        fields['大鲸鱼：快捷回答'].value = '晚安 => 明天见'
        saved = deepcopy(original)
        form.on_save(saved)
        assert saved['chatgpt']['preset'] == '只修改大鲸鱼'
        assert saved['small_character']['preset'] == '小鲸鱼原人设'
        assert saved['small_character']['memory']['facts'] == '小鲸鱼的偏好'
        assert saved['chatgpt']['memory']['quick_replies'] == {'晚安': '明天见'}
        assert saved['small_character']['memory']['quick_replies'] == {}
        assert saved['openai'] == original['openai']
        fields['小鲸鱼：快捷回答'].value = '缺少分隔符'
        untouched = deepcopy(original)
        with pytest.raises(ValueError):
            form.on_save(untouched)
        assert untouched == original
    finally:
        client.delete()


def test_storage_preparation_preserves_original_and_character_settings(tmp_path):
    import sqlite3
    from tools.prepare_runtime_storage import prepare
    original = tmp_path / 'old.db'
    with sqlite3.connect(original) as db:
        db.execute('CREATE TABLE gift (name TEXT)')
        db.execute('INSERT INTO gift VALUES (?)', ('保留的数据',))
    data = {'database': {'path': str(original)}, 'openai': {'api_key': ['unit-only']},
            'chatgpt': {'preset': '原人设'}, 'small_character': {'preset': '另一个人设'}}
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(data))
    target = tmp_path / 'private/events.db'
    before = original.read_bytes()
    prepare(config, target)
    saved = json.loads(config.read_text())
    assert saved['openai'] == data['openai']
    assert saved['chatgpt']['preset'] == '原人设'
    assert saved['small_character']['preset'] == '另一个人设'
    assert saved['runtime_storage']['enabled']
    assert original.read_bytes() == before
    with sqlite3.connect(target) as db:
        assert db.execute('SELECT * FROM gift').fetchall() == [('保留的数据',)]
