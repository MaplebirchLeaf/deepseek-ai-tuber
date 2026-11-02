"""Storage migration failures must never replace memories with an empty database."""
from contextlib import contextmanager
import json
import sqlite3
from types import SimpleNamespace

import pytest

from tools import prepare_runtime_storage as storage


@pytest.mark.parametrize('kind', ['missing', 'directory', 'symlink'])
def test_invalid_source_is_rejected_before_creating_target_or_writing_profile(tmp_path, kind):
    source = tmp_path / 'source.db'
    if kind == 'directory':
        source.mkdir()
    elif kind == 'symlink':
        real = tmp_path / 'real.db'
        with sqlite3.connect(real) as db:
            db.execute('CREATE TABLE original (value TEXT)')
        source.symlink_to(real)
    config = tmp_path / 'profile.json'
    config.write_text(json.dumps({'database': {'path': str(source)}}))
    before = config.read_bytes()
    target = tmp_path / 'new/private.db'
    with pytest.raises((FileNotFoundError, ValueError)):
        storage.prepare(config, target)
    assert config.read_bytes() == before
    assert not target.parent.exists()


@pytest.mark.parametrize('same', [False, True])
def test_existing_destination_including_source_is_never_modified(tmp_path, same):
    source = tmp_path / 'source.db'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE original (value TEXT)')
    target = source if same else tmp_path / 'existing.db'
    if not same:
        target.write_bytes(b'existing user data')
    config = tmp_path / 'profile.json'
    config.write_text(json.dumps({'database': {'path': str(source)}}))
    before_config, before_target = config.read_bytes(), target.read_bytes()
    with pytest.raises(FileExistsError):
        storage.prepare(config, target)
    assert config.read_bytes() == before_config and target.read_bytes() == before_target


@pytest.mark.parametrize('bad_check', [False, True])
def test_failed_copy_or_integrity_check_removes_only_new_target(tmp_path, monkeypatch, bad_check):
    source = tmp_path / 'source.db'
    if bad_check:
        with sqlite3.connect(source) as db:
            db.execute('CREATE TABLE original (value TEXT)')
        class InvalidStore:
            def __init__(self, _path): pass
            @contextmanager
            def connection(self):
                yield SimpleNamespace(execute=lambda _: SimpleNamespace(fetchone=lambda: ['not ok']))
        monkeypatch.setattr(storage, 'RuntimeStore', InvalidStore)
    else:
        source.write_bytes(b'corrupt source database')
    config = tmp_path / 'profile.json'
    config.write_text(json.dumps({'database': {'path': str(source)}}))
    before_config, before_source = config.read_bytes(), source.read_bytes()
    target = tmp_path / 'new/private.db'
    with pytest.raises((sqlite3.DatabaseError, ValueError)):
        storage.prepare(config, target)
    assert config.read_bytes() == before_config and source.read_bytes() == before_source
    assert not target.exists()
