"""Recover only this launcher's recorded Linux children; never scan Python processes."""
import json
import select
import subprocess
import sys
import time

import pytest

from fakes import FakeConfig
from project_paths import ROOT
from webui_app import process_records as records
from webui_app import processes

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
    monkeypatch.setattr(processes, 'my_subprocesses', {})
    monkeypatch.setattr(processes.state, 'running_flag', False)
    children = []
    yield children
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=3)


def test_recovered_children_block_duplicate_run_and_stop_even_when_disabled(monkeypatch, managed):
    real_popen = subprocess.Popen
    def spawn(args, **kwargs):
        child = real_popen(SLEEP, **kwargs)
        managed.append(child)
        return child
    monkeypatch.setattr(processes.subprocess, 'Popen', spawn)
    config = FakeConfig({'coordination_program': [
        {'enable': True, 'name': 'stage', 'executable': sys.executable, 'parameters': ['-c', SLEEP[2]]},
    ]})
    assert processes.run_external_program(config, type='api')['code'] == 200
    assert records.RECORD.stat().st_mode & 0o777 == 0o600
    assert records.RECORD.parent.stat().st_mode & 0o777 == 0o700
    processes.my_subprocesses.clear()  # A new WebUI no longer has the original Popen object.
    processes.recover_programs()
    assert processes.state.running_flag
    assert processes.run_external_program(config, type='api')['code'] == 200
    assert len(managed) == 2
    processes.state.running_flag = False
    disabled = FakeConfig({'coordination_program': []})
    assert processes.stop_external_program(disabled, type='api')['code'] == 200
    assert records.recover() == {}
    for child in managed:
        child.wait(timeout=3)


def test_failed_start_rolls_back_earlier_coordination_child(monkeypatch, managed):
    real_popen = subprocess.Popen
    def spawn(args, **kwargs):
        if managed:
            raise OSError('main launch failed')
        child = real_popen(SLEEP, **kwargs)
        managed.append(child)
        return child
    monkeypatch.setattr(processes.subprocess, 'Popen', spawn)
    config = FakeConfig({'coordination_program': [
        {'enable': True, 'name': 'first', 'executable': sys.executable, 'parameters': ['-c', SLEEP[2]]},
    ]})
    assert processes.run_external_program(config, type='api')['code'] == -1
    assert managed[0].poll() is not None
    assert not processes.my_subprocesses and not processes.state.running_flag
    assert records.recover() == {}


def test_record_write_failure_stops_the_unrecorded_new_child(monkeypatch, managed):
    real_popen = subprocess.Popen
    def spawn(args, **kwargs):
        child = real_popen(SLEEP, **kwargs)
        managed.append(child)
        return child
    def disk_failure(children):
        raise OSError('record unavailable')
    monkeypatch.setattr(processes.subprocess, 'Popen', spawn)
    monkeypatch.setattr(records, 'save', disk_failure)
    assert processes.run_external_program(FakeConfig({'coordination_program': []}), type='api')['code'] == -1
    assert managed[0].poll() is not None
    assert not processes.my_subprocesses and not processes.state.running_flag


def test_reused_pid_identity_is_discarded_without_signalling_live_process(managed, monkeypatch):
    child = subprocess.Popen(SLEEP, start_new_session=True)
    managed.append(child)
    with records.locked():
        records.save({'main': child})
    value = json.loads(records.RECORD.read_text())
    value['processes']['main']['start'] = str(int(value['processes']['main']['start']) + 1)
    records.RECORD.write_text(json.dumps(value))
    def forbidden(*args):
        raise AssertionError('An unverified PID must never be signalled')
    monkeypatch.setattr(processes.os, 'killpg', forbidden)
    assert processes.stop_external_program(FakeConfig({'coordination_program': []}), type='api')['code'] == 200
    assert child.poll() is None


@pytest.mark.parametrize('bad', ['json', 'permissions', 'symlink'])
def test_invalid_private_record_refuses_launch_without_touching_processes(managed, monkeypatch, bad):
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
    monkeypatch.setattr(processes.subprocess, 'Popen', lambda *a, **k: pytest.fail('must not launch'))
    result = processes.run_external_program(FakeConfig({'coordination_program': []}), type='api')
    assert result['code'] == -1
    assert '运行记录' in result['msg']
    assert not processes.my_subprocesses


def test_private_lock_serializes_independent_webui_launchers(managed):
    code = '''from pathlib import Path
import sys
from webui_app import process_records as records
records.RECORD=Path(sys.argv[1])
with records.locked():
    print('acquired', flush=True)
'''
    with records.locked():
        contender = subprocess.Popen([sys.executable, '-c', code, str(records.RECORD)], stdout=subprocess.PIPE,
                                     text=True, cwd=ROOT)
        managed.append(contender)
        assert not select.select([contender.stdout], [], [], .15)[0]
    assert contender.communicate(timeout=3)[0].strip() == 'acquired'


def test_sigkilled_webui_can_be_reopened_and_its_exact_child_stopped(managed):
    code = '''from pathlib import Path
import sys, time, subprocess
from webui_app import process_records as records
records.RECORD=Path(sys.argv[1])
from webui_app import processes
class Config:
    def get(self, *keys): return []
real_popen=subprocess.Popen
processes.subprocess.Popen=lambda args, **kwargs: real_popen([sys.executable,'-c','import time; time.sleep(60)'], **kwargs)
assert processes.run_external_program(Config(),type='api')['code']==200
print('MANAGED_PID='+str(processes.my_subprocesses['main'].pid),flush=True)
time.sleep(60)
'''
    launcher = subprocess.Popen([sys.executable, '-c', code, str(records.RECORD)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, cwd=ROOT, start_new_session=True)
    managed.append(launcher)
    child_pid = None
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            assert select.select([launcher.stdout], [], [], 1)[0], 'launcher did not report its child'
            line = launcher.stdout.readline()
            if line.startswith('MANAGED_PID='):
                child_pid = int(line.partition('=')[2])
                break
        assert child_pid is not None
        launcher.kill()
        launcher.wait(timeout=3)
        processes.recover_programs()
        assert processes.my_subprocesses['main'].pid == child_pid
        assert processes.state.running_flag
        assert processes.stop_external_program(FakeConfig({'coordination_program': []}), type='api')['code'] == 200
        assert records.recover() == {}
    finally:
        for orphan in records.recover().values():
            orphan.kill()
