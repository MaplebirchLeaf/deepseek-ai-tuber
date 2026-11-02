"""Synthetic files only; discovery never starts Wine or contacts the companion."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.companion_local import source


SOURCE_ID = '11111111-2222-4333-8444-555555555555'
OTHER_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'


def store_value():
    return {'sourceStore': {'currentScene': 'scene3', 'sceneSource': {
        'scene3': {'order': [SOURCE_ID], 'data': {SOURCE_ID: {
            'type': 'onlineMedia', 'viewIndex': 0, 'secondSource': False,
            'payload': {'url': source.UDP, 'private_field': 'DO_NOT_PRINT'},
        }}},
    }, 'private_field': 'DO_NOT_PRINT'}}


def write_store(tmp_path, value=None):
    path = tmp_path / 'sourceStore.json'
    path.write_text(json.dumps(store_value() if value is None else value), encoding='utf-8')
    return path


def test_discovers_only_current_primary_fixed_loopback_and_preserves_uuid_case(tmp_path):
    value = store_value()
    value['sourceStore']['sceneSource']['elsewhere'] = value['sourceStore']['sceneSource']['scene3']
    path = write_store(tmp_path, value)
    before = path.read_bytes()
    assert source.discover_source(path) == SOURCE_ID
    assert path.read_bytes() == before
    upper = OTHER_ID.upper()
    body = value['sourceStore']['sceneSource']['scene3']
    body['data'] = {upper: body['data'][SOURCE_ID]}
    body['order'] = [upper]
    assert source.discover_source(write_store(tmp_path, value)) == upper


@pytest.mark.parametrize('change', ['missing', 'ambiguous', 'other_scene', 'unlisted',
                                    'wrong_type', 'external_url', 'view_bool',
                                    'view_float', 'view_other', 'second_numeric',
                                    'second_true', 'bad_uuid'])
def test_rejects_missing_ambiguous_or_wrong_scope_shape(tmp_path, change):
    value = store_value()
    root = value['sourceStore']
    body = root['sceneSource']['scene3']
    item = body['data'][SOURCE_ID]
    if change == 'missing': body['data'] = {}
    elif change == 'ambiguous':
        body['data'][OTHER_ID] = item.copy()
        body['order'].append(OTHER_ID)
    elif change == 'other_scene': root['currentScene'] = 'not-loaded'
    elif change == 'unlisted': body['order'] = []
    elif change == 'wrong_type': item['type'] = 'media'
    elif change == 'external_url': item['payload']['url'] = 'https://example.test/video'
    elif change == 'view_bool': item['viewIndex'] = False
    elif change == 'view_float': item['viewIndex'] = 0.0
    elif change == 'view_other': item['viewIndex'] = 1
    elif change == 'second_numeric': item['secondSource'] = 0
    elif change == 'second_true': item['secondSource'] = True
    else:
        body['data']['not-a-uuid'] = body['data'].pop(SOURCE_ID)
        body['order'] = ['not-a-uuid']
    with pytest.raises(source.SourceDiscoveryError):
        source.discover_source(write_store(tmp_path, value))


def test_refuses_missing_directory_fifo_and_symlink_without_blocking(tmp_path):
    path = write_store(tmp_path)
    alias = tmp_path / 'alias.json'
    alias.symlink_to(path)
    fifo = tmp_path / 'fifo.json'
    os.mkfifo(fifo)
    folder_alias = tmp_path / 'alias-folder'
    folder_alias.symlink_to(tmp_path, target_is_directory=True)
    for target in (tmp_path / 'missing', tmp_path, alias, fifo, folder_alias / path.name):
        with pytest.raises(source.SourceDiscoveryError):
            source.discover_source(target)


def test_owner_and_size_are_checked_before_parsing(tmp_path, monkeypatch):
    path = write_store(tmp_path)
    actual_uid = os.getuid()
    monkeypatch.setattr(source.os, 'getuid', lambda: actual_uid + 1)
    with pytest.raises(source.SourceDiscoveryError, match='source_store_unsafe'):
        source.discover_source(path)
    monkeypatch.setattr(source.os, 'getuid', lambda: actual_uid)
    with path.open('wb') as stream:
        stream.truncate(source.MAX_STORE_BYTES + 1)
    with pytest.raises(source.SourceDiscoveryError, match='source_store_too_large'):
        source.discover_source(path)


@pytest.mark.parametrize('raw', ['[]', '{}', '{"sourceStore":null}',
                                '{"sourceStore":{},"sourceStore":{}}',
                                '{"sourceStore":NaN}', '\udcff'])
def test_invalid_json_or_wrapper_has_fixed_errors(tmp_path, raw):
    path = tmp_path / 'invalid.json'
    path.write_bytes(raw.encode('utf-8', errors='surrogatepass'))
    with pytest.raises(source.SourceDiscoveryError):
        source.discover_source(path)


def test_cli_returns_only_uuid_or_a_fixed_error_without_raw_contents(tmp_path):
    script = Path(source.__file__).resolve()
    path = write_store(tmp_path)
    good = subprocess.run([sys.executable, str(script), '--store', str(path)],
                          capture_output=True, text=True, timeout=5, check=False)
    assert (good.returncode, good.stdout, good.stderr) == (0, SOURCE_ID + '\n', '')
    path.write_text('DO_NOT_PRINT')
    bad = subprocess.run([sys.executable, str(script), '--store', str(path)],
                         capture_output=True, text=True, timeout=5, check=False)
    assert bad.returncode == 1 and bad.stdout == ''
    assert bad.stderr == 'source_store_invalid\n'
