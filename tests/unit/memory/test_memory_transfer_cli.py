"""Restored role scopes recover original SQLite turns without a model adapter."""
import json

import pytest

from utils.runtime_store import RuntimeStore


def test_restored_profile_keeps_both_roles_and_recovers_conversations(tmp_path):
    from tools.memory_transfer import restore_profile
    from utils.memory_transfer import export_memories

    source = RuntimeStore(tmp_path / 'source.db', tmp_path)
    source.save_turn('bigfish-01', 'offline:bilibili', 'owner', '搬家前的问题', '搬家前的回答')
    source.save_turn('littlefish-01', 'qq:bot', 'owner', '只属于小肥鱼', '小肥鱼的回答')
    memory = {'enabled': True, 'persist': True, 'max_turns': 12,
              'facts': '重要的共同经历', 'quick_replies': {'晚安': '明天见'}}
    config = tmp_path / 'source.json'
    config.write_text(json.dumps({'database': {'path': source.db_file},
        'openai': {'api_key': ['CURRENT_KEY_MUST_NOT_MIGRATE']},
        'chatgpt': {'preset': '大肥鱼的人设', 'memory': memory,
                    'character_id': 'bigfish-01', 'channel': 'offline:bilibili'},
        'small_character': {'preset': '小肥鱼的人设', 'memory': memory,
                            'character_id': 'littlefish-01', 'channel': 'qq:bot'}}), encoding='utf-8')
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=tmp_path)
    restored = restore_profile(archive, tmp_path / 'new-computer')
    profile = json.loads((tmp_path / 'new-computer/profile.json').read_text())
    assert restored['config'] == str(tmp_path / 'new-computer/profile.json')
    assert profile['chatgpt']['preset'] == '大肥鱼的人设'
    assert profile['small_character']['preset'] == '小肥鱼的人设'
    assert profile['small_character']['memory'] == memory
    assert profile['openai']['api_key'] == []
    assert 'CURRENT_KEY_MUST_NOT_MIGRATE' not in json.dumps(profile)
    assert profile['runtime_control']['start_paused'] is True
    assert profile['audio_synthesis_type'] == 'test_tone'
    assert not profile['game_agent']['enable']
    assert not profile['music_agent']['enable']
    assert profile['database']['path'] == str(tmp_path / 'new-computer/events.db')
    assert (tmp_path / 'new-computer/profile.json').stat().st_mode & 0o777 == 0o600
    store = RuntimeStore(profile['database']['path'], tmp_path / 'new-computer')
    for section, character_id, channel, expected in [
        ('chatgpt', 'bigfish-01', 'offline:bilibili', [('搬家前的问题', '搬家前的回答')]),
        ('small_character', 'littlefish-01', 'qq:bot', [('只属于小肥鱼', '小肥鱼的回答')]),
    ]:
        restored_role = profile[section]
        assert (restored_role['character_id'], restored_role['channel']) == (character_id, channel)
        assert store.conversation_history(
            restored_role['character_id'], restored_role['channel'], 'owner',
            restored_role['memory']['max_turns']) == expected
        assert store.conversation_history(character_id, channel, 'another-owner', 12) == []
    columns = 'id,character_id,channel,session_id,question,answer,created_at'
    assert store.fetch_all(f'SELECT {columns} FROM conversation_turns ORDER BY id') == \
        source.fetch_all(f'SELECT {columns} FROM conversation_turns ORDER BY id')


def test_cli_failure_leaves_existing_destination_untouched(tmp_path, capsys):
    from tools.memory_transfer import main

    target = tmp_path / 'existing'
    target.mkdir()
    original = target / 'events.db'
    original.write_bytes(b'keep this original')
    assert main(['restore', str(tmp_path / 'absent.zip'), '--destination', str(target)]) == 1
    assert original.read_bytes() == b'keep this original'
    assert 'Traceback' not in capsys.readouterr().err


def test_profile_write_failure_removes_only_the_new_restore(tmp_path, monkeypatch):
    from tools import memory_transfer as cli
    from utils.memory_transfer import export_memories, inspect_memories

    source = RuntimeStore(tmp_path / 'source.db', tmp_path)
    source.save_turn('main', 'live', 'owner', '必须保留', '保留的回答')
    config = tmp_path / 'source.json'
    config.write_text(json.dumps({'database': {'path': source.db_file}}), encoding='utf-8')
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=tmp_path)

    def fail(_descriptor):
        raise OSError('simulated storage failure')

    monkeypatch.setattr(cli.os, 'fsync', fail)
    destination = tmp_path / 'new-computer'
    with pytest.raises(OSError):
        cli.restore_profile(archive, destination)
    assert not destination.exists()
    assert source.conversation_history('main', 'live', 'owner', 12) == [('必须保留', '保留的回答')]
    assert inspect_memories(archive)['table_counts']['conversation_turns'] == 1
