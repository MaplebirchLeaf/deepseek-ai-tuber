"""CLI selection doubles never open profiles, databases or paid providers."""
from pathlib import Path
import sys

import pytest

from tools import memory_transfer, prepare_runtime_storage, verify_music_agent


@pytest.mark.parametrize('environment,explicit', [(False, False), (True, False), (True, True)])
def test_storage_cli_uses_selected_new_profile_and_database_without_touching_them(
        tmp_path, monkeypatch, environment, explicit):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.delenv('LUNA_CONFIG_PATH', raising=False)
    if environment:
        monkeypatch.setenv('LUNA_CONFIG_PATH', str(tmp_path / 'environment.json'))
    argv = ['prepare-runtime-storage']
    if explicit:
        argv += ['--config', str(tmp_path / 'explicit.json'), '--database', str(tmp_path / 'explicit.db')]
    monkeypatch.setattr(sys, 'argv', argv)
    selected = []
    monkeypatch.setattr(prepare_runtime_storage, 'prepare', lambda config, database:
                        selected.append((config, database)) or {'prepared': False})
    prepare_runtime_storage.main()
    expected = (tmp_path / 'explicit.json' if explicit else tmp_path / 'environment.json'
                if environment else tmp_path / '.config/deepseek-ai-tuber/config.json')
    database = tmp_path / ('explicit.db' if explicit else '.local/share/deepseek-ai-tuber/events.db')
    assert selected == [(expected, database)]
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize('environment,explicit', [(False, False), (True, False), (True, True)])
def test_memory_export_uses_selected_profile_and_new_backup_directory(
        tmp_path, monkeypatch, environment, explicit):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.delenv('LUNA_CONFIG_PATH', raising=False)
    if environment:
        monkeypatch.setenv('LUNA_CONFIG_PATH', str(tmp_path / 'environment.json'))
    argv = ['export']
    if explicit:
        argv += ['--config', str(tmp_path / 'explicit.json')]
    selected = []
    monkeypatch.setattr(memory_transfer, 'export_memories', lambda config, archive:
                        selected.append((config, archive)) or {'exported': False})
    assert memory_transfer.main(argv) == 0
    expected = (tmp_path / 'explicit.json' if explicit else tmp_path / 'environment.json'
                if environment else tmp_path / '.config/deepseek-ai-tuber/config.json')
    assert selected[0][0] == expected
    assert selected[0][1].parent == tmp_path / '.local/share/deepseek-ai-tuber/memory-backups'
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize('environment', [False, True])
def test_paid_verification_profile_selection_is_pure_and_respects_environment(tmp_path, monkeypatch, environment):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.delenv('LUNA_CONFIG_PATH', raising=False)
    expected = tmp_path / '.config/deepseek-ai-tuber/config.json'
    if environment:
        expected = tmp_path / 'chosen-profile.json'
        monkeypatch.setenv('LUNA_CONFIG_PATH', str(expected))
    assert verify_music_agent.selected_config_path() == expected
    assert not any(tmp_path.iterdir())
