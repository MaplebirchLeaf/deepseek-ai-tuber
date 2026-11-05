"""Game stream gain never targets the shared broadcaster or a reused PipeWire node."""
import json
from types import SimpleNamespace

import pytest

from utils.game_audio import GameAudioPolicy, save_preference


def setup(tmp_path):
    config=tmp_path/'private/game-audio.json';save_preference(25,path=config)
    nodes=[{'id':10,'info':{'props':{'media.class':'Stream/Output/Audio','application.process.id':42,'object.serial':500}}},
           {'id':11,'info':{'props':{'media.class':'Stream/Output/Audio','application.process.id':99,'object.serial':501}}},
           {'id':12,'info':{'props':{'media.class':'Audio/Sink','object.serial':502}}}]
    volume={10:1.0,11:.8,12:1.0};calls=[];clock=[10.0]
    def run(args,**kwargs):
        calls.append(args)
        if args==['/usr/bin/pw-dump']:return SimpleNamespace(returncode=0,stdout=json.dumps(nodes))
        if args[0]=='/usr/bin/wpexec':
            expected=json.loads(args[2]);target=next((n for n in nodes if n['info']['props'].get('object.serial')==expected['serial'] and n['info']['props'].get('application.process.id')==expected['pid']),None)
            if target is None:return SimpleNamespace(returncode=1,stdout='')
            volume[target['id']]=expected['percent']/100
            return SimpleNamespace(returncode=0,stdout='GAME_AUDIO_BOUND_APPLIED\n')
        node=int(args[2]);assert node==10
        if args[1]=='get-volume':return SimpleNamespace(returncode=0,stdout=f'Volume: {volume[node]:.2f} [MUTED]')
        pytest.fail('only bound-object writes are permitted')
    policy=GameAudioPolicy(path=config,run=run,clock=lambda:clock[0])
    policy.game_identity=lambda pid,start:pid==42 and start=='owned-start'
    return policy,config,nodes,volume,calls,clock


def test_only_owned_game_stream_changes_once_and_preserves_muting_and_other_tracks(tmp_path):
    policy,config,_,volume,calls,clock=setup(tmp_path)
    result=policy.poll({42:'owned-start',99:'another-process'})
    assert result['changed']==1 and volume=={10:.25,11:.8,12:1.0}
    assert result['streams'][0]['before']=='Volume: 1.00 [MUTED]'
    assert result['streams'][0]['after']=='Volume: 0.25 [MUTED]'
    assert all('@DEFAULT' not in str(call) and 'set-mute' not in call for call in calls)
    clock[0]+=5;assert policy.poll({42:'owned-start'})['changed']==0
    assert sum(call[0]=='/usr/bin/wpexec' for call in calls)==1
    assert config.stat().st_mode&0o777==0o600 and config.parent.stat().st_mode&0o777==0o700


def test_changed_serial_during_preapply_read_is_rejected_without_volume_write(tmp_path):
    policy,_,nodes,_,calls,_=setup(tmp_path);original=policy.run;reads=0
    def run(args,**kwargs):
        nonlocal reads
        if args==['/usr/bin/pw-dump']:
            reads+=1
            if reads==2:nodes[0]['info']['props']['object.serial']=999
        return original(args,**kwargs)
    policy.run=run
    result=policy.poll({42:'owned-start'})
    assert result['changed']==0 and result['error']=='game_audio_identity_changed'
    assert not any(call[1:2]==['set-volume'] for call in calls)


def test_node_id_reuse_after_last_snapshot_cannot_retarget_the_bound_write(tmp_path):
    policy,_,nodes,volume,calls,_=setup(tmp_path);original=policy.run
    def run(args,**kwargs):
        if args[0]=='/usr/bin/wpexec':
            nodes[0]['info']['props'].update({'object.serial':999,'application.process.id':99})
        return original(args,**kwargs)
    policy.run=run
    result=policy.poll({42:'owned-start'})
    assert result['changed']==0 and result['attempted']==1 and result['error']
    assert volume=={10:1.0,11:.8,12:1.0}
    assert not any(call[1:2]==['set-volume'] for call in calls)


def test_reused_pid_disabled_or_missing_policy_performs_no_audio_commands(tmp_path):
    policy,_,_,_,calls,_=setup(tmp_path)
    assert policy.poll({42:'reused-start'})['changed']==0 and calls==[]
    missing=GameAudioPolicy(path=tmp_path/'missing.json',run=lambda *_a,**_k:pytest.fail('unconfigured audio command'))
    assert missing.poll({42:'owned-start'})['changed']==0


def test_saved_volume_change_reapplies_only_owned_stream_without_restart(tmp_path):
    policy,config,_,volume,calls,clock=setup(tmp_path)
    assert policy.poll({42:'owned-start'})['changed']==1
    save_preference(20,path=config)
    clock[0]+=5
    result=policy.poll({42:'owned-start'})
    assert result['changed']==1 and volume=={10:.2,11:.8,12:1.0}
    assert sum(call[0]=='/usr/bin/wpexec' for call in calls)==2
    save_preference(25,path=config)
    clock[0]+=5
    assert policy.poll({42:'owned-start'})['changed']==1
    assert volume=={10:.25,11:.8,12:1.0}
    save_preference(0,path=config)
    clock[0]+=5
    assert policy.poll({42:'owned-start'})['changed']==1
    assert volume=={10:0,11:.8,12:1.0}


def test_changed_unsafe_preference_stops_writing_instead_of_reapplying_old_gain(tmp_path):
    policy,config,_,volume,calls,clock=setup(tmp_path)
    policy.poll({42:'owned-start'})
    config.chmod(0o644)
    clock[0]+=5
    result=policy.poll({42:'owned-start'})
    assert result['error']=='game_audio_preference_invalid'
    assert volume=={10:.25,11:.8,12:1.0}
    assert sum(call[0]=='/usr/bin/wpexec' for call in calls)==1


def test_invalid_or_publicly_readable_preference_is_not_used(tmp_path):
    config=tmp_path/'game-audio.json';config.write_text('{"schema":1,"app_id":4348910,"volume_percent":25}')
    config.chmod(0o644)
    with pytest.raises(ValueError):GameAudioPolicy(path=config)
    with pytest.raises(ValueError):save_preference(True,path=tmp_path/'bad.json')


def test_real_process_identity_requires_game_executable_appid_uid_and_start(tmp_path):
    policy,_,_,_,_,_=setup(tmp_path);del policy.game_identity
    proc=tmp_path/'proc';game=proc/'42';game.mkdir(parents=True)
    fields=['0']*23;fields[0]='S';fields[19]='12345'
    (game/'stat').write_text('42 (test game) '+' '.join(fields))
    (game/'cmdline').write_bytes(b'Z:\\Steam\\Probably Stolen.exe\0')
    (game/'environ').write_bytes(b'SteamAppId=4348910\0SteamGameId=4348910\0')
    policy.proc_root=proc
    assert policy.game_identity(42,'12345')
    assert not policy.game_identity(42,'new-start')
    (game/'cmdline').write_bytes(b'/usr/bin/python3\0')
    assert not policy.game_identity(42,'12345')
