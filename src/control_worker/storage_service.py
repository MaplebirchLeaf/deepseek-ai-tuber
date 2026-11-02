"""Original SQLite storage and portable snapshots, without a second memory store."""
from collections import deque
from pathlib import Path
import secrets
import threading
import time

from utils.memory_transfer import export_memories, inspect_memories
from utils.runtime_store import RuntimeStore
from utils.chat_message import callback_message


class PreviewConflict(ValueError):
    pass


class StorageService:
    def __init__(self, config, root, state_dir):
        self.config = config
        self.root = Path(root).resolve()
        self.state_dir = Path(state_dir)
        self.lock = threading.RLock()
        self.plans = {}
        self.transient = deque(maxlen=100)

    def _store(self):
        data = self.config.private()
        path = Path(data['database']['path'])
        path = path if path.is_absolute() else self.root / path
        if not path.is_file():
            raise FileNotFoundError('所选数据库不存在，未创建空数据库代替。')
        return RuntimeStore(path, self.root)

    def status(self):
        store = self._store()
        return {**store.stats(), 'database_path': store.db_file,
                'memory_counts': [{'character_id': role, 'channel': channel, 'count': count}
                                  for role, channel, count in store.memory_counts()]}

    def records(self, kind, limit):
        store = self._store()
        if kind == 'chat' and not self.config.private().get('runtime_storage', {}).get('enabled'):
            items = list(self.transient)[-limit:]
        else:
            items = store.tail_logs(limit) if kind == 'log' else store.history(kind, limit)
        return {'items': self.config.scrub(items)}

    def callback(self, payload):
        message = callback_message(payload)
        if message is None:
            return {'recorded': False}
        if self.config.private().get('runtime_storage', {}).get('enabled'):
            self._store().append('chat', data=message)
            return {'recorded': True}
        self.transient.append(message)
        return {'recorded': False, 'transient': True}

    def backup(self):
        target = self.state_dir / 'memory-backups' / f'events-{secrets.token_hex(12)}.db'
        self._store().backup(target)
        return {'database': str(target)}

    def export(self):
        target = self.state_dir / 'memory-backups' / f'memories-{secrets.token_hex(12)}.zip'
        return export_memories(self.config.path, target, root=self.root)

    @staticmethod
    def inspect(archive_path):
        return inspect_memories(archive_path)

    @staticmethod
    def restore(archive_path, destination):
        from tools.memory_transfer import restore_profile
        return restore_profile(archive_path, destination)

    def collect(self):
        return self._store().collect()

    def preview(self, category, days):
        with self.lock:
            self.plans = {token: item for token, item in self.plans.items() if item['plan']['expires_at'] >= time.time()}
            if len(self.plans) >= 32:
                self.plans.pop(next(iter(self.plans)))
            store = self._store()
            plan = store.preview(category, days)
            token = secrets.token_urlsafe(24)
            self.plans[token] = {'plan': plan, 'database': store.db_file,
                                 'revision': self.config.public()['revision']}
            return {'token': token, **{key: plan[key] for key in ('category', 'count', 'samples', 'expires_at')}}

    def clean(self, token, confirmed):
        if not confirmed:
            raise ValueError('请先核对预览并确认清理。')
        with self.lock:
            item = self.plans.pop(token, None)
            if item is None:
                raise PreviewConflict('清理预览不存在或已使用，请重新预览。')
            store = self._store()
            if item['database'] != store.db_file or item['revision'] != self.config.public()['revision']:
                raise PreviewConflict('预览后配置或数据库已变化，请重新预览。')
            try:
                return store.clean(item['plan'])
            except ValueError as error:
                raise PreviewConflict(str(error)) from None
