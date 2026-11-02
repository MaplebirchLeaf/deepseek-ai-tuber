import json
from pathlib import Path

import pytest

from utils.config_write import write_config


def test_config_save_keeps_previous_version_and_private_mode(tmp_path):
    path = tmp_path / 'config.json'
    path.write_text('{"preset":"原人设"}')
    backup = write_config(path, {'preset': '新配置'})
    assert json.loads(backup.read_text()) == {'preset': '原人设'}
    assert json.loads(path.read_text()) == {'preset': '新配置'}
    assert path.stat().st_mode & 0o777 == 0o600
    assert backup.stat().st_mode & 0o777 == 0o600


def test_failed_replace_preserves_original(monkeypatch, tmp_path):
    from utils import config_write
    path = tmp_path / 'config.json'
    path.write_text('{"preset":"原人设"}')
    def fail(*args):
        raise OSError('simulated disk failure')
    monkeypatch.setattr(config_write.os, 'replace', fail)
    with pytest.raises(OSError):
        write_config(path, {'preset': '新配置'})
    assert json.loads(path.read_text()) == {'preset': '原人设'}
