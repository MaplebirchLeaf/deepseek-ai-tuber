"""Original SQLite backup safety remains independent of model adapters."""
import pytest
from utils.runtime_store import RuntimeStore


def test_sqlite_backup_preserves_records_and_refuses_overwrite(tmp_path):
    import pytest
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    store.append('chat', data={'content': '保留的真实数据'})
    target = tmp_path / 'backups/copy.db'
    store.backup(target)
    assert RuntimeStore(target, tmp_path).history('chat') == [{'content': '保留的真实数据'}]
    with pytest.raises(FileExistsError):
        store.backup(target)
