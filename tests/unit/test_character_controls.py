"""Storage migration preserves independent character settings."""
import json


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
