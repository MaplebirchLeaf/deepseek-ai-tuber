"""Management uses only the attested helper; fixtures never execute Wine."""
import hashlib
import json
from pathlib import Path

import pytest

from tools.companion_events import manage_simpledom as manager


@pytest.fixture
def setup(tmp_path,monkeypatch):
    def artifact(name):
        path=tmp_path/name;path.write_bytes(name.encode());path.chmod(0o700)
        return str(path),hashlib.sha256(path.read_bytes()).hexdigest()
    image,image_hash=artifact('直播伴侣.exe')
    helper,helper_hash=artifact('visible_native.exe')
    _,helper_so_hash=artifact('visible_native.exe.so')
    proxy,proxy_hash=artifact('visible_dom_proxy.dll.so')
    registry,registry_hash=artifact('simpledom_registry.exe')
    _,registry_so_hash=artifact('simpledom_registry.exe.so')
    runtime=tmp_path/'runtime.json'
    runtime.write_text(json.dumps({'WINEPREFIX':str(tmp_path/'prefix'),'WINELOADER':'owned-loader',
        'FISH_API_KEY':'never inherit this'}));runtime.chmod(0o600)
    config=dict(schema=1,scope='companion_visible_ui',image_path=image,image_sha256=image_hash,
        prefix=str(tmp_path/'prefix'),runtime_env=str(runtime),helper_path=helper,
        helper_sha256=helper_hash,helper_so_sha256=helper_so_hash,
        simpledom_compat=dict(schema=1,proxy_path=proxy,proxy_sha256=proxy_hash,
            registry_helper_path=registry,registry_helper_sha256=registry_hash,
            registry_helper_so_sha256=registry_so_hash))
    manifest=tmp_path/'manifest.json'
    def save():manifest.write_text(json.dumps(config));manifest.chmod(0o600)
    save();calls=[]
    monkeypatch.setattr(manager.native,'desktop_unlocked',lambda:None)
    monkeypatch.setattr(manager.native,'process_identity',lambda *_a:{123:'generation'})
    monkeypatch.setattr(manager.native,'display_environment',lambda _p:{'DISPLAY':':fixture'})
    def run(_self,command,environment,*,timeout):
        calls.append((command,environment,timeout))
        assert command[0]==registry and len(command)==2 and timeout==8
        assert 'FISH_API_KEY' not in environment and environment['DISPLAY']==':fixture'
        value={'safe':True,'present':[False,False],'installed':False} if command[1]=='status' else {'result':0}
        return 0,json.dumps(value).encode()
    monkeypatch.setattr(manager.native.NativeReader,'_run',run)
    return manifest,config,save,calls


@pytest.mark.parametrize('action',['status','install','uninstall'])
def test_fixed_action_and_attested_runtime_without_secret_inheritance(setup,action):
    manifest,_config,_save,calls=setup
    result=manager.manage(manifest,action)
    assert result.get('result',0)==0 and calls[0][0][1]==action
    assert (manifest.parent/'simpledom-management.lock').stat().st_mode&0o777==0o600


def test_invalid_action_is_inert_even_without_a_manifest(monkeypatch):
    monkeypatch.setattr(manager.native,'private_json',lambda *_a:pytest.fail('invalid action must not read files'))
    with pytest.raises(ValueError,match='invalid_simpledom_action'):
        manager.manage('/missing/manifest.json','arbitrary-command')


@pytest.mark.parametrize('change',['no_compat','bad_manifest','changed_hash','no_process','locked'])
def test_invalid_context_never_starts_a_helper(setup,monkeypatch,change):
    manifest,config,save,calls=setup
    if change=='no_compat':config.pop('simpledom_compat');save()
    elif change=='bad_manifest':config['extra']='not allowed';save()
    elif change=='changed_hash':Path(config['simpledom_compat']['proxy_path']).write_bytes(b'changed')
    elif change=='no_process':
        monkeypatch.setattr(manager.native,'process_identity',lambda *_a:(_ for _ in ()).throw(ValueError('unique_companion_required')))
    elif change=='locked':
        monkeypatch.setattr(manager.native,'desktop_unlocked',lambda:(_ for _ in ()).throw(ValueError('locked')))
    with pytest.raises(ValueError):manager.manage(manifest,'install')
    assert calls==[]


def test_receipt_after_a_process_generation_change_is_rejected(setup,monkeypatch):
    manifest,_config,_save,calls=setup
    identities=iter([{123:'generation'},{123:'generation'},{123:'restarted'}])
    monkeypatch.setattr(manager.native,'process_identity',lambda *_a:next(identities))
    with pytest.raises(ValueError,match='configuration_or_process_changed'):
        manager.manage(manifest,'status')
    assert len(calls)==1


def test_malformed_or_unknown_receipt_is_never_echoed(setup,monkeypatch):
    manifest,_config,_save,_calls=setup
    monkeypatch.setattr(manager.native.NativeReader,'_run',lambda *_a,**_kw:(0,b'{"safe":true,"present":[true,true],"installed":true,"private":"never echo"}'))
    with pytest.raises(ValueError,match='invalid_simpledom_receipt'):
        manager.manage(manifest,'status')


def test_dependency_change_during_the_call_invalidates_its_receipt(setup,monkeypatch):
    manifest,config,_save,_calls=setup
    def run(*_a,**_kw):
        Path(config['simpledom_compat']['proxy_path']).write_bytes(b'changed during operation')
        return 0,b'{"result":0}'
    monkeypatch.setattr(manager.native.NativeReader,'_run',run)
    with pytest.raises(ValueError,match='target_or_helper_changed'):
        manager.manage(manifest,'install')


def test_management_lock_cannot_follow_a_symlink_or_touch_its_target(setup):
    manifest,_config,_save,calls=setup
    target=manifest.parent/'unrelated.txt';target.write_text('preserve this')
    (manifest.parent/'simpledom-management.lock').symlink_to(target)
    with pytest.raises(OSError):manager.manage(manifest,'status')
    assert not calls and target.read_text()=='preserve this'
