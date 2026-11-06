"""Build guards do not execute Wine or overwrite an existing compatibility DLL."""
from pathlib import Path

import pytest

from tools.companion_events import build_visible_native as builder


def prefix_at(path):
    path.mkdir(mode=0o700)
    (path/'system.reg').write_text('not a real Wine prefix; guard fixture only')
    (path/'drive_c').mkdir()
    return path


def test_simpledom_build_requires_an_explicit_dedicated_owned_prefix(tmp_path,monkeypatch):
    monkeypatch.setattr(builder.subprocess,'run',lambda *_a,**_kw:pytest.fail('invalid paths must not run a compiler'))
    with pytest.raises(ValueError,match='simpledom_prefix_required'):
        builder.build(tmp_path/'missing-toolchain',tmp_path/'output',with_simpledom=True)
    home=tmp_path/'home';home.mkdir()
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:home))
    default=prefix_at(home/'.wine')
    with pytest.raises(ValueError,match='owned_dedicated_wine_prefix_required'):
        builder.simpledom_prefix(default)
    owned=prefix_at(tmp_path/'dedicated')
    assert builder.simpledom_prefix(owned)==owned
    owned.chmod(0o755)
    with pytest.raises(ValueError,match='owned_dedicated_wine_prefix_required'):
        builder.simpledom_prefix(owned)


def test_simpledom_rebuild_cannot_replace_the_old_proxy_or_uninstaller(tmp_path,monkeypatch):
    prefix=prefix_at(tmp_path/'prefix')
    output=tmp_path/'active';output.mkdir(mode=0o700)
    old=output/'simpledom_registry.exe';old.write_bytes(b'keep previous rollback helper')
    monkeypatch.setattr(builder.subprocess,'run',lambda *_a,**_kw:pytest.fail('must reject before running a compiler'))
    with pytest.raises(ValueError,match='fresh_simpledom_build_directory_required'):
        builder.build(tmp_path/'toolchain',output,with_simpledom=True,prefix=prefix)
    assert old.read_bytes()==b'keep previous rollback helper'


def test_pinned_idl_and_original_license_notice_are_preserved():
    import hashlib
    import json
    source=Path(builder.__file__).with_name('vendor')/'isimpledom/ISimpleDOMNode.idl'
    metadata=json.loads(source.with_name('SOURCE.json').read_text())
    assert hashlib.sha256(source.read_bytes()).hexdigest()==builder.SIMPLEDOM_IDL_SHA256==metadata['sha256']
    assert 'Version: MPL 1.1/GPL 2.0/LGPL 2.1' in source.read_text()
    assert metadata['url'].startswith('https://raw.githubusercontent.com/chromium/chromium/136.0.7103.59/')
