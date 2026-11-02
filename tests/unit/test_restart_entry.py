from project_paths import ROOT
from webui_app import processes


def test_restart_uses_root_entry_after_runpy_rewrites_argv(monkeypatch):
    calls = []
    monkeypatch.setattr(processes, 'stop_external_program', lambda *args: None)
    monkeypatch.setattr(processes.sys, 'argv', [str(ROOT / 'src/webui.py')])
    monkeypatch.setattr(processes.os, 'execl', lambda *args: calls.append(args))
    processes.restart_application(None, type='api')
    assert calls == [(processes.sys.executable, processes.sys.executable, str(ROOT / 'webui.py'))]
