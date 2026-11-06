"""Only a source-proven sender attribute may leave the native boundary as a hash."""
import hashlib
import json

import pytest

from tools.companion_events import visible_native as native
from tools.companion_events.tests.test_visible_native import owned_reader


def encoded_row(**extra):
    row = dict(row_id='ia2:-100', kind='comment', nickname='同一个昵称',
               text='我今天加班有点累', quantity=None, self=None, value_diamonds=None, **extra)
    frames = [
        {'identity': {'hwnd': '0x100ac', 'windows_pid': 32}},
        {'panel': 'comments', 'bounds_valid': True, 'bounds': [1, 2, 300, 400]},
        {'control_anchor': {'group_id': -339, 'button_id': -337}},
        {'row': row, 'complete': True},
        {'summary': {'start_button': False, 'end_button': True,
                     'live_state_source': 'companion_main_live_control', 'control_verified': True,
                     'control_groups': 1, 'control_buttons': 1, 'control_cache_hit': 0}},
    ]
    return b'\n'.join(json.dumps(frame, ensure_ascii=False).encode() for frame in frames)


def test_native_uid_is_hashed_losslessly_and_removed_before_visible_projection():
    uid = '18446744073709551615'  # Never pass through a float or JavaScript Number.
    view = native.parse_frames(encoded_row(viewer_uid=uid), {10: '100'}, 'a' * 64)
    assert view['rows'][0]['viewer_key'] == hashlib.sha256(('douyin-viewer\0' + uid).encode()).hexdigest()
    assert uid not in json.dumps(view)
    assert 'viewer_uid' not in view['rows'][0]


@pytest.mark.parametrize('uid', [None, True, 1, '', '0', '01', '-1', '1.0', ' 1', '1\n', '９', '1' * 21])
def test_invalid_native_uid_is_rejected_without_echo(uid):
    with pytest.raises(ValueError) as failure:
        native.parse_frames(encoded_row(viewer_uid=uid), {10: '100'}, 'a' * 64)
    assert str(failure.value) == 'invalid_native_viewer_identity'


def test_native_pipe_cannot_supply_a_prehashed_key_or_an_ambiguous_uid():
    with pytest.raises(ValueError):
        native.parse_frames(encoded_row(viewer_key='b' * 64), {10: '100'}, 'a' * 64)
    raw = encoded_row(viewer_uid='123').replace(b'"viewer_uid": "123"',
                                              b'"viewer_uid": "123", "viewer_uid": "456"')
    with pytest.raises(ValueError, match='duplicate_native_field'):
        native.parse_frames(raw, {10: '100'}, 'a' * 64)


def test_missing_uid_does_not_invent_a_key_from_the_nickname_or_message():
    view = native.parse_frames(encoded_row(), {10: '100'}, 'a' * 64)
    assert 'viewer_key' not in view['rows'][0]


def test_timing_summary_is_diagnostic_only_and_survives_terminal_count():
    summary = {'summary': {'nodes': 14, 'start_button': False, 'end_button': False,
        'control_verified': False, 'verified': True,
        'live_state_source': 'companion_main_live_control',
        'control_checks': 2, 'control_ms': 1800, 'cache_ms': 900,
        'discovery_ms': 0, 'public_ms': 2100}}
    raw = json.dumps(summary, separators=(',', ':')).encode() + b'\n'
    assert native.timeout_summary_count(raw) == 1
    summary['summary']['control_ms'] = '1800'
    assert native.timeout_summary_count(json.dumps(summary).encode() + b'\n') == 0


def compat():
    return dict(schema=1, proxy_path='/owned/visible_dom_proxy.dll.so', proxy_sha256='a'*64,
                registry_helper_path='/owned/simpledom_registry.exe',
                registry_helper_sha256='a'*64, registry_helper_so_sha256='a'*64)


def test_optional_compatibility_files_are_checked_before_and_after_native_read(monkeypatch):
    reader, config = owned_reader(monkeypatch)
    config['simpledom_compat'] = compat()
    checks = []
    monkeypatch.setattr(native, 'file_hash', lambda path, **_kw: checks.append(str(path)) or 'a'*64)
    assert reader.snapshot(enabled=True)['live_state'] == 'offline'
    for path in ('/owned/visible_dom_proxy.dll.so', '/owned/simpledom_registry.exe',
                 '/owned/simpledom_registry.exe.so'):
        assert checks.count(path) == 3


@pytest.mark.parametrize('patch', [None, {}, {'schema': True}, {'proxy_sha256': 'x'*64},
                                 {'proxy_path': 'relative/visible_dom_proxy.dll.so'},
                                 {'proxy_path': '/owned/other.dll.so'}, {'unknown': 'field'}])
def test_compatibility_manifest_is_strict_and_cannot_select_an_arbitrary_dependency(monkeypatch, patch):
    reader, config = owned_reader(monkeypatch)
    config['simpledom_compat'] = (compat() | patch if patch else patch)
    monkeypatch.setattr(reader, '_run', lambda *_a, **_kw: pytest.fail('invalid dependency is inert'))
    with pytest.raises(native.ReaderRejected, match='invalid_simpledom_compat'):
        reader.snapshot(enabled=True)


def test_compatibility_dependency_replacement_during_read_discards_rows(monkeypatch):
    reader, config = owned_reader(monkeypatch)
    config['simpledom_compat'] = compat()
    calls = []
    def file_hash(path, **_kw):
        if str(path).endswith('visible_dom_proxy.dll.so'):
            calls.append(1)
            if len(calls) > 1:
                return 'b'*64
        return 'a'*64
    monkeypatch.setattr(native, 'file_hash', file_hash)
    with pytest.raises(native.ReaderRejected, match='target_or_helper_changed'):
        reader.snapshot(enabled=True)
    assert reader._panel_cache is None and reader._public_proof is None
