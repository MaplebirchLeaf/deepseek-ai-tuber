"""The compatibility launcher execs Rust; it never starts the retired Python brain."""
import importlib.util
from pathlib import Path

import pytest


def launcher():
    source = Path(__file__).resolve().parents[2] / 'main.py'
    spec = importlib.util.spec_from_file_location('core_launcher_under_test', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_missing_rust_core_fails_without_exec_or_python_fallback(tmp_path, monkeypatch, capsys):
    module = launcher()
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module.os, 'execv', lambda *a: pytest.fail('missing Rust must not execute anything'))
    assert module.main() == 1
    assert 'tools/build_core.sh' in capsys.readouterr().err


def test_launcher_execs_rust_with_protected_config_and_preserves_arguments(tmp_path, monkeypatch):
    module = launcher()
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    binary = tmp_path / 'rust/broadcaster-core/target/release/deepseek-broadcaster'
    binary.parent.mkdir(parents=True)
    binary.write_text('offline fixture, never executed')
    binary.chmod(0o700)
    config = tmp_path / 'private.json'
    monkeypatch.setenv('LUNA_CONFIG_PATH', str(config))
    monkeypatch.setattr(module.sys, 'argv', ['main.py', '--mock-provider', '--no-audio'])
    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(module.os, 'execv', lambda *a: calls.append(a))
    module.main()
    assert calls == [(str(binary), [str(binary), '--root', str(tmp_path), '--config', str(config),
                                   '--python', module.sys.executable, '--mock-provider', '--no-audio'])]
