"""Linux stop must never signal the WebUI's own process group."""
import os

import pytest
from webui_app import processes
from fakes import FakeConfig


@pytest.fixture(autouse=True)
def no_runtime_record(monkeypatch, tmp_path):
    # These command-shape tests use inert objects instead of real child PIDs.
    monkeypatch.setattr(processes.process_records, 'save', lambda children: None)
    monkeypatch.setattr(processes.process_records, 'recover', lambda: {})
    monkeypatch.setattr(processes.process_records, 'RECORD', tmp_path / 'run/children.json')


def test_main_starts_in_a_separate_session(monkeypatch):
    calls = []
    monkeypatch.setattr(processes.subprocess, 'Popen', lambda args, **kwargs: calls.append((args, kwargs)) or object())
    monkeypatch.setattr(processes, 'my_subprocesses', {})
    processes.start_programs(FakeConfig({'coordination_program': []}))
    assert calls[0][1].get('start_new_session') == (os.name != 'nt')


def test_coordination_program_keeps_its_explicit_backend_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(processes.subprocess, 'Popen', lambda args, **kwargs: calls.append((args, kwargs)) or object())
    monkeypatch.setattr(processes, 'my_subprocesses', {})
    processes.start_programs(FakeConfig({'coordination_program': [{
        'enable': True, 'name': 'linux-stage', 'executable': '/venv/python',
        'parameters': ['/project/tools/serve_linux_live2d.py', '--stage-backend', 'rust'],
    }]}))
    assert calls[0][0] == ['/venv/python', '/project/tools/serve_linux_live2d.py', '--stage-backend', 'rust']
    assert calls[0][1]['cwd'] == '/project/tools'
    assert calls[1][0] == [processes.sys.executable, 'main.py']


@pytest.mark.skipif(os.name == 'nt', reason='POSIX process groups')
def test_stop_never_kills_callers_group(monkeypatch):
    class Child:
        pid = 12345
        def poll(self): return None
        def terminate(self): self.terminated = True
        def wait(self, timeout): return 0
    child = Child()
    monkeypatch.setattr(processes, 'my_subprocesses', {'unit': child})
    monkeypatch.setattr(processes.os, 'getpgid', lambda pid: os.getpgrp())
    def forbidden(*args):
        raise AssertionError('attempted to signal the WebUI group')
    monkeypatch.setattr(processes.os, 'killpg', forbidden)
    processes.stop_program('unit')
    assert child.terminated
    assert 'unit' not in processes.my_subprocesses
