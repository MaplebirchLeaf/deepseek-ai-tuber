"""Backup failures use temporary databases and never leave misleading artifacts."""
from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest

from utils.runtime_store import RuntimeStore


@pytest.mark.parametrize('failure', ['copy', 'check'])
def test_failed_backup_cleans_its_target_and_preserves_source(tmp_path, monkeypatch, failure):
    source = tmp_path / 'source.db'
    store = RuntimeStore(source, tmp_path)
    store.save_turn('main', 'live', 'viewer', 'question', 'answer')
    before = source.read_bytes()
    if failure == 'copy':
        def failed_copy(_destination):
            raise sqlite3.OperationalError('simulated copy failure')
        @contextmanager
        def connection():
            yield SimpleNamespace(backup=failed_copy)
        monkeypatch.setattr(store, 'connection', connection)
    else:
        connect = sqlite3.connect
        class FailedCheck(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql == 'PRAGMA quick_check':
                    return SimpleNamespace(fetchone=lambda: ['simulated invalid copy'])
                return super().execute(sql, *args)
        monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: connect(*a, **kw, factory=FailedCheck))
    target = tmp_path / 'backups/new.db'
    with pytest.raises((sqlite3.OperationalError, ValueError)):
        store.backup(target)
    assert not target.exists() and source.read_bytes() == before


def test_existing_backup_is_never_overwritten_or_deleted(tmp_path):
    store = RuntimeStore(tmp_path / 'source.db', tmp_path)
    target = tmp_path / 'existing.db'
    target.write_bytes(b'previous user backup')
    with pytest.raises(FileExistsError):
        store.backup(target)
    assert target.read_bytes() == b'previous user backup'


def test_valid_backup_can_restore_both_character_histories(tmp_path):
    source = tmp_path / 'source.db'
    store = RuntimeStore(source, tmp_path)
    for role in ('main', 'pet'):
        store.save_turn(role, 'live', 'viewer', role + '-question', role + '-answer')
    before = source.read_bytes()
    target = tmp_path / 'backups/restored.db'
    assert store.backup(target) == target
    with sqlite3.connect(target) as restored:
        assert restored.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert restored.execute('SELECT character_id,question,answer FROM conversation_turns ORDER BY id').fetchall() == [
            ('main', 'main-question', 'main-answer'), ('pet', 'pet-question', 'pet-answer')]
    assert source.read_bytes() == before and target.stat().st_mode & 0o777 == 0o600
