"""The optional editor stays local and preserves the user's film files."""
from pathlib import Path
import subprocess
import json
from types import SimpleNamespace

import pytest

from utils import openfilm


def test_prepare_preserves_edited_files_and_confines_state(tmp_path, monkeypatch):
    monkeypatch.setattr(openfilm, 'ROOT', tmp_path)
    monkeypatch.setenv('OPENFILM_SHARED_HOME', '/tmp/unrelated-openfilm')
    template = tmp_path / 'data/openfilm/local-intro'
    template.mkdir(parents=True)
    (template / 'film.html').write_text('original')
    project = openfilm.prepare_project()
    (project / 'film.html').write_text('my edit')
    assert openfilm.prepare_project() == project
    assert (project / 'film.html').read_text() == 'my edit'
    env = openfilm.environment()
    for key in ('OPENFILM_HOME', 'OPENFILM_SHARED_HOME', 'OPENFILM_SKILLS',
                'OPENFILM_LIBRARY', 'PLAYWRIGHT_BROWSERS_PATH'):
        assert Path(env[key]).is_relative_to(tmp_path)
    assert env['OPENFILM_NO_BROWSER'] == '1'


def test_editor_uses_fixed_cli_and_loopback_url(tmp_path, monkeypatch):
    monkeypatch.setattr(openfilm, 'ROOT', tmp_path)
    monkeypatch.setattr(openfilm, 'prepare_project', lambda: tmp_path / 'out/openfilm/local-intro')
    calls = []
    def run(*args):
        calls.append(args)
        return 'project local-intro\nStudio   http://127.0.0.1:4747/open?key=test-only\n'
    monkeypatch.setattr(openfilm, '_run', run)
    assert openfilm.open_editor().startswith('http://127.0.0.1:4747/')
    assert calls == [('open', str(tmp_path / 'out/openfilm/local-intro'))]


@pytest.mark.parametrize('url', ['https://example.org/open', 'http://127.0.0.1:4747@evil.test/',
                                 'http://localhost:4747/', 'http://127.0.0.1:invalid/', 'javascript:alert(1)'])
def test_editor_rejects_unexpected_launch_urls(url, monkeypatch):
    monkeypatch.setattr(openfilm, 'prepare_project', lambda: Path('/tmp/film'))
    monkeypatch.setattr(openfilm, '_run', lambda *args: f'Studio   {url}\n')
    with pytest.raises(RuntimeError):
        openfilm.open_editor()


def test_failure_does_not_expose_launch_credentials(monkeypatch):
    monkeypatch.setattr(openfilm, 'cli', lambda: Path('/tmp/openfilm.mjs'))
    monkeypatch.setattr(openfilm, 'prepare_project', lambda: Path('/tmp/film'))
    monkeypatch.setattr(openfilm.shutil, 'which', lambda name: '/usr/bin/node')
    monkeypatch.setattr(openfilm.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(
        a, 1, 'Studio http://127.0.0.1:4747/?key=private', 'private'))
    with pytest.raises(RuntimeError) as error:
        openfilm.open_editor()
    assert 'private' not in str(error.value)


@pytest.mark.parametrize('status', [200, 409])
def test_stop_uses_local_authenticated_quit_and_respects_busy(status, tmp_path, monkeypatch):
    import requests
    monkeypatch.setattr(openfilm, 'ROOT', tmp_path)
    state = tmp_path / '.local/openfilm/run.json'
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'origin': 'http://127.0.0.1:4747', 'key': 'test-only'}))
    calls = []
    def post(session, url, **kwargs):
        calls.append((url, kwargs, session.trust_env))
        return SimpleNamespace(status_code=status)
    monkeypatch.setattr(requests.Session, 'post', post)
    if status == 200:
        assert openfilm.stop_editor() is True
    else:
        with pytest.raises(RuntimeError):
            openfilm.stop_editor()
    assert calls == [('http://127.0.0.1:4747/api/quit', {
        'json': {'whenIdle': True}, 'headers': {'x-studio-key': 'test-only'},
        'timeout': 5, 'allow_redirects': False,
    }, False)]


def test_stop_rejects_foreign_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(openfilm, 'ROOT', tmp_path)
    state = tmp_path / '.local/openfilm/run.json'
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'origin': 'https://example.org', 'key': 'private'}))
    with pytest.raises(RuntimeError) as error:
        openfilm.stop_editor()
    assert 'private' not in str(error.value)
