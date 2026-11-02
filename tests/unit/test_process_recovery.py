"""Standalone process-manifest contracts retained after the NiceGUI launcher retired."""
import json
import select
import subprocess
import sys

import pytest

from project_paths import ROOT
from utils import process_records as records

pytestmark = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux process identities')
SLEEP = [sys.executable, '-c', 'import time; time.sleep(60)']


@pytest.mark.parametrize('xdg', [None, 'absolute', 'relative'])
def test_record_uses_private_user_state_and_isolates_checkouts(monkeypatch, tmp_path, xdg):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    if xdg is None:
        monkeypatch.delenv('XDG_STATE_HOME', raising=False)
    else:
        monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state') if xdg == 'absolute' else 'relative/state')
    expected = tmp_path / ('state' if xdg == 'absolute' else 'home/.local/state')
    first = records.record_path(tmp_path / 'checkout')
    assert first.parent.parent == expected / 'dafeiyu'
    assert first.name == 'children.json'
    assert first == records.record_path(tmp_path / 'checkout/../checkout')
    assert first != records.record_path(tmp_path / 'another-checkout')


@pytest.fixture
def managed(monkeypatch, tmp_path):
    monkeypatch.setattr(records, 'RECORD', tmp_path / 'run/children.json')
    children = []
    yield children
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=3)


def test_private_manifest_recovers_the_exact_owned_child(managed):
    child = subprocess.Popen(SLEEP, start_new_session=True)
    managed.append(child)
    with records.locked():
        records.save({'main': child})
        recovered = records.recover()
    assert recovered['main'].pid == child.pid
    assert records.RECORD.stat().st_mode & 0o777 == 0o600
    assert records.RECORD.parent.stat().st_mode & 0o777 == 0o700
    recovered['main'].terminate()
    child.wait(timeout=3)
    assert records.recover() == {}


def test_reused_pid_identity_is_discarded_without_signalling_live_process(managed):
    child = subprocess.Popen(SLEEP, start_new_session=True)
    managed.append(child)
    with records.locked():
        records.save({'main': child})
    value = json.loads(records.RECORD.read_text())
    value['processes']['main']['start'] = str(int(value['processes']['main']['start']) + 1)
    records.RECORD.write_text(json.dumps(value))
    assert records.recover() == {}
    assert child.poll() is None


@pytest.mark.parametrize('bad', ['json', 'permissions', 'symlink'])
def test_invalid_private_manifest_is_rejected(managed, bad):
    with records.locked():
        records.save({})
    if bad == 'json':
        records.RECORD.write_text('{broken')
    elif bad == 'permissions':
        records.RECORD.chmod(0o644)
    else:
        original = records.RECORD.with_suffix('.original')
        records.RECORD.rename(original)
        records.RECORD.symlink_to(original)
    with pytest.raises(RuntimeError, match='拒绝'):
        records.recover()


def test_manifest_refuses_to_register_a_child_in_the_callers_group(managed):
    child = subprocess.Popen(SLEEP)
    managed.append(child)
    with records.locked(), pytest.raises(RuntimeError, match='未隔离'):
        records.save({'main': child})


def test_private_lock_serializes_independent_manifest_readers(managed):
    code = "from pathlib import Path; import sys; from utils import process_records as records; records.RECORD=Path(sys.argv[1]); "+"\nwith records.locked(): print('acquired', flush=True)"
    with records.locked():
        contender = subprocess.Popen([sys.executable, '-c', code, str(records.RECORD)], stdout=subprocess.PIPE,
                                     text=True, cwd=ROOT)
        managed.append(contender)
        assert not select.select([contender.stdout], [], [], .15)[0]
    assert contender.communicate(timeout=3)[0].strip() == 'acquired'
