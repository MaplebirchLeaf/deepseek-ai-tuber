"""The launcher prepares only model metadata before replacing its owned PID."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import serve_linux_live2d as launcher


def prepared(monkeypatch):
    monkeypatch.setattr(launcher.subprocess, 'run', lambda *args, **kwargs:
        SimpleNamespace(stdout='{"renderer":1}'))
    monkeypatch.setattr(launcher, 'model_profile', lambda: {'LocalControls': {'expressions': []}})
    monkeypatch.setattr(launcher, 'whale_profile', lambda: {'LocalControls': {'motions': []}})


def test_manifest_contains_models_without_copying_provider_configuration(monkeypatch, tmp_path):
    prepared(monkeypatch)
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps({'openai': {'api_key': ['private-sentinel-not-for-renderer']}}))
    folder = tmp_path / 'private'
    command = launcher.rust_renderer_command(profile, 12345, 5500, state_dir=folder)
    manifest = folder / 'model-profiles.json'
    content = manifest.read_text()
    assert 'private-sentinel' not in content
    assert set(json.loads(content)) == {launcher.MODEL_URL,
        '/Live2D/live2d-model/DSWhale/DSWhale.model3.json'}
    assert manifest.stat().st_mode & 0o777 == 0o600
    assert folder.stat().st_mode & 0o777 == 0o700
    assert '--watch-stdin' not in command
    assert command[command.index('--config') + 1] == str(profile.resolve())
    assert command[command.index('--renderer-port') + 1] == '12345'


def test_missing_optional_model_is_omitted_without_losing_other_model(monkeypatch, tmp_path):
    prepared(monkeypatch)
    def absent():
        raise FileNotFoundError('model not installed')
    monkeypatch.setattr(launcher, 'model_profile', absent)
    launcher.rust_renderer_command(tmp_path / 'profile.json', 12345, 5500, state_dir=tmp_path / 'state')
    data = json.loads((tmp_path / 'state/model-profiles.json').read_text())
    assert list(data) == ['/Live2D/live2d-model/DSWhale/DSWhale.model3.json']


@pytest.mark.parametrize('payload', [{'renderer': 0}, {}, [], None, 'unsupported'])
def test_incompatible_binary_is_rejected_before_writing_metadata(monkeypatch, tmp_path, payload):
    prepared(monkeypatch)
    monkeypatch.setattr(launcher.subprocess, 'run', lambda *args, **kwargs:
        SimpleNamespace(stdout=json.dumps(payload)))
    with pytest.raises(ValueError):
        launcher.rust_renderer_command(tmp_path / 'profile.json', 12345, 5500, state_dir=tmp_path / 'state')
    assert not (tmp_path / 'state').exists()


def test_metadata_symlink_cannot_overwrite_an_existing_file(monkeypatch, tmp_path):
    prepared(monkeypatch)
    target = tmp_path / 'original'
    target.write_text('keep')
    folder = tmp_path / 'state'
    folder.mkdir()
    (folder / 'model-profiles.json').symlink_to(target)
    with pytest.raises(ValueError):
        launcher.rust_renderer_command(tmp_path / 'profile.json', 12345, 5500, state_dir=folder)
    assert target.read_text() == 'keep'


def test_metadata_directory_symlink_is_rejected(monkeypatch, tmp_path):
    prepared(monkeypatch)
    real = tmp_path / 'real'
    real.mkdir()
    folder = tmp_path / 'state'
    folder.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError):
        launcher.rust_renderer_command(tmp_path / 'profile.json', 12345, 5500, state_dir=folder)
    assert list(real.iterdir()) == []
