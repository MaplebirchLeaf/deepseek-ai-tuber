"""The game state bridge invokes one fixed Rust reader, never models or memory writes."""
import json
from types import SimpleNamespace

import pytest

from utils import probably_stolen_backend as module


def bridge(monkeypatch, tmp_path, *, result=None):
    state = {'app_id': 4348910, 'simulated': False, 'running': True, 'mode': 'running',
             'backend': 'isolated_gamescope', 'game_pid': 88, 'state_dir': str(tmp_path)}
    instance = module.ProbablyStolenBackend(client=lambda *_a, **_k: state.copy())
    binary = tmp_path / 'reader'
    binary.write_bytes(b'fixed-reader')
    binary.chmod(0o755)
    monkeypatch.setattr(module, '_state_reader_binary', lambda: binary)
    monkeypatch.setattr(module, '_owned_game_process', lambda _s: (99, '123'))
    record = {'schema_version': 1, 'status': 'ok', 'source': 'live_process',
              'observed_at_ms': 1, 'pid': 99, 'start_ticks': '123', 'version': 'fixed',
              'consistency': 'double_read', 'store': {'cash': 550},
              'diagnostics': {'image_address': 123456}}
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(stdout=json.dumps(result if result is not None else record), returncode=0)
    monkeypatch.setattr(module.subprocess, 'run', run)
    return instance, state, calls


def test_bridge_uses_fixed_args_and_strips_private_diagnostics(monkeypatch, tmp_path):
    instance, _state, calls = bridge(monkeypatch, tmp_path)
    result = instance.read_state()
    assert result['status'] == 'ok' and result['store']['cash'] == 550
    assert result['session_id'] == module.game_session_id(_state)
    assert 'diagnostics' not in result and 'image_address' not in json.dumps(result)
    assert calls[0][0] == [str(tmp_path / 'reader'), 'snapshot', '--pid', '99', '--start-ticks', '123']
    assert calls[0][1]['timeout'] == 3 and calls[0][1]['stdin'] == module.subprocess.DEVNULL


def test_reader_unavailable_never_reuses_values(monkeypatch, tmp_path):
    instance, _state, _calls = bridge(monkeypatch, tmp_path, result={
        'schema_version': 1, 'status': 'unavailable', 'source': 'live_process',
        'observed_at_ms': 1, 'reason': 'process_generation_changed'})
    assert instance.read_state()['status'] == 'unavailable'
    assert 'store' not in instance.read_state()


def test_replaced_session_discards_successful_old_read(monkeypatch, tmp_path):
    instance, state, _calls = bridge(monkeypatch, tmp_path)
    count = 0
    def status(*_a, **_k):
        nonlocal count
        count += 1
        if count == 2:
            return {**state, 'state_dir': str(tmp_path / 'replacement')}
        return state.copy()
    instance.client = status
    result = instance.read_state()
    assert result['status'] == 'unavailable' and 'store' not in result


@pytest.mark.parametrize('invalid', [
    {'status': 'ok', 'pid': 100}, {'status': 'ok', 'pid': 99, 'start_ticks': '122'},
    {'status': 'ok', 'pid': 99, 'start_ticks': '123', 'source': 'save_snapshot'},
])
def test_wrong_process_or_source_is_rejected(monkeypatch, tmp_path, invalid):
    instance, _state, _calls = bridge(monkeypatch, tmp_path, result=invalid)
    assert instance.read_state()['status'] == 'unavailable'


def test_timeout_or_estop_returns_no_game_state(monkeypatch, tmp_path):
    instance, state, calls = bridge(monkeypatch, tmp_path)
    state['mode'] = 'estopped'
    assert instance.read_state()['status'] == 'unavailable' and not calls
    state['mode'] = 'running'
    monkeypatch.setattr(module.subprocess, 'run', lambda *_a, **_k: (_ for _ in ()).throw(module.subprocess.TimeoutExpired('reader', 3)))
    result = instance.read_state()
    assert result['status'] == 'unavailable' and 'store' not in result

@pytest.mark.parametrize('last_start, accepted', [('100', True), ('101', False)])
def test_process_identity_ignores_scheduling_state_but_rejects_new_generation(monkeypatch, last_start, accepted):
    from pathlib import Path
    import os
    from utils import probably_stolen_control as control
    root_count = 0
    def process_info(pid):
        nonlocal root_count
        if pid == 88:
            root_count += 1
            return {'pid': 88, 'start': last_start if root_count >= 3 else '100',
                    'uid': os.getuid(), 'parent': 1, 'state': 'R' if root_count >= 3 else 'S'}
        return {'pid': 99, 'start': '200', 'uid': os.getuid(), 'parent': 88, 'state': 'S'}
    monkeypatch.setattr(control, '_process_info', process_info)
    monkeypatch.setattr(control, '_direct_children', lambda pid: {99: '200'} if pid == 88 else {})
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda path, *a, **kw: (
        'Probably Stolen' if str(path) == '/proc/99/comm' else
        'reaper' if str(path) == '/proc/88/comm' else original(path, *a, **kw)))
    if accepted:
        assert module._owned_game_process({'game_pid': 88}) == (99, '200')
    else:
        with pytest.raises(RuntimeError, match='代际'):
            module._owned_game_process({'game_pid': 88})

def test_binary_is_deployed_outside_shared_mount_and_requires_private_directory(monkeypatch, tmp_path):
    from pathlib import Path
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    root = tmp_path / '.local/lib/deepseek-ai-tuber'
    folder = root / 'game-state'
    folder.mkdir(parents=True)
    root.chmod(0o700)
    folder.chmod(0o700)
    binary = folder / 'deepseek-game-state'
    binary.write_bytes(b'fixed release')
    binary.chmod(0o700)
    assert module._state_reader_binary() == binary
    binary.chmod(0o777)
    with pytest.raises(RuntimeError, match='身份'):
        module._state_reader_binary()
    binary.chmod(0o700)
    folder.chmod(0o755)
    with pytest.raises(RuntimeError, match='目录身份'):
        module._state_reader_binary()
