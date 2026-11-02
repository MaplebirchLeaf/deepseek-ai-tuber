"""Portable memory packages use temporary databases and never the user's data."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest

from utils.memory_transfer import export_memories, inspect_memories, restore_memories
from utils.runtime_store import RuntimeStore


@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    database = root / 'data/events.db'
    store = RuntimeStore(database, root=root)
    writer = sqlite3.connect(database)
    writer.execute('PRAGMA journal_mode=WAL')
    writer.execute('PRAGMA wal_autocheckpoint=0')
    writer.execute('CREATE TABLE gift (username TEXT, amount INTEGER)')
    writer.execute('INSERT INTO gift VALUES (?,?)', ('viewer', 7))
    writer.commit()
    for role, channel in [('main', 'live'), ('main', 'qq'), ('pet', 'live')]:
        store.save_turn(role, channel, 'private-session', 'private-question', 'private-answer')
    config = root / 'config.json'
    config.write_text(json.dumps({
        'database': {'path': 'data/events.db'},
        'openai': {'api_key': 'DO-NOT-PACK-THIS-KEY', 'api': 'https://private.example'},
        'chatgpt': {'preset': 'main-persona', 'model': 'private-model',
                    'memory': {'enabled': True, 'persist': True, 'max_turns': 12,
                               'facts': 'private-facts', 'quick_replies': {'hello': 'hi'}}},
        'small_character': {'preset': 'pet-persona', 'voice_key': 'OTHER-SECRET',
                            'memory': {'persist': True, 'max_turns': 4}},
    }), encoding='utf-8')
    try:
        yield root, database, config, store
    finally:
        writer.close()


def rewrite(archive, change):
    with zipfile.ZipFile(archive) as package:
        members = {name: package.read(name) for name in package.namelist()}
    change(members)
    with zipfile.ZipFile(archive, 'w') as package:
        for name, value in members.items():
            package.writestr(name, value)


def test_export_captures_wal_and_only_character_config(source, tmp_path):
    root, database, config, store = source
    assert Path(str(database) + '-wal').is_file()
    archive = tmp_path / 'memory.zip'
    result = export_memories(config, archive, root=root)
    assert result['archive'] == str(archive)
    assert archive.stat().st_mode & 0o777 == 0o600
    with zipfile.ZipFile(archive) as package:
        assert set(package.namelist()) == {'events.db', 'characters.json', 'manifest.json'}
        characters = json.loads(package.read('characters.json'))
        assert characters['main']['name'] == '大鲸鱼'
        assert characters['pet']['name'] == '小鲸鱼'
        assert characters['main']['preset'] == 'main-persona'
        assert characters['main']['character_id'] == 'main'
        assert characters['pet']['character_id'] == 'pet'
        assert characters['pet']['channel'] == 'live'
        assert characters['pet']['memory']['max_turns'] == 4
        assert characters['main']['memory']['quick_replies'] == {'hello': 'hi'}
        all_bytes = b''.join(package.read(name) for name in package.namelist())
        assert b'DO-NOT-PACK-THIS-KEY' not in all_bytes
        assert b'OTHER-SECRET' not in all_bytes
        assert b'private-model' not in all_bytes
    info = inspect_memories(archive)
    assert info['table_counts']['gift'] == 1
    assert info['table_counts']['conversation_turns'] == 3
    assert info['memory_counts'] == [
        {'character_id': 'main', 'channel': 'live', 'count': 1},
        {'character_id': 'main', 'channel': 'qq', 'count': 1},
        {'character_id': 'pet', 'channel': 'live', 'count': 1},
    ]
    assert 'private-question' not in json.dumps(info)
    assert 'private-session' not in json.dumps(info)
    assert 'private-facts' not in json.dumps(info)
    assert store.memory_counts() == [('main', 'live', 1), ('main', 'qq', 1), ('pet', 'live', 1)]


def test_restore_is_new_directory_and_keeps_business_and_memories(source, tmp_path):
    root, database, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    destination = tmp_path / 'new-computer'
    result = restore_memories(archive, destination)
    assert Path(result['database']) == destination / 'events.db'
    assert Path(result['characters']) == destination / 'characters.json'
    with closing(sqlite3.connect(result['database'])) as restored, closing(sqlite3.connect(database)) as original:
        assert restored.execute('PRAGMA quick_check').fetchall() == [('ok',)]
        for table in ('gift', 'conversation_turns'):
            assert restored.execute(f'SELECT * FROM {table}').fetchall() == original.execute(f'SELECT * FROM {table}').fetchall()
    assert json.loads(Path(result['characters']).read_text())['pet']['preset'] == 'pet-persona'
    assert (destination / 'events.db').stat().st_mode & 0o777 == 0o600


def test_existing_targets_and_symlinks_are_never_overwritten(source, tmp_path):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    archive.write_bytes(b'existing')
    with pytest.raises(FileExistsError):
        export_memories(config, archive, root=root)
    assert archive.read_bytes() == b'existing'
    link = tmp_path / 'linked.zip'
    link.symlink_to(tmp_path / 'missing.zip')
    with pytest.raises((ValueError, FileExistsError)):
        export_memories(config, link, root=root)
    archive.unlink()
    export_memories(config, archive, root=root)
    existing = tmp_path / 'existing'
    existing.mkdir()
    marker = existing / 'keep.txt'
    marker.write_text('keep')
    with pytest.raises(FileExistsError):
        restore_memories(archive, existing)
    assert marker.read_text() == 'keep'
    directory_link = tmp_path / 'linked-directory'
    directory_link.symlink_to(existing, target_is_directory=True)
    with pytest.raises((ValueError, FileExistsError)):
        restore_memories(archive, directory_link)
    parent_link = tmp_path / 'linked-parent'
    parent_link.symlink_to(existing, target_is_directory=True)
    with pytest.raises(ValueError):
        restore_memories(archive, parent_link / 'child')
    assert not (existing / 'child').exists()


def test_hash_tampering_does_not_leave_a_restore_directory(source, tmp_path):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    rewrite(archive, lambda entries: entries.__setitem__('characters.json', b'{}'))
    with pytest.raises(ValueError, match='校验|hash|checksum'):
        inspect_memories(archive)
    destination = tmp_path / 'restore'
    with pytest.raises(ValueError):
        restore_memories(archive, destination)
    assert not destination.exists()


@pytest.mark.parametrize('name', ['../escape.txt', '/absolute.txt', 'extra.txt'])
def test_unexpected_members_cannot_escape(source, tmp_path, name):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    with zipfile.ZipFile(archive, 'a') as package:
        package.writestr(name, b'bad')
    destination = tmp_path / 'restore'
    with pytest.raises(ValueError):
        restore_memories(archive, destination)
    assert not destination.exists()
    assert not (tmp_path / 'escape.txt').exists()


def test_duplicate_member_is_rejected(source, tmp_path):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    with zipfile.ZipFile(archive, 'a') as package, pytest.warns(UserWarning, match='Duplicate'):
        package.writestr('events.db', b'bad')
    with pytest.raises(ValueError):
        inspect_memories(archive)


def test_invalid_database_with_a_matching_hash_is_rejected(source, tmp_path):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    def corrupt(entries):
        entries['events.db'] = b'not sqlite'
        manifest = json.loads(entries['manifest.json'])
        manifest['files']['events.db'] = {'bytes': len(entries['events.db']),
            'sha256': hashlib.sha256(entries['events.db']).hexdigest()}
        entries['manifest.json'] = json.dumps(manifest).encode()
    rewrite(archive, corrupt)
    with pytest.raises(ValueError):
        restore_memories(archive, tmp_path / 'restore')
    assert not (tmp_path / 'restore').exists()


@pytest.mark.parametrize('field,value', [('schema_version', 99), ('table_counts', {'gift': 999})])
def test_manifest_version_and_counts_are_verified(source, tmp_path, field, value):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    def corrupt(entries):
        manifest = json.loads(entries['manifest.json'])
        manifest[field] = value
        entries['manifest.json'] = json.dumps(manifest).encode()
    rewrite(archive, corrupt)
    with pytest.raises(ValueError):
        inspect_memories(archive)


def test_extra_character_fields_are_rejected_even_with_valid_hash(source, tmp_path):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    def corrupt(entries):
        characters = json.loads(entries['characters.json'])
        characters['main']['api_key'] = 'must-not-restore'
        entries['characters.json'] = json.dumps(characters).encode()
        manifest = json.loads(entries['manifest.json'])
        manifest['files']['characters.json'] = {'bytes': len(entries['characters.json']),
            'sha256': hashlib.sha256(entries['characters.json']).hexdigest()}
        entries['manifest.json'] = json.dumps(manifest).encode()
    rewrite(archive, corrupt)
    with pytest.raises(ValueError):
        restore_memories(archive, tmp_path / 'restore')
    assert not (tmp_path / 'restore').exists()


def test_restore_copy_failure_removes_only_its_new_directory(source, tmp_path, monkeypatch):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    original_open = Path.open
    destination = tmp_path / 'restore'
    def fail(path, mode='r', *args, **kwargs):
        if path == destination / 'characters.json' and mode == 'xb':
            raise OSError('simulated disk failure')
        return original_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', fail)
    with pytest.raises(OSError, match='simulated'):
        restore_memories(archive, destination)
    assert not destination.exists()
    assert archive.is_file()


def test_custom_character_and_channel_restore_persisted_history(source, tmp_path):
    root, _, config_path, store = source
    config = json.loads(config_path.read_text())
    scopes = {'main': ('fish-owner-001', 'offline:local'), 'pet': ('fish-helper-002', 'qq:private')}
    for role, section in [('main', 'chatgpt'), ('pet', 'small_character')]:
        character_id, channel = scopes[role]
        config[section].update(character_id=character_id, channel=channel, name=f'{role} 自定义显示名')
        store.save_turn(character_id, channel, 'same-viewer', f'{role}-question', f'{role}-answer')
    config_path.write_text(json.dumps(config))
    archive = tmp_path / 'memory.zip'
    assert export_memories(config_path, archive, root=root)['schema_version'] == 2
    restored = restore_memories(archive, tmp_path / 'restore')
    new_store = RuntimeStore(restored['database'], root=tmp_path / 'restore')
    characters = json.loads(Path(restored['characters']).read_text())
    for role, (character_id, channel) in scopes.items():
        assert characters[role]['name'] == f'{role} 自定义显示名'
        assert characters[role]['character_id'] == character_id
        assert characters[role]['channel'] == channel
        assert new_store.conversation_history(
            characters[role]['character_id'], characters[role]['channel'],
            'same-viewer', characters[role]['memory']['max_turns']) == [
            (f'{role}-question', f'{role}-answer'),
        ]
        assert new_store.conversation_history(character_id, channel, 'another-viewer', 50) == []
    columns = 'id,character_id,channel,session_id,question,answer,created_at'
    assert new_store.fetch_all(f'SELECT {columns} FROM conversation_turns ORDER BY id') == \
        store.fetch_all(f'SELECT {columns} FROM conversation_turns ORDER BY id')


@pytest.mark.parametrize('definition', [
    # A healthy SQLite file can still omit a column the existing loader needs.
    'id INTEGER PRIMARY KEY, character_id TEXT NOT NULL, channel TEXT NOT NULL, '
    'question TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL',
    'id INTEGER PRIMARY KEY, character_id TEXT NOT NULL, channel TEXT NOT NULL, '
    'session_id TEXT, question TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL',
    'id INTEGER, character_id TEXT NOT NULL, channel TEXT NOT NULL, '
    'session_id TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL',
])
def test_incompatible_memory_schema_does_not_produce_a_package(source, tmp_path, definition):
    root, database, config_path, _ = source
    with closing(sqlite3.connect(database)) as connection:
        connection.execute('DROP TABLE conversation_turns')
        connection.execute(f'CREATE TABLE conversation_turns ({definition})')
        connection.commit()
        assert connection.execute('PRAGMA quick_check').fetchall() == [('ok',)]
    archive = tmp_path / 'memory.zip'
    with pytest.raises(ValueError, match='结构|schema'):
        export_memories(config_path, archive, root=root)
    assert not archive.exists()


def test_legacy_business_database_gets_memory_tables_only_when_started(tmp_path):
    database = tmp_path / 'legacy.db'
    with closing(sqlite3.connect(database)) as connection:
        connection.execute('CREATE TABLE gift (name TEXT, amount INTEGER)')
        connection.execute("INSERT INTO gift VALUES ('keep', 7)")
        connection.commit()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'database': {'path': str(database)}}))
    archive = tmp_path / 'legacy.zip'
    exported = export_memories(config, archive, root=tmp_path)
    assert exported['table_counts'] == {'gift': 1}
    assert exported['memory_counts'] == []
    assert 'conversation_turns' in exported['runtime_tables_to_create']
    restored = restore_memories(archive, tmp_path / 'new-computer')
    with closing(sqlite3.connect(restored['database'])) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='conversation_turns'").fetchall() == []
    started = RuntimeStore(restored['database'], root=tmp_path / 'new-computer')
    assert started.fetch_all('SELECT * FROM gift') == [('keep', 7)]
    assert started.memory_counts() == []


def test_incompatible_schema_is_rejected_even_after_hashes_are_updated(source, tmp_path):
    root, _, config, _ = source
    archive = tmp_path / 'memory.zip'
    export_memories(config, archive, root=root)
    malformed = tmp_path / 'malformed.db'
    with closing(sqlite3.connect(malformed)) as connection:
        connection.execute('''CREATE TABLE conversation_turns (id INTEGER PRIMARY KEY,
            character_id TEXT NOT NULL, channel TEXT NOT NULL, question TEXT NOT NULL,
            answer TEXT NOT NULL, created_at REAL NOT NULL)''')
        connection.commit()
    def corrupt(entries):
        entries['events.db'] = malformed.read_bytes()
        manifest = json.loads(entries['manifest.json'])
        manifest['files']['events.db'] = {'bytes': len(entries['events.db']),
            'sha256': hashlib.sha256(entries['events.db']).hexdigest()}
        manifest['table_counts'] = {'conversation_turns': 0}
        entries['manifest.json'] = json.dumps(manifest).encode()
    rewrite(archive, corrupt)
    with pytest.raises(ValueError, match='结构|schema'):
        inspect_memories(archive)
    destination = tmp_path / 'restore'
    with pytest.raises(ValueError, match='结构|schema'):
        restore_memories(archive, destination)
    assert not destination.exists()


def test_existing_runtime_media_requires_its_upsert_unique_key(source, tmp_path):
    root, database, config, _ = source
    with closing(sqlite3.connect(database)) as connection:
        connection.execute('DROP TABLE runtime_media')
        connection.execute('''CREATE TABLE runtime_media (id INTEGER PRIMARY KEY,
            path TEXT NOT NULL, kind TEXT NOT NULL, bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL, created_at REAL NOT NULL, protected INTEGER NOT NULL)''')
        connection.commit()
    with pytest.raises(ValueError, match='唯一约束'):
        export_memories(config, tmp_path / 'memory.zip', root=root)
    assert not (tmp_path / 'memory.zip').exists()
