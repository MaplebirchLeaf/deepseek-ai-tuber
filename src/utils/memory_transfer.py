"""Private, portable SQLite snapshots and credential-free character settings.

The complete database can contain private conversations and historical logs.
Media files are not included; their existing relative indexes remain in SQLite.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import zipfile

from project_paths import ROOT
from utils.character_memory import memory_settings

MEMBERS = {'events.db', 'characters.json', 'manifest.json'}
MEMORY_FIELDS = {'enabled', 'persist', 'max_turns', 'facts', 'quick_replies'}
SCHEMA_VERSION = 2
JSON_LIMIT = 1024 * 1024
DATABASE_LIMIT = 2 * 1024 ** 3
RUNTIME_COLUMNS = {
    'runtime_records': {'id': 'INTEGER', 'kind': 'TEXT', 'created_at': 'REAL', 'message': 'TEXT', 'data': 'TEXT'},
    'runtime_media': {'id': 'INTEGER', 'path': 'TEXT', 'kind': 'TEXT', 'bytes': 'INTEGER',
                      'mtime_ns': 'INTEGER', 'created_at': 'REAL', 'protected': 'INTEGER'},
    'runtime_archives': {'id': 'INTEGER', 'path': 'TEXT', 'sha256': 'TEXT', 'content': 'BLOB', 'created_at': 'REAL'},
    'runtime_cleanup': {'id': 'INTEGER', 'revision': 'INTEGER'},
    'conversation_turns': {'id': 'INTEGER', 'character_id': 'TEXT', 'channel': 'TEXT',
                           'session_id': 'TEXT', 'question': 'TEXT', 'answer': 'TEXT', 'created_at': 'REAL'},
}


def _new_target(path):
    path = Path(path).absolute()
    if path.exists():
        raise FileExistsError(f'目标已存在，未覆盖：{path}')
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError('目标路径不能包含符号链接。')
    return path


def _character(section, role):
    if not isinstance(section, dict) or not isinstance(section.get('preset', ''), str):
        raise ValueError('角色设置需要文本人设和记忆配置。')
    memory = section.get('memory')
    if memory is not None and not isinstance(memory, dict):
        raise ValueError('角色记忆配置必须是对象。')
    character_id, channel = section.get('character_id', role), section.get('channel', 'live')
    name = section.get('name', '大鲸鱼' if role == 'main' else '小鲸鱼')
    if not all(isinstance(value, str) for value in (name, character_id, channel)):
        raise ValueError('角色名称与角色、渠道标识必须是字符串，未替换或丢弃原值。')
    return {'preset': section.get('preset', ''), 'memory': memory_settings(memory),
            'name': name, 'character_id': character_id, 'channel': channel}


def _check_characters(value):
    if not isinstance(value, dict) or set(value) != {'main', 'pet'}:
        raise ValueError('记忆包角色结构无效。')
    for role, character in value.items():
        if not isinstance(character, dict) or set(character) != {'name', 'preset', 'memory', 'character_id', 'channel'}:
            raise ValueError('记忆包角色字段无效。')
        memory = character['memory']
        if (not isinstance(memory, dict) or set(memory) != MEMORY_FIELDS
                or type(memory['enabled']) is not bool or type(memory['persist']) is not bool
                or type(memory['max_turns']) is not int or not isinstance(memory['facts'], str)
                or _character(character, role) != character):
            raise ValueError('记忆包包含无效的记忆配置。')


def _fingerprint(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return {'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


def _check_runtime_schema(database):
    """Old business-only databases are valid; RuntimeStore creates missing tables.

    Existing runtime tables must already match the original writer's contract.
    quick_check alone cannot detect missing columns or incompatible constraints.
    """
    placeholders = ','.join('?' for _ in RUNTIME_COLUMNS)
    objects = database.execute(f'SELECT name,type FROM sqlite_master WHERE name IN ({placeholders})',
                               tuple(RUNTIME_COLUMNS)).fetchall()
    for name, kind in objects:
        if kind != 'table':
            raise ValueError(f'运行数据库结构不兼容：{name} 不是数据表。')
        columns = {row[1]: row for row in database.execute(f'PRAGMA table_info("{name}")')}
        for column, data_type in RUNTIME_COLUMNS[name].items():
            info = columns.get(column)
            key_position = 1 if column == 'id' else 0
            if (info is None or info[2].upper() != data_type
                    or info[5] != key_position or (column != 'id' and not info[3])):
                raise ValueError(f'运行数据库结构不兼容：{name}.{column}。')
        if any(info[5] for column, info in columns.items() if column != 'id'):
            raise ValueError(f'运行数据库结构不兼容：{name} 的主键。')
        if name in ('runtime_media', 'runtime_archives'):
            unique_path = False
            for index in database.execute(f'PRAGMA index_list("{name}")'):
                if not index[2] or index[4]:
                    continue
                quoted = '"' + index[1].replace('"', '""') + '"'
                if [row[2] for row in database.execute(f'PRAGMA index_info({quoted})')] == ['path']:
                    unique_path = True
                    break
            if not unique_path:
                raise ValueError(f'运行数据库结构不兼容：{name}.path 缺少唯一约束。')


def _database_counts(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
        database.execute('PRAGMA query_only=ON')
        if database.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('记忆数据库完整性检查失败。')
        _check_runtime_schema(database)
        tables = [row[0] for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        counts = {}
        for name in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = database.execute(f'SELECT COUNT(*) FROM {quoted}').fetchone()[0]
        memories = []
        if 'conversation_turns' in counts:
            memories = [{'character_id': role, 'channel': channel, 'count': count}
                for role, channel, count in database.execute('''SELECT character_id,channel,COUNT(*)
                    FROM conversation_turns GROUP BY character_id,channel ORDER BY character_id,channel''')]
    return counts, memories


def _summary(archive, manifest, memories):
    return {'archive': str(archive), 'schema_version': manifest['schema_version'],
            'created_at_utc': manifest['created_at_utc'], 'source_project': manifest['source_project'],
            'table_counts': manifest['table_counts'], 'memory_counts': memories,
            'media_files_included': False,
            'runtime_tables_to_create': sorted(set(RUNTIME_COLUMNS) - manifest['table_counts'].keys())}


def export_memories(config_path, archive_path, *, root=ROOT):
    """Snapshot all database tables and only the two characters' settings."""
    target = _new_target(archive_path)
    root = Path(root).resolve()
    config = json.loads(Path(config_path).read_text(encoding='utf-8'))
    database = Path(config['database']['path'])
    database = (database if database.is_absolute() else root / database).resolve()
    if not database.is_file():
        raise FileNotFoundError('原数据库不存在，未创建空数据库代替。')
    characters = {'main': _character(config.get('chatgpt', {}), 'main'),
                  'pet': _character(config.get('small_character', {}), 'pet')}
    with tempfile.TemporaryDirectory(prefix='dafeiyu-memory-') as temporary:
        folder = Path(temporary)
        snapshot = folder / 'events.db'
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as source, \
                closing(sqlite3.connect(snapshot)) as destination:
            source.backup(destination)
        counts, memories = _database_counts(snapshot)
        if snapshot.stat().st_size > DATABASE_LIMIT:
            raise ValueError('数据库超过便携包 2 GiB 上限，请保留原库并另做完整备份。')
        character_file = folder / 'characters.json'
        character_file.write_text(json.dumps(characters, ensure_ascii=False, indent=2), encoding='utf-8')
        if character_file.stat().st_size > JSON_LIMIT:
            raise ValueError('角色配置超过便携包 1 MiB 上限。')
        manifest = {'format': 'dafeiyu-memories', 'schema_version': SCHEMA_VERSION,
            'created_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'source_project': str(root), 'table_counts': counts,
            'files': {name: _fingerprint(folder / name) for name in ('events.db', 'characters.json')}}
        (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        if (folder / 'manifest.json').stat().st_size > JSON_LIMIT:
            raise ValueError('数据库清单超过便携包 1 MiB 上限。')
        package = folder / 'memory.zip'
        with zipfile.ZipFile(package, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(MEMBERS):
                archive.write(folder / name, arcname=name)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        created = False
        try:
            with target.open('xb') as output, package.open('rb') as source:
                created = True
                target.chmod(0o600)
                shutil.copyfileobj(source, output)
        except BaseException:
            if created:
                target.unlink(missing_ok=True)
            raise
    return _summary(target, manifest, memories)


@contextmanager
def _verified(archive_path):
    """Read fixed members into a private temporary directory; never extract paths."""
    archive_path = Path(archive_path).absolute()
    with tempfile.TemporaryDirectory(prefix='dafeiyu-memory-check-') as temporary:
        folder = Path(temporary)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                entries = archive.infolist()
                if len(entries) != len(MEMBERS) or {entry.filename for entry in entries} != MEMBERS:
                    raise ValueError('记忆包存在额外、重复或不安全的文件路径。')
                for entry in entries:
                    maximum = DATABASE_LIMIT if entry.filename == 'events.db' else JSON_LIMIT
                    if (entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16)
                            or entry.flag_bits & 1 or not 0 <= entry.file_size <= maximum):
                        raise ValueError('记忆包包含不支持的文件或文件过大。')
                manifest = json.loads(archive.read('manifest.json'))
                if (not isinstance(manifest, dict) or manifest.get('format') != 'dafeiyu-memories'
                        or type(manifest.get('schema_version')) is not int or manifest['schema_version'] != SCHEMA_VERSION
                        or not isinstance(manifest.get('created_at_utc'), str)
                        or not isinstance(manifest.get('source_project'), str)
                        or not isinstance(manifest.get('table_counts'), dict)
                        or not isinstance(manifest.get('files'), dict)
                        or set(manifest['files']) != MEMBERS - {'manifest.json'}):
                    raise ValueError('记忆包清单版本或结构无效。')
                if any(type(count) is not int or count < 0 for count in manifest['table_counts'].values()):
                    raise ValueError('记忆包表计数无效。')
                for name in ('events.db', 'characters.json'):
                    expected = manifest['files'][name]
                    if (not isinstance(expected, dict) or set(expected) != {'bytes', 'sha256'}
                            or type(expected['bytes']) is not int
                            or expected['bytes'] != archive.getinfo(name).file_size
                            or not isinstance(expected['sha256'], str) or len(expected['sha256']) != 64):
                        raise ValueError('记忆包文件校验信息无效。')
                    with archive.open(name) as source, (folder / name).open('xb') as output:
                        shutil.copyfileobj(source, output)
                    if _fingerprint(folder / name) != expected:
                        raise ValueError('记忆包文件校验失败。')
                (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
            _check_characters(json.loads((folder / 'characters.json').read_text(encoding='utf-8')))
            counts, memories = _database_counts(folder / 'events.db')
            if counts != manifest['table_counts']:
                raise ValueError('记忆数据库表计数与清单不一致。')
        except (zipfile.BadZipFile, sqlite3.Error, UnicodeError, RuntimeError, NotImplementedError) as error:
            raise ValueError('记忆包损坏或格式不受支持。') from error
        yield folder, _summary(archive_path, manifest, memories)


def inspect_memories(archive_path):
    """Verify hashes, SQLite integrity and counts without returning any dialogue."""
    with _verified(archive_path) as (_, summary):
        return summary


def restore_memories(archive_path, destination):
    """Restore only into a new directory; do not touch running configuration."""
    target = _new_target(destination)
    with _verified(archive_path) as (folder, summary):
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        target.mkdir(mode=0o700)
        try:
            for name in ('events.db', 'characters.json', 'manifest.json'):
                with (target / name).open('xb') as output, (folder / name).open('rb') as source:
                    (target / name).chmod(0o600)
                    shutil.copyfileobj(source, output)
        except BaseException:
            shutil.rmtree(target)
            raise
    return {'directory': str(target), 'database': str(target / 'events.db'),
            'characters': str(target / 'characters.json'), 'summary': summary}
