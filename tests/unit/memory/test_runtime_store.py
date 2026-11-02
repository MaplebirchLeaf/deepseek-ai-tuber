import json
import os
from pathlib import Path
import time

import pytest

from utils.runtime_store import RuntimeStore


@pytest.fixture
def store(tmp_path):
    return RuntimeStore(tmp_path / '.local/events.db', tmp_path)


def test_records_survive_restart_and_history_is_bounded(store):
    for n in range(8):
        store.append('chat', data={'content': str(n)})
    reopened = RuntimeStore(store.db_file, store.root)
    assert reopened.history('chat', 3) == [{'content': '5'}, {'content': '6'}, {'content': '7'}]


def test_preview_is_read_only_and_new_records_survive(store):
    store.append('log', 'old', created_at=1)
    plan = store.preview('log', 0)
    assert plan['count'] == 1
    assert store.stats()['records']['log'] == 1
    store.append('log', 'arrived after preview')
    result = store.clean(plan)
    assert result['deleted'] == 1
    assert store.tail_logs() == ['arrived after preview']
    with pytest.raises(ValueError):
        store.clean(plan)


def test_protected_media_and_legacy_business_tables_cannot_be_cleaned(store):
    folder = store.root / 'out'; folder.mkdir()
    for name in ('edge_tts_' + 'a' * 32 + '.mp3', 'my_song.mp3', 'edge_tts_user_song.mp3'):
        (folder / name).write_bytes(b'audio')
        store.register_media(folder / name)
    store.execute('CREATE TABLE integral (value INTEGER)')
    store.execute('INSERT INTO integral VALUES (8)')
    assert store.preview('speech', 0)['count'] == 1
    assert store.clean(store.preview('speech', 0))['deleted'] == 1
    assert (folder / 'my_song.mp3').exists()
    assert store.fetch_all('SELECT value FROM integral') == [(8,)]
    with pytest.raises(ValueError):
        store.preview('integral', 0)


def test_changed_media_and_symlinks_are_not_deleted(store):
    folder = store.root / 'out'; folder.mkdir()
    audio = folder / ('test_tone_' + 'a' * 32 + '.wav'); audio.write_bytes(b'audio')
    store.register_media(audio)
    plan = store.preview('speech', 0)
    audio.write_bytes(b'changed audio')
    with pytest.raises(ValueError):
        store.clean(plan)
    assert audio.exists()
    outside = store.root / 'outside.mp3'; outside.write_bytes(b'protected')
    audio.unlink(); audio.symlink_to(outside)
    with pytest.raises(ValueError):
        store.clean(plan)
    assert outside.read_bytes() == b'protected'


def test_reindexing_changed_media_invalidates_preview(store):
    folder = store.root / 'out'; folder.mkdir()
    audio = folder / ('test_tone_' + 'a' * 32 + '.wav'); audio.write_bytes(b'audio')
    store.register_media(audio)
    plan = store.preview('speech', 0)
    audio.write_bytes(b'edited by user')
    store.register_media(audio)
    with pytest.raises(ValueError):
        store.clean(plan)
    assert audio.read_bytes() == b'edited by user'


def test_legacy_log_import_is_lossless_and_idempotent(store):
    folder = store.root / 'log'; folder.mkdir()
    source = folder / 'log-old.txt'; source.write_bytes(b'first\xff\nsecond\n')
    store.collect()
    store.collect()
    assert store.fetch_all('SELECT content FROM runtime_archives') == [(source.read_bytes(),)]
    assert source.exists()


def test_expired_and_negative_previews_rejected(store):
    store.append('log', 'test', created_at=1)
    plan = store.preview('log', 0)
    plan['expires_at'] = time.time() - 1
    with pytest.raises(ValueError):
        store.clean(plan)
    with pytest.raises(ValueError):
        store.preview('log', -1)
