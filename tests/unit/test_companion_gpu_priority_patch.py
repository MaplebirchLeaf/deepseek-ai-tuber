"""Synthetic artifacts only; no Wine, account files, native SDK or network calls."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from tools.compat.companion import prepare_gpu_priority_patch as patcher


def fixture_app(tmp_path, monkeypatch, source=None):
    app = tmp_path / 'app.content'
    (app / 'resource/js').mkdir(parents=True)
    (app / 'package.json').write_text('{"version":"13.2.3"}')
    original = source or ('const before=1;' + patcher.ANCHOR
                          + 'globalThis.nativeResult=e;})()}),[]);const after=2;')
    target = app / patcher.TARGET
    target.write_text(original)
    monkeypatch.setattr(patcher, 'EXPECTED_SHA256', hashlib.sha256(original.encode()).hexdigest())
    return app, target, original.encode()


def test_prepare_only_keeps_vendor_bytes_and_creates_private_hash_backups(tmp_path, monkeypatch):
    app, target, original = fixture_app(tmp_path, monkeypatch)
    output = tmp_path / 'review'
    plan = patcher.prepare(app, output)
    assert target.read_bytes() == original
    assert plan['prepared_only'] and plan['app_not_modified'] and plan['app_not_restarted']
    assert plan['environment_not_modified'] and plan['platform_network_calls'] == 0
    assert (output / 'original.js').read_bytes() == original
    candidate = (output / 'candidate.js').read_text()
    assert candidate.replace(patcher.GUARD, '', 1).encode() == original
    assert candidate.count(patcher.GUARD) == 1
    assert output.stat().st_mode & 0o777 == 0o700
    for name in ['original.js', 'candidate.js', 'plan.json']:
        assert (output / name).stat().st_mode & 0o777 == 0o600
    assert json.loads((output / 'plan.json').read_text()) == plan


@pytest.mark.parametrize('change', ['version', 'hash', 'missing_anchor', 'duplicate_anchor'])
def test_version_hash_and_unique_anchor_fail_before_any_output(tmp_path, monkeypatch, change):
    app, target, _ = fixture_app(tmp_path, monkeypatch)
    if change == 'version':
        (app / 'package.json').write_text('{"version":"13.2.4"}')
    elif change == 'hash':
        target.write_text(target.read_text() + 'changed')
    else:
        text = 'unrelated' if change == 'missing_anchor' else patcher.ANCHOR * 2
        target.write_text(text)
        monkeypatch.setattr(patcher, 'EXPECTED_SHA256', hashlib.sha256(text.encode()).hexdigest())
    with pytest.raises(ValueError):
        patcher.prepare(app, tmp_path / 'review')
    assert not (tmp_path / 'review').exists()


def test_symlinks_existing_output_and_relative_paths_are_refused(tmp_path, monkeypatch):
    app, target, _ = fixture_app(tmp_path, monkeypatch)
    output = tmp_path / 'existing'
    output.mkdir()
    with pytest.raises(ValueError):
        patcher.prepare(app, output)
    alias = tmp_path / 'alias'
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        patcher.prepare(app, alias / 'review')
    real = target.with_suffix('.original')
    target.rename(real)
    target.symlink_to(real)
    with pytest.raises(ValueError):
        patcher.prepare(app, tmp_path / 'review')
    assert not (tmp_path / 'review').exists()
    with pytest.raises(ValueError):
        patcher.prepare(Path('relative'), tmp_path / 'other')


@pytest.mark.parametrize('flag, skipped', [('1', True), ('0', False), ('true', False), (None, False)])
def test_explicit_flag_skips_native_probe_without_faking_a_response(flag, skipped):
    original = patcher.ANCHOR + 'globalThis.nativeResult=e;})()}),[]);'
    candidate = patcher.patch_source(original)
    harness = r'''
const vm = require('node:vm');
const input=JSON.parse(process.argv[1]);
let calls=0;const logs=[];
const context={process:{env:input.flag===null?{}:{DFY_WINE_DISABLE_GPU_PRIORITY_PROBE:input.flag}},
 n:{useEffect(fn){fn();}},S:{default:{info(...args){logs.push(args);}}},
 ve:{mediasdkPbWeb:{call:{msapi:{async GetGpuPriority(){calls++;return {native:true};}}}}}};
vm.runInNewContext(input.code,context);
setImmediate(()=>console.log(JSON.stringify({calls,logs,
 status:context.__DFY_GPU_PRIORITY_PROBE_STATUS__??null,result:context.nativeResult??null})));
'''
    result = subprocess.run(['node', '-e', harness, json.dumps({'flag': flag, 'code': candidate})],
                            capture_output=True, text=True, timeout=5, check=True)
    actual = json.loads(result.stdout)
    assert actual['calls'] == (0 if skipped else 1)
    if skipped:
        assert actual['status'] == {'state': 'unsupported', 'reason': 'wine_compatibility_flag'}
        assert actual['result'] is None
        assert actual['logs'] == [['[compat]gpu_priority_v2 unsupported; skipped']]
    else:
        assert actual['status'] is None and actual['result'] == {'native': True}
