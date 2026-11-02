"""Opt-in local SQLite records and media catalog; no automatic deletion."""
from functools import lru_cache
from contextlib import closing
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
import time

from utils.db import SQLiteDB

from project_paths import ROOT
CATEGORIES = {'log', 'chat', 'exchange', 'speech', 'archive'}
GENERATED_AUDIO = re.compile(r'(?:edge_tts_(?:[0-9a-f]{32}|[0-9]+)\.mp3|test_tone_[0-9a-f]{32}\.wav)\Z')


class RuntimeStore(SQLiteDB):
    def __init__(self, path, root=ROOT):
        self.root = Path(root).resolve()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        super().__init__(str(path))
        with self.connection() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS runtime_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                    created_at REAL NOT NULL, message TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS runtime_record_age ON runtime_records(kind, created_at);
                CREATE TABLE IF NOT EXISTS runtime_media (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL, bytes INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
                    created_at REAL NOT NULL, protected INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS runtime_archives (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
                    sha256 TEXT NOT NULL, content BLOB NOT NULL, created_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS runtime_cleanup (id INTEGER PRIMARY KEY, revision INTEGER NOT NULL);
                INSERT OR IGNORE INTO runtime_cleanup VALUES (1, 0);
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    character_id TEXT NOT NULL, channel TEXT NOT NULL,
                    session_id TEXT NOT NULL, question TEXT NOT NULL,
                    answer TEXT NOT NULL, created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS conversation_scope ON
                    conversation_turns(character_id, channel, session_id, id);
            ''')
        path.chmod(0o600)

    def save_turn(self, character_id, channel, session_id, question, answer):
        self.execute('''INSERT INTO conversation_turns
            (character_id,channel,session_id,question,answer,created_at) VALUES (?,?,?,?,?,?)''',
            (character_id, channel, str(session_id), question, answer, time.time()))

    def conversation_history(self, character_id, channel, session_id, limit):
        rows = self.fetch_all('''SELECT question,answer FROM conversation_turns
            WHERE character_id=? AND channel=? AND session_id=? ORDER BY id DESC LIMIT ?''',
            (character_id, channel, str(session_id), min(max(int(limit), 1), 50)))
        return list(reversed(rows))

    def memory_counts(self):
        return self.fetch_all('''SELECT character_id,channel,COUNT(*)
            FROM conversation_turns GROUP BY character_id,channel''')

    def backup(self, target):
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            with self.connection() as source, closing(sqlite3.connect(target)) as destination:
                source.backup(destination)
                if destination.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('备份数据库完整性检查未通过，原库保留。')
        except BaseException:
            target.unlink(missing_ok=True)  # Only the copy exclusively created above.
            raise
        return target

    def append(self, kind, message='', data=None, created_at=None):
        if kind not in {'log', 'chat', 'exchange'}:
            raise ValueError('Unsupported record type')
        self.execute('INSERT INTO runtime_records(kind,created_at,message,data) VALUES (?,?,?,?)',
                     (kind, time.time() if created_at is None else created_at, message,
                      json.dumps(data, ensure_ascii=False)))

    def history(self, kind, limit=100):
        rows = self.fetch_all('SELECT data FROM runtime_records WHERE kind=? ORDER BY id DESC LIMIT ?',
                              (kind, min(max(int(limit), 1), 400)))
        return [json.loads(row[0]) for row in reversed(rows)]

    def tail_logs(self, limit=400):
        rows = self.fetch_all("SELECT substr(message,-2048) FROM runtime_records WHERE kind='log' ORDER BY id DESC LIMIT ?",
                              (min(max(int(limit), 1), 400),))
        return [row[0].rstrip() for row in reversed(rows)]

    def register_media(self, path):
        path = Path(path).absolute()
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(self.root):
            return
        relative = path.relative_to(self.root).as_posix()
        speech = path.parent == self.root / 'out' and bool(GENERATED_AUDIO.fullmatch(path.name))
        info = path.stat()
        self.execute('''INSERT INTO runtime_media(path,kind,bytes,mtime_ns,created_at,protected)
                     VALUES (?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                     bytes=excluded.bytes,mtime_ns=excluded.mtime_ns,created_at=excluded.created_at''',
                     (relative, 'speech' if speech else 'asset', info.st_size, info.st_mtime_ns,
                      info.st_mtime, int(not speech)))

    def collect(self):
        """Explicit legacy import: source files and user edits remain untouched."""
        for base in (self.root / 'out', self.root / 'Live2D/live2d-model'):
            if base.exists():
                for path in base.rglob('*'):
                    if path.suffix.lower() in {'.mp3', '.wav', '.ogg', '.flac', '.mp4', '.png', '.moc3'}:
                        self.register_media(path)
        sources = list((self.root / 'log').glob('log-*.txt')) + list((self.root / 'log').glob('comment-*.txt'))
        for pattern in ('*.log', '*.stdout', '*.stderr'):
            sources.extend((self.root / '.local').glob(pattern))
        for path in sources:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
                continue  # Large/in-use originals are never removed by importing.
            content = path.read_bytes()
            self.execute('''INSERT INTO runtime_archives(path,sha256,content,created_at) VALUES (?,?,?,?)
                         ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256,content=excluded.content,created_at=excluded.created_at
                         WHERE runtime_archives.sha256 != excluded.sha256''',
                         (path.relative_to(self.root).as_posix(), hashlib.sha256(content).hexdigest(),
                          content, path.stat().st_mtime))
        return self.stats()

    def stats(self):
        records = dict(self.fetch_all('SELECT kind,COUNT(*) FROM runtime_records GROUP BY kind'))
        media = self.fetch_all('SELECT protected,COUNT(*),COALESCE(SUM(bytes),0) FROM runtime_media GROUP BY protected')
        protected = {}
        tables = {row[0] for row in self.fetch_all("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ('danmu', 'entrance', 'gift', 'integral'):
            if name in tables:
                protected[name] = self.fetch_all(f'SELECT COUNT(*) FROM {name}')[0][0]
        return {'database_bytes': Path(self.db_file).stat().st_size, 'records': records,
                'media': media, 'archives': self.fetch_all('SELECT COUNT(*) FROM runtime_archives')[0][0],
                'protected_business_tables': protected}

    def _selection(self, category, cutoff, upper=None):
        if category not in CATEGORIES:
            raise ValueError('不允许清理此类型')
        if category == 'speech':
            table, where, args = 'runtime_media', "protected=0 AND kind='speech' AND created_at<=?", [cutoff]
        elif category == 'archive':
            table, where, args = 'runtime_archives', 'created_at<=?', [cutoff]
        else:
            table, where, args = 'runtime_records', 'kind=? AND created_at<=?', [category, cutoff]
        if upper is not None:
            where += ' AND id<=?'; args.append(upper)
        return table, where, args

    def preview(self, category, days):
        if not isinstance(days, int) or days < 0:
            raise ValueError('保留天数必须是非负整数')
        cutoff = time.time() - days * 86400
        table, where, args = self._selection(category, cutoff)
        count, upper = self.fetch_all(f'SELECT COUNT(*),COALESCE(MAX(id),0) FROM {table} WHERE {where}', args)[0]
        revision = self.fetch_all('SELECT revision FROM runtime_cleanup WHERE id=1')[0][0]
        plan = {'category': category, 'cutoff': cutoff, 'upper': upper, 'count': count,
                'revision': revision, 'expires_at': time.time() + 600}
        sample_column = 'path' if category in {'speech', 'archive'} else 'substr(message || data,1,120)'
        plan['samples'] = self.fetch_all(f'SELECT id,{sample_column} FROM {table} WHERE {where} AND id<=? ORDER BY id LIMIT 20', [*args, upper])
        if category in {'speech', 'archive'}:
            with self.connection() as conn:
                plan['fingerprint'] = self._fingerprint(conn, table, where, args)
        return plan

    @staticmethod
    def _fingerprint(conn, table, where, args):
        columns = 'id,path,bytes,mtime_ns' if table == 'runtime_media' else 'id,path,sha256'
        digest = hashlib.sha256()
        for row in conn.execute(f'SELECT {columns} FROM {table} WHERE {where} ORDER BY id', args):
            digest.update(json.dumps(row).encode())
        return digest.hexdigest()

    def clean(self, plan):
        if plan['expires_at'] < time.time():
            raise ValueError('预览已过期，请重新预览')
        table, where, args = self._selection(plan['category'], plan['cutoff'], plan['upper'])
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            revision = conn.execute('SELECT revision FROM runtime_cleanup WHERE id=1').fetchone()[0]
            count = conn.execute(f'SELECT COUNT(*) FROM {table} WHERE {where}', args).fetchone()[0]
            if revision != plan['revision'] or count != plan['count']:
                raise ValueError('数据已变化，请重新预览')
            if plan['category'] in {'speech', 'archive'} and self._fingerprint(conn, table, where, args) != plan['fingerprint']:
                raise ValueError('索引已变化，请重新预览')
            if plan['category'] == 'speech':
                files = conn.execute(f'SELECT path,bytes,mtime_ns FROM {table} WHERE {where}', args).fetchall()
                for relative, size, modified in files:
                    path = self.root / relative
                    if (path.parent != self.root / 'out' or path.is_symlink()
                            or not path.resolve().is_relative_to(self.root / 'out')
                            or not GENERATED_AUDIO.fullmatch(path.name)
                            or (path.exists() and (path.stat().st_size != size or path.stat().st_mtime_ns != modified))):
                        raise ValueError('音频文件已变化或不在清理范围，请重新登记并预览')
                for relative, _, _ in files:
                    (self.root / relative).unlink(missing_ok=True)
            conn.execute(f'DELETE FROM {table} WHERE {where}', args)
            conn.execute('UPDATE runtime_cleanup SET revision=revision+1 WHERE id=1')
            conn.commit()
        return {'deleted': count}


@lru_cache(maxsize=4)
def _configured_store(config_path):
    data = json.loads(Path(config_path).read_text(encoding='utf-8'))
    if not data.get('runtime_storage', {}).get('enabled', False):
        return None
    path = Path(data['database']['path'])
    return RuntimeStore(path if path.is_absolute() else ROOT / path)


def get_store():
    if os.environ.get('LUNA_CAPABILITY_WORKER') == '1':
        return None  # Rust exclusively owns durable memory; this worker is media only.
    config = os.environ.get('LUNA_CONFIG_PATH')
    return _configured_store(str(Path(config).resolve())) if config else None
