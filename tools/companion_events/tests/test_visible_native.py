"""Native adapter boundary tests; no Wine, account, window or input calls."""
import json
from pathlib import Path
import signal
import threading
import subprocess

import pytest

from tools.companion_events import visible_native as native


def test_hashing_keeps_python310_compatible_and_exact(monkeypatch, tmp_path):
    import hashlib
    from tools import show_local_evidence
    payload = b'bounded source hash fixture' * 20000
    path = tmp_path/'source.wav'
    path.write_bytes(payload)
    path.chmod(0o600)
    monkeypatch.delattr(hashlib, 'file_digest', raising=False)
    expected = hashlib.sha256(payload).hexdigest()
    assert native.file_hash(path) == expected
    monkeypatch.setattr(show_local_evidence.subprocess, 'check_output', lambda *_a, **_kw: '{}')
    assert show_local_evidence.media(path)['sha256'] == expected


def encoded(*extra, truncated=0):
    frames = [{'identity': {'hwnd': '0x100ac', 'windows_pid': 32}},
              {'panel': 'comments', 'bounds_valid': True, 'bounds': [1, 2, 300, 400]},
              {'control_anchor': {'group_id':-339,'button_id':-337}},
              *extra, {'summary': {'start_button': True, 'end_button': False, 'truncated': truncated,
                  'live_state_source':'companion_main_live_control', 'control_verified':True,
                  'control_groups':1,'control_buttons':1,'control_cache_hit':0}}]
    return '\n'.join(json.dumps(frame) for frame in frames).encode()


def process(root, pid=10, *, prefix='/private/prefix', child=False, service=True):
    folder = root/str(pid)
    folder.mkdir()
    (folder/'cmdline').write_bytes(b'Z:/private/webcast_mate/13.2.4/\xe7\x9b\xb4\xe6\x92\xad\xe4\xbc\xb4\xe4\xbe\xa3.exe\0'
                                     + (b'--type=renderer\0' if child else b''))
    (folder/'environ').write_bytes(b'WINEPREFIX=' + prefix.encode() + b'\0OPENAI_API_KEY=not_returned')
    (folder/'cgroup').write_text('dafeiyu-companion.service' if service else 'other.service')
    (folder/'stat').write_text(f'{pid} (Companion) ' + ' '.join(['S'] + ['0'] * 18 + ['100']))
    return folder


def test_disabled_does_not_even_read_missing_configuration(monkeypatch):
    monkeypatch.setattr(native, 'private_json', lambda _: pytest.fail('disabled must be inert'))
    assert native.NativeReader('/missing/config').snapshot()['connection'] == 'disconnected'


def test_callable_close_is_inert_after_shutdown(monkeypatch):
    reader = native.NativeSnapshot(native.ROOT, '/missing/config')
    reader.close()
    monkeypatch.setattr(native, 'private_json', lambda _: pytest.fail('closed reader must not read configuration'))
    with pytest.raises(ValueError, match='reader_closed'):
        reader()


def test_close_cancels_only_its_own_helper_and_discards_the_result(monkeypatch):
    started, killed = threading.Event(), threading.Event()
    targets, failures = [], []
    class Child:
        pid = 4242
        returncode = None
        def poll(self):
            return self.returncode
        def communicate(self, *_args, **_kwargs):
            started.set()
            assert killed.wait(1)
            self.returncode = -9
            return b'private incomplete data', None
    child = Child()
    def spawn(*_args, **kwargs):
        assert kwargs['start_new_session'] is True
        return child
    def kill(pid, sig):
        targets.append((pid, sig))
        killed.set()
    monkeypatch.setattr(native.subprocess, 'Popen', spawn)
    monkeypatch.setattr(native.os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(native.os, 'killpg', kill)
    reader = native.NativeReader('/unused')
    def run():
        try:
            reader._run(['fixed-helper'], {}, timeout=.5)
        except ValueError as error:
            failures.append(str(error))
    thread = threading.Thread(target=run)
    thread.start()
    assert started.wait(1)
    reader.close()
    thread.join(1)
    assert not thread.is_alive()
    assert targets == [(4242, signal.SIGKILL)]
    assert failures == ['reader_closed'] and reader._child is None


def test_only_explicit_public_frames_are_returned_with_opaque_local_identity():
    view = native.parse_frames(encoded(), {10: '100'}, 'a' * 64)
    assert view['source'] == 'companion_visible_ui' and view['live_state'] == 'offline'
    assert len(view['identity']) == 64 and view['rows'] == []
    assert view['panels'] == {'comments': [1, 2, 300, 400]}


def test_panel_cache_comes_only_from_verified_native_public_frames_and_keeps_external_schema():
    frames = [json.loads(line) for line in encoded().splitlines()]
    frames[1]['unique_id'] = -42
    cache = {}
    view = native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),
                               {10:'100'}, 'a'*64, cache_out=cache)
    assert cache == {'identity': {'hwnd':'0x100ac','windows_pid':32}, 'panels': {'comments':-42}, 'control_group':-339}
    assert view['panels'] == {'comments':[1,2,300,400]}
    reader = native.NativeReader('/unused')
    reader._panel_cache = {'generation':{10:'100'},'image':'a'*64,**cache}
    assert reader._cache_hint({10:'100'},'a'*64) == '0x100ac,32,-42,0,-339'
    assert reader._cache_hint({10:'101'},'a'*64) is None
    assert reader._cache_hint({10:'100'},'b'*64) is None


def test_public_panel_generation_changes_identity_but_resizing_does_not():
    frames = [json.loads(line) for line in encoded().splitlines()]
    frames[1]['unique_id'] = -42
    def identity():
        return native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),
                                    {10:'100'},'a'*64)['identity']
    before = identity()
    frames[1]['bounds'] = [20,30,400,500]
    assert identity() == before
    frames[1]['unique_id'] = -43
    assert identity() != before


def test_transitional_live_control_does_not_change_the_public_panel_identity():
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames[1]['unique_id']=-42
    frames[-1]['summary'].update(start_button=False,end_button=True)
    live=native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),{10:'100'},'a'*64)
    frames=[frame for frame in frames if 'control_anchor' not in frame]
    frames[-1]['summary'].update(control_verified=False,control_groups=0,control_buttons=0,
                                  start_button=False,end_button=False)
    unknown=native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),{10:'100'},'a'*64)
    assert live['live_state']=='live' and unknown['live_state']=='unknown'
    assert unknown['identity']==live['identity']


def test_unproven_control_hint_is_only_a_generation_bound_cache_hint_not_live_proof():
    frames=[json.loads(line) for line in encoded().splitlines() if 'control_anchor' not in json.loads(line)]
    frames[1]['unique_id']=-42
    frames[-1]['summary'].update(control_verified=False,control_groups=0,control_buttons=0,
        start_button=False,end_button=False,control_group_hint=-339)
    raw=b'\n'.join(json.dumps(frame).encode() for frame in frames)
    cache={}
    view=native.parse_frames(raw,{10:'100'},'a'*64,cache_out=cache)
    assert view['live_state']=='unknown' and cache['control_group']==-339
    reader=native.NativeReader('/unused')
    reader._panel_cache={'generation':{10:'100'},'image':'a'*64,**cache}
    assert reader._cache_hint({10:'100'},'a'*64)=='0x100ac,32,-42,0,-339'
    assert reader._cache_hint({10:'101'},'a'*64) is None
    assert reader._cache_hint({10:'100'},'b'*64) is None
    # A hint cannot make an absent before/after proof claim START or OVER.
    frames[-1]['summary']['end_button']=True
    with pytest.raises(native.ReaderRejected):
        native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),{10:'100'},'a'*64)


@pytest.mark.parametrize('hint',[True,None,1,-2**31,'-339',-340])
def test_invalid_or_conflicting_control_cache_hint_is_rejected(hint):
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames[-1]['summary']['control_group_hint']=hint
    with pytest.raises(native.ReaderRejected):
        native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),{10:'100'},'a'*64)


@pytest.mark.parametrize('hint',[0,-339])
def test_verified_control_anchor_remains_the_fresh_cache_authority(hint):
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames[-1]['summary']['control_group_hint']=hint
    cache={}
    view=native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),
                             {10:'100'},'a'*64,cache_out=cache)
    assert view['live_state']=='offline' and cache['control_group']==-339


def test_legacy_unknown_control_cannot_supply_a_cache_hint():
    frames=[json.loads(line) for line in encoded().splitlines() if 'control_anchor' not in json.loads(line)]
    frames[-1]['summary'].pop('live_state_source')
    frames[-1]['summary'].update(control_group_hint=-339,start_button=False,end_button=False)
    with pytest.raises(native.ReaderRejected,match='invalid_native_control_hint'):
        native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),{10:'100'},'a'*64)


@pytest.mark.parametrize('identifier', [True,0,1,-2**31,'-42'])
def test_cache_rejects_non_negative_or_invalid_public_object_id(identifier):
    frames = [json.loads(line) for line in encoded().splitlines()]
    frames[1]['unique_id'] = identifier
    with pytest.raises(ValueError):
        native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),
                            {10:'100'}, 'a'*64, cache_out={})


def test_incomplete_rows_are_discarded_without_disconnecting_complete_public_rows():
    row = {'row_id': 'ia2:-12', 'kind': 'comment', 'nickname': '观众', 'text': '完整评论',
           'quantity': None, 'self': None, 'value_diamonds': None}
    partial = {**row, 'row_id': 'ia2:-13', 'text': '截断的开头'}
    view = native.parse_frames(encoded({'row': partial, 'complete': False},
        {'row': row, 'complete': True}, truncated=3), {10: '100'}, 'a' * 64)
    assert view['rows'] == [row]
    assert view['diagnostic']['truncated'] == 3


@pytest.mark.parametrize('complete', [None, 1, 'true'])
def test_row_requires_explicit_native_completeness(complete):
    frame = {'row': {'row_id': 'ia2:-12'}}
    if complete is not None:
        frame['complete'] = complete
    with pytest.raises(ValueError):
        native.parse_frames(encoded(frame), {10: '100'}, 'a' * 64)


def test_actual_native_child_window_prefers_latest_public_rows_but_preserves_row_text_order(tmp_path):
    # Compile only the source's pure traversal policy: no Wine, COM, windows or
    # target application is loaded by this regression.
    source = Path(native.__file__).with_suffix('.c')
    harness = tmp_path/'policy.c'
    harness.write_text('#define VISIBLE_NATIVE_POLICY_TEST\n#include "' + str(source) + '"\n'
        'int main(void) {\n'
        ' struct ChildWindow tail=child_window(100, 0);\n'
        ' if(tail.start!=36 || tail.count!=64 || !tail.reverse) return 1;\n'
        ' if(child_index(tail,0)!=63 || tail.start+child_index(tail,0)!=99) return 2;\n'
        ' if(tail.start+child_index(tail,31)!=68) return 3;\n'
        ' struct ChildWindow row=child_window(100, 1);\n'
        ' if(row.start!=0 || row.count!=64 || row.reverse || child_index(row,0)!=0) return 4;\n'
        ' struct ChildWindow latest=child_batch(tail,0), next=child_batch(tail,8);\n'
        ' if(latest.start!=92 || latest.count!=8 || latest.start+child_index(latest,0)!=99) return 5;\n'
        ' if(next.start!=84 || next.count!=8 || next.start+child_index(next,0)!=91) return 6;\n'
        ' struct ChildWindow fragments=child_batch(row,8);\n'
        ' if(fragments.start!=8 || fragments.count!=8 || fragments.reverse) return 7;\n'
        ' struct ChildWindow short_tail=child_batch(child_window(9,0),8);\n'
        ' if(short_tail.start!=0 || short_tail.count!=1 || !short_tail.reverse) return 8;\n'
        ' return 0; }\n')
    binary = tmp_path/'policy'
    subprocess.run(['/usr/bin/cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(harness), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_discovery_uses_the_same_tail_policy_as_public_lists(tmp_path):
    source = Path(native.__file__).with_suffix('.c')
    text = source.read_text()
    # Use the actual call site, not a separate imitation of its arguments.
    statement = next(line.strip() for line in text.splitlines() if 'struct ChildWindow window=child_window(total,' in line)
    harness = tmp_path/'discovery.c'
    harness.write_text('#define VISIBLE_NATIVE_POLICY_TEST\n#define discovering 1\n#include <stddef.h>\n#include "'+str(source)+'"\n'
        'int main(void){ long total=100; void *row=0;\n'+statement+'\n'
        'return window.start!=36 || !window.reverse || child_index(window,0)!=63; }\n')
    binary = tmp_path/'discovery'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_only_active_public_fold_entries_with_one_nickname_can_be_typed_entrances(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    start=source.index('static int observed_entrance(')
    function=source[start:source.index('\nstatic ',start+1)]
    harness=tmp_path/'entrance.c'
    harness.write_text('typedef unsigned short WCHAR;\n'+function+'\n'
        'int main(void){\n'
        ' if(!observed_entrance(1,1,u"viewer",u"来了")) return 1;\n'
        ' if(!observed_entrance(1,1,u"viewer",u" \\u00a0来了 ")) return 2;\n'
        ' if(observed_entrance(0,1,u"viewer",u"来了")) return 3;\n'
        ' if(observed_entrance(1,0,u"viewer",u"来了")) return 4;\n'
        ' if(observed_entrance(1,2,u"viewer",u"来了")) return 5;\n'
        ' if(observed_entrance(1,1,u"",u"来了")) return 6;\n'
        ' if(observed_entrance(1,1,u"viewer",u"我来了")) return 7;\n'
        ' if(observed_entrance(1,1,u"viewer",u"来了 PRIVATE_CANARY")) return 8;\n'
        ' return observed_entrance(1,1,u"viewer",u"进入直播间");}\n')
    binary=tmp_path/'entrance'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_flattened_entrance_requires_the_exact_active_system_template(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    start=source.index('static void recover_folded_entrance(')
    function=source[start:source.index('\nstatic ',start+1)]
    harness=tmp_path/'entry-template.c'
    harness.write_text('#include <string.h>\n#include <assert.h>\n'
        'typedef unsigned short WCHAR;\n#define SecureZeroMemory(p,n) memset(p,0,n)\n'
        'struct Row {const char *kind;WCHAR text[4096],nickname[256];'
        'unsigned text_length,nickname_length,nickname_spans;int folded_entry_candidate;};\n'+function+'''
int main(void) {
    struct Row row={.kind="notice",.text=u"Viewer  来了",.text_length=10,.folded_entry_candidate=1};
    recover_folded_entrance(&row);
    assert(!strcmp(row.kind,"entrance") && row.text_length==2 && row.nickname_length==6);
    assert(!memcmp(row.nickname,u"Viewer",7*sizeof(WCHAR)));
    for(unsigned mode=0;mode<5;mode++) {
        row=(struct Row){.kind="notice",.text=u"Viewer 来了",.text_length=9,.folded_entry_candidate=1};
        if(mode==0)row.folded_entry_candidate=0;
        if(mode==1)row.kind="comment";
        if(mode==2)row.nickname_spans=2;
        if(mode==3){memcpy(row.text,u"Viewer 点赞了",11*sizeof(WCHAR));row.text_length=10;}
        if(mode==4){memcpy(row.text,u"Viewer来了",9*sizeof(WCHAR));row.text_length=8;}
        const char *kind=row.kind;recover_folded_entrance(&row);assert(row.kind==kind);
    }
    return 0;
}
''')
    subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(tmp_path/'entry-template')],check=True)
    subprocess.run([str(tmp_path/'entry-template')],check=True)


@pytest.mark.parametrize('kind,text,nickname,expected',[
    ('gift','Viewer  送出 小心心   x1','',1),
    ('gift','送出 小心心 x 2','Viewer :',2),
    ('comment','Viewer 送出 小心心 x1','',None),
    ('notice','Viewer 送出 小心心 x1','',None),
    ('gift','Viewer 送出 小心心 x01','',None),
    ('gift','Viewer 送出 小心心 x0','',None),
    ('gift','Viewer 送出 小心心 x1000001','',None),
    ('gift','Viewer 送出 小心心 x1 未核实尾文','',None),
    ('gift','Viewer 送出 小心心 x1','Other',None),
    ('gift','Viewer 送出 未知礼物 x1','',None),
    ('gift','Viewer 送出 小心心 x1 送出 小心心 x2','',None),
    ('gift','Viewer 小心心 x1','',None),
])
def test_only_complete_typed_system_gift_templates_recover_explicit_counts(kind,text,nickname,expected):
    row={'kind':kind,'text':text,'nickname':nickname}
    before=dict(row)
    recovered=native._system_gift_template(row,{'小心心':1})
    assert (None if recovered is None else recovered[0])==expected
    assert row==before
    if recovered:
        assert recovered[1]==1 and len(recovered[2])==64 and recovered[3]=='Viewer'


def test_actual_c_complete_summary_accepts_only_fixed_uid_diagnostics(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    start=source.index('printf("{\\"summary\\":{\\"nodes\\":')
    statement=source[start:source.index('\n    return verified',start)]
    harness=tmp_path/'summary.c'
    harness.write_text('''#include <stdio.h>
static double now(void){return 0.;}
int main(void){
 unsigned nodes=52,ia2_count=52,attributes_count=52,panels=2,private_skipped=0,names_read=10;
 unsigned comments_empty=0,gifts_empty=0,start_button=0,end_button=1,control_verified=1,control_cache_hit=1;
 int control_group_hint=-339;
 unsigned truncated=0,discovery_nodes=0,public_nodes=52,discovery_cuts=0,public_cuts=0;
 unsigned incomplete_rows=0,tail_windows=0,rows_emitted=4,row_quota=16,cache_hits=2;
 unsigned main_fallback_attempted=0,main_fallback_nodes=0,control_checks=2;
 unsigned long long control_ms=1,cache_ms=2,discovery_ms=0,public_ms=300;
 unsigned viewer_proxy_registered=1,uid_outcomes[7]={1,2,3,4,5,6,7},uid_recheck_failed=0;
 unsigned target_verified=1,verified=1;
 const char *read_phase="public",*read_step="summary";double deadline=1.;
'''+statement+'return 0;}\n')
    binary=tmp_path/'summary'
    subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)],check=True)
    summary=subprocess.run([str(binary)],check=True,capture_output=True).stdout
    raw=b'\n'.join(encoded().splitlines()[:-1])+b'\n'+summary
    assert native.terminal_envelope(raw)
    assert native.timeout_summary_count(raw)==1
    parsed=native.parse_frames(raw,{10:'100'},'a'*64)
    assert parsed['diagnostic']['uid_missing']==6
    for key,value in [('uid_ok',True),('uid_missing',-1),('uid_invalid',2049),
            ('uid_interface_failed','PRIVATE_CANARY'),('viewer_proxy_registered',2)]:
        frames=[json.loads(line) for line in raw.splitlines()]
        frames[-1]['summary'][key]=value
        invalid=b'\n'.join(json.dumps(x).encode() for x in frames)+b'\n'
        assert native.timeout_summary_count(invalid)==0
        with pytest.raises(native.ReaderRejected,match='invalid_native_uid_diagnostic'):
            native.parse_frames(invalid,{10:'100'},'a'*64)


def test_native_fold_traversal_excludes_measurement_and_disappearing_copies(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    start=source.index('static int skip_fold_branch(')
    function=source[start:source.index('\nstatic ',start+1)]
    constants=source[source.index('#define FOLD_WRAPPER'):source.index('static const WCHAR *CLASS_NAMES')]
    harness=tmp_path/'fold.c'
    harness.write_text('#include <stdint.h>\ntypedef uint64_t ClassBits;\n'+constants+function+'\n'
        'int main(void){\n'
        ' if(skip_fold_branch(FOLD_WRAPPER,0)) return 1;\n'
        ' if(!skip_fold_branch(0,FOLD_WRAPPER)) return 2;\n'
        ' if(skip_fold_branch(FOLD_VISIBLE,FOLD_WRAPPER)) return 3;\n'
        ' if(!skip_fold_branch(FOLD_ITEM|FOLD_DISAPPEAR,FOLD_WRAPPER|FOLD_VISIBLE)) return 4;\n'
        ' if(!skip_fold_branch(FOLD_ITEM,FOLD_WRAPPER|FOLD_VISIBLE)) return 5;\n'
        ' if(!skip_fold_branch(FOLD_ITEM|FOLD_APPEAR|FOLD_DISAPPEAR,FOLD_VISIBLE)) return 6;\n'
        ' if(skip_fold_branch(FOLD_ITEM|FOLD_APPEAR,FOLD_WRAPPER|FOLD_VISIBLE)) return 7;\n'
        ' return skip_fold_branch(0,FOLD_VISIBLE|FOLD_APPEAR);}\n')
    binary=tmp_path/'fold'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_fixed_native_progress_is_accepted_but_never_treated_as_a_public_row():
    view = native.parse_frames(encoded({'progress': {'phase':'discovery','nodes':32,'public_panels':0}}),
                               {10:'100'},'a'*64)
    assert view['rows'] == []
    with pytest.raises(ValueError):
        native.parse_frames(encoded({'progress': {'phase':'discovery','nodes':32,'public_panels':0,'text':'unscoped'}}),
                            {10:'100'},'a'*64)


def test_timeout_progress_keeps_only_complete_fixed_records_and_bounds_input():
    progress={'phase':'public','step':'name','nodes':68,'public_panels':2}
    good=json.dumps({'progress':progress}).encode()+b'\n'
    private=b'{"row":{"text":"PRIVATE_BODY"}}\n'
    bad=json.dumps({'progress':{**progress,'text':'PRIVATE_BODY'}}).encode()+b'\n'
    assert native.timeout_progress(private+good+bad+b'{"progress":',private)==progress
    assert native.timeout_progress(private+bad,None) is None
    assert native.timeout_progress(good.rstrip(b'\n'),None) is None
    assert native.timeout_progress(b'x'*65537,None) is None
    for field,value in [('step','PRIVATE_BODY'),('step',[]),('nodes',True),('nodes',9999),('public_panels',3)]:
        assert native.fixed_progress({**progress,field:value}) is None
    legacy=json.dumps({'progress':{'phase':'public','nodes':68,'public_panels':2}}).encode()+b'\n'
    assert native.timeout_progress(None,private+legacy)['step']=='unknown'


def test_run_timeout_preserves_only_safe_progress_and_cleans_up_its_own_child(monkeypatch):
    progress={'phase':'public','step':'children','nodes':68,'public_panels':2}
    stderr=json.dumps({'progress':progress}).encode()+b'\n'
    class Child:
        pid=424242;returncode=None;calls=0
        def poll(self):return self.returncode
        def wait(self,timeout):return self.returncode
        def communicate(self,*_args,**_kwargs):
            self.calls+=1
            raise subprocess.TimeoutExpired('private command',8,output=b'PRIVATE_ROW',stderr=stderr)
    child=Child();signals=[]
    def spawn(*_args,**kwargs):
        kwargs['stderr'].write(stderr);kwargs['stderr'].flush()
        return child
    def kill(pid,sig):signals.append((pid,sig));child.returncode=-9
    monkeypatch.setattr(native.subprocess,'Popen',spawn)
    monkeypatch.setattr(native.os,'getpgid',lambda pid:pid)
    monkeypatch.setattr(native.os,'killpg',kill)
    moments=iter([0.,0.,9.]);monkeypatch.setattr(native.time,'monotonic',lambda:next(moments,9.))
    reader=native.NativeReader('/unused')
    with pytest.raises(subprocess.TimeoutExpired) as failure:reader._run(['owned-helper'],{},timeout=8)
    assert failure.value.native_progress==progress and 'PRIVATE' not in repr(failure.value.native_progress)
    assert failure.value.native_transport=={'returncode':None,'summary_frames':0}
    assert signals==[(child.pid,signal.SIGKILL)] and child.calls==1 and reader._child is None


@pytest.mark.parametrize('mode',['valid','nonzero','junk','truncated','running'])
def test_real_terminal_response_is_not_delayed_by_descendant_pipe(tmp_path,mode):
    import os,sys,time
    marker=str(tmp_path/'owned-terminal-descendant');pidfile=tmp_path/'descendant.pid'
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames[-1]['summary'].update(nodes=6,verified=True)
    raw=b'\n'.join(json.dumps(frame).encode() for frame in frames)+b'\n'
    if mode=='junk':raw+=b'APPENDED_GARBAGE\n'
    if mode=='truncated':raw=raw[:-1]
    script=('import subprocess,sys,time;from pathlib import Path;'
        'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(2)",sys.argv[2]],start_new_session=True);'
        'Path(sys.argv[1]).write_text(str(p.pid));'
        'sys.stdout.buffer.write('+repr(raw)+');sys.stdout.flush();'+
        ('time.sleep(2)' if mode=='running' else 'sys.exit('+('2' if mode=='nonzero' else '0')+')'))
    reader=native.NativeReader('/unused');started=time.monotonic()
    try:
        if mode in ('valid','nonzero'):
            code,result=reader._run([sys.executable,'-c',script,str(pidfile),marker],{},timeout=.3)
            assert time.monotonic()-started<.5 and result==raw
            assert code==(2 if mode=='nonzero' else 0)
            if code==0:assert native.parse_frames(result,{10:'100'},'a'*64)['live_state']=='offline'
        else:
            with pytest.raises(subprocess.TimeoutExpired):
                reader._run([sys.executable,'-c',script,str(pidfile),marker],{},timeout=.3)
            assert time.monotonic()-started>=.3
        assert reader._child is None
    finally:
        reader.close()
        if pidfile.exists():
            pid=int(pidfile.read_text())
            try:
                if marker.encode() in (Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\0'):
                    os.kill(pid,signal.SIGKILL)
            except OSError:pass


def test_exited_pipe_drain_rejects_already_arrived_trailing_bytes():
    import os
    raw=encoded()+b'\n';readfd,writefd=os.pipe()
    with os.fdopen(readfd,'rb') as stream:
        try:
            os.write(writefd,b'ALREADY_ARRIVED_GARBAGE\n')
            collected=native.drain_exited_pipe(stream,raw)
            assert collected==raw+b'ALREADY_ARRIVED_GARBAGE\n'
            assert not native.terminal_envelope(collected)
        finally:os.close(writefd)


def test_terminal_envelope_is_only_a_boundary_not_a_field_or_live_validator():
    raw=encoded()+b'\n';assert native.terminal_envelope(raw)
    assert not native.terminal_envelope(raw+raw)
    assert not native.terminal_envelope(raw.rstrip(b'\n'))
    invalid=encoded({'unknown':'PRIVATE'})+b'\n'
    assert native.terminal_envelope(invalid)
    with pytest.raises(native.ReaderRejected):native.parse_frames(invalid,{10:'100'},'a'*64)


@pytest.mark.parametrize('helper_exits',[False,True])
def test_real_timeout_does_not_wait_for_fixture_descendant_pipe_eof(tmp_path,helper_exits):
    import os,sys,time
    marker=str(tmp_path/'owned-descendant')
    pidfile=tmp_path/'descendant.pid'
    summary={'nodes':6,'start_button':True,'end_button':False,'control_verified':True,
        'verified':True,'live_state_source':'companion_main_live_control'}
    script=('import json,subprocess,sys,time;from pathlib import Path;'
        'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(2)",sys.argv[2]],start_new_session=True);'
        'Path(sys.argv[1]).write_text(str(p.pid));'
        'print(json.dumps({"progress":{"phase":"public","step":"name","nodes":68,"public_panels":2}}),file=sys.stderr,flush=True);'
        'print("PRIVATE_ROW_NOT_A_FRAME",flush=True);'+
        ('print('+repr(json.dumps({'summary':summary}))+',flush=True)' if helper_exits else 'time.sleep(2)'))
    reader=native.NativeReader('/unused');started=time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as failure:
            reader._run([sys.executable,'-c',script,str(pidfile),marker],{},timeout=.3)
        assert time.monotonic()-started<1.3
        assert failure.value.native_progress=={'phase':'public','step':'name','nodes':68,'public_panels':2}
        assert failure.value.native_transport=={'returncode':0 if helper_exits else None,
            'summary_frames':1 if helper_exits else 0}
        assert reader._child is None
    finally:
        reader.close()
        if pidfile.exists():
            pid=int(pidfile.read_text());cmdline=Path('/proc')/str(pid)/'cmdline'
            try:
                if marker.encode() in cmdline.read_bytes().split(b'\0'):os.kill(pid,signal.SIGKILL)
            except OSError:pass


def test_timeout_summary_count_rejects_rows_partial_and_unknown_fields():
    summary={'nodes':6,'start_button':True,'end_button':False,'control_verified':True,
        'verified':True,'live_state_source':'companion_main_live_control'}
    good=json.dumps({'summary':summary}).encode()+b'\n'
    assert native.timeout_summary_count(good)==1
    assert native.timeout_summary_count(good*3)==2
    assert native.timeout_summary_count(good.rstrip(b'\n'))==0
    assert native.timeout_summary_count(json.dumps({'summary':{**summary,'body':'PRIVATE'}}).encode()+b'\n')==0
    assert native.timeout_summary_count(b'{"row":{"text":"PRIVATE"}}\n')==0
    assert native.fixed_transport({'returncode':'PRIVATE','summary_frames':1}) is None


def test_actual_c_cached_path_requires_public_ancestors_and_exact_root(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    flags=source[source.index('enum { CHAT='):source.index('static const WCHAR *CLASS_NAMES')]
    start=source.index('static int cached_public_path(')
    logic=source[start:source.index('\nstatic ',start+1)]
    harness=r'''
#include <stdint.h>
#include <stddef.h>
typedef int HRESULT;typedef unsigned short WCHAR;typedef void *HWND;
#define FAILED(hr) ((hr)<0)
#define SUCCEEDED(hr) ((hr)>=0)
'''+flags+r'''
typedef struct Node {ClassBits bits;struct Node *parent;int host,valid,refs;} Node;
typedef Node IAccessible;typedef Node IUnknown;typedef Node IServiceProvider;
typedef Node IAccessible2;typedef Node IDispatch;typedef ClassBits *BSTR;
static const int IID_IUnknown=1,SERVICE=2,ACC=3,IA2=4;
static Node nodes[18];static unsigned parent_calls;
static void trace_step(const char *step){(void)step;}
static int target(HWND h){return h==(void*)1;}
static int query(Node *n,void **out){*out=NULL;if(!n||!n->valid)return -1;n->refs++;*out=n;return 0;}
static HRESULT IAccessible_QueryInterface(Node *n,const int *iid,void **out){(void)iid;return query(n,out);}
static HRESULT IDispatch_QueryInterface(Node *n,const int *iid,void **out){(void)iid;return query(n,out);}
static HRESULT IServiceProvider_QueryService(Node *n,const int *sid,const int *iid,void **out){(void)sid;(void)iid;return query(n,out);}
static HRESULT IAccessible2_get_windowHandle(Node *n,HWND *out){*out=(void*)(uintptr_t)n->host;return 0;}
static HRESULT IAccessible2_get_attributes(Node *n,BSTR *out){*out=&n->bits;return 0;}
static ClassBits class_bits(BSTR p){return *p;}
static unsigned SysStringLen(BSTR p){(void)p;return 0;}
static void SecureZeroMemory(void *p,unsigned n){(void)p;(void)n;}
static void SysFreeString(BSTR p){(void)p;}
static void IAccessible_AddRef(Node *n){n->refs++;}
static void release(Node *n){n->refs--;}
#define IUnknown_Release release
#define IAccessible_Release release
#define IAccessible2_Release release
#define IServiceProvider_Release release
#define IDispatch_Release release
static HRESULT IAccessible_get_accParent(Node *n,Node **out){parent_calls++;*out=n->parent;if(*out)(*out)->refs++;return 0;}
'''+logic+r'''
static void reset(void){
 parent_calls=0;
 for(int i=0;i<18;i++)nodes[i]=(Node){0,i?&nodes[i-1]:NULL,1,1,0};
 nodes[3].bits=CHAT;
}
static int balanced(void){for(int i=0;i<18;i++)if(nodes[i].refs)return 0;return 1;}
int main(void){
 reset();if(!cached_public_path(&nodes[3],&nodes[0])||!balanced())return 1;
 reset();nodes[2].bits=SECRET;if(cached_public_path(&nodes[3],&nodes[0])||!balanced())return 2;
 reset();nodes[2].bits=TEST;if(cached_public_path(&nodes[3],&nodes[0])||!balanced())return 3;
 reset();nodes[2].parent=&nodes[3];if(cached_public_path(&nodes[3],&nodes[0])||!balanced())return 4;
 reset();nodes[2].parent=&nodes[17];nodes[17].parent=NULL;
 if(cached_public_path(&nodes[3],&nodes[0])||!balanced())return 5;
 reset();nodes[2].host=2;if(cached_public_path(&nodes[3],&nodes[0])||!balanced())return 6;
 reset();nodes[2].valid=0;if(cached_public_path(&nodes[3],&nodes[0])||!balanced())return 7;
 reset();if(!cached_public_path(&nodes[15],&nodes[0])||parent_calls>15||!balanced())return 8;
 reset();return cached_public_path(&nodes[16],&nodes[0])||parent_calls>15||!balanced();
}
'''
    path=tmp_path/'public-path.c';path.write_text(harness);binary=tmp_path/'public-path'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(path),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_actual_c_trace_is_bounded_separate_from_rows_and_state_probe_is_silent(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    logic=source[source.index('static unsigned trace_steps;'):source.index('static void progress(')]
    harness=tmp_path/'trace.c'
    harness.write_text('#include <stdio.h>\n#include <string.h>\n'
        'static int state_only;static unsigned nodes=68,panels=2;'
        'static const char *read_phase="public",*read_step="initial";\n'+logic+
        '\nint main(int argc,char **argv){(void)argv;state_only=argc>1;'
        'for(int i=0;i<600;i++)trace_step("name");return strcmp(read_step,"name")!=0;}')
    binary=tmp_path/'trace'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)],check=True)
    result=subprocess.run([str(binary)],capture_output=True,check=True)
    assert result.stdout==b'' and len(result.stderr)<65536 and len(result.stderr.splitlines())==512
    assert native.timeout_progress(result.stderr,None)['step']=='trace_limit'
    silent=subprocess.run([str(binary),'state'],capture_output=True,check=True)
    assert silent.stdout==silent.stderr==b''


def test_optional_catalog_enriches_only_exact_complete_gift_names(monkeypatch):
    from tools.companion_events import gift_catalog
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _path:{'小心心':1})
    rows=[{'kind':'gift','text':'小心心','value_diamonds':None},
          {'kind':'gift','text':'送出 小心心','value_diamonds':None},
          {'kind':'comment','text':'小心心','value_diamonds':None}]
    view={'rows':rows,'diagnostic':{}}
    native.gift_values(view,{'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/viewer/AppData/Roaming/webcast_mate/WBStore/giftStore.json'})
    assert [row['value_diamonds'] for row in rows]==[1,None,None]


def test_catalog_failure_or_wrong_prefix_never_breaks_the_public_reader(monkeypatch):
    from tools.companion_events import gift_catalog
    def failed(_path):raise ValueError('unavailable')
    monkeypatch.setattr(gift_catalog,'load_prices',failed)
    row={'kind':'gift','text':'小心心','value_diamonds':None}
    view={'rows':[row],'diagnostic':{}}
    native.gift_values(view,{'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/viewer/AppData/Roaming/webcast_mate/WBStore/giftStore.json'})
    assert row['value_diamonds'] is None
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:pytest.fail('out-of-prefix catalogue must not be read'))
    native.gift_values(view,{'prefix':'/private/prefix','gift_catalog':'/other/giftStore.json'})


def test_official_rtf_gift_spans_resolve_facts_without_removing_any_visible_body(monkeypatch):
    from tools.companion_events import gift_catalog
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:{'小心心':1})
    row={'row_id':'ia2:-12','kind':'gift','text':'送出 小心心 x1 首次送礼 PRIVATE_CANARY',
         'nickname':'观众','quantity':None,'self':None,'value_diamonds':None}
    parts=[{'kind':'name','text':'小心心'},{'kind':'name','text':'x1'}]
    frames=[json.loads(line) for line in encoded({'panel':'gifts','bounds_valid':True,'bounds':[1,2,300,100]},
        {'row':row,'complete':True,'gift_spans':parts}).splitlines()]
    output={}
    view=native.parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),{10:'100'},'a'*64,gift_out=output)
    native.gift_values(view,{'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/viewer/AppData/Roaming/webcast_mate/WBStore/giftStore.json'},output)
    assert view['rows'][0]['quantity']==1 and view['rows'][0]['value_diamonds']==1
    assert view['rows'][0]['text']==row['text'] and 'gift_spans' not in view['rows'][0]


@pytest.mark.parametrize('parts,quantity,price',[
    ([('name','小心心'),('count','x 2')],2,1),
    ([('name','小心心'),('name','x1'),('count','x2')],None,1),
    ([('name','小心心'),('count','数量2')],None,1),
    ([('name','小心心'),('name','玫瑰'),('count','x1')],1,None),
    ([('name','送出 小心心'),('count','x1')],1,None),
    ([('name','小心心 x1')],None,None),
])
def test_gift_span_conflicts_and_non_whole_matches_remain_unknown(monkeypatch,parts,quantity,price):
    from tools.companion_events import gift_catalog
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:{'小心心':1,'玫瑰':1})
    row={'row_id':'ia2:-12','kind':'gift','text':'whole body','quantity':None,'value_diamonds':None}
    native.gift_values({'rows':[row]}, {'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/viewer/AppData/Roaming/webcast_mate/WBStore/giftStore.json'},
        {row['row_id']:[{'kind':kind,'text':text} for kind,text in parts]})
    assert (row['quantity'],row['value_diamonds'],row['text'])==(quantity,price,'whole body')


def test_more_than_sixteen_spans_rejects_the_whole_native_row():
    row={'row_id':'ia2:-12','kind':'gift','text':'完整正文','nickname':'观众','quantity':None,'self':None,'value_diamonds':None}
    with pytest.raises(ValueError):
        native.parse_frames(encoded({'row':row,'complete':True,'gift_spans':[{'kind':'name','text':'小心心'}]*17}),{10:'100'},'a'*64,gift_out={})


def test_actual_native_append_rejects_hidden_nul_without_truncating_the_guarded_body(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    append=source[source.index('static int append('):source.index('static void json_text(')]
    harness=tmp_path/'append.c'
    harness.write_text('typedef unsigned short WCHAR;typedef WCHAR *BSTR;\n'
        'static unsigned length;static unsigned SysStringLen(BSTR value){(void)value;return length;}\n'+append+
        'int main(void){WCHAR buffer[16]={0};unsigned used=0;WCHAR hidden[]={\'x\',0,\'y\'};length=3;\n'
        'if(append(buffer,&used,16,hidden)||used)return 1;\n'
        'WCHAR normal[]={\'x\',\'1\'};length=2;return !append(buffer,&used,16,normal)||used!=2;}\n')
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(tmp_path/'append')],check=True)
    subprocess.run([str(tmp_path/'append')],check=True)


@pytest.mark.parametrize('text,quantity',[
    ('x1',1),('x 23',23),('x1000000',1000000),(' x 5 \n',5),
    ('x0',None),('x01',None),('x1000001',None),('x99999999999999999',None),
    ('x1 x2',None),('小心心 x5',None),('x1.5',None),('5',None),('X5',None),('x-5',None),('x5尾巴',None),('x',None),
])
def test_whole_explicit_gift_span_count(text,quantity):
    row={'row_id':'ia2:-12','kind':'gift','text':'完整可见正文','quantity':None,'value_diamonds':None}
    native.gift_values({'rows':[row]},{'prefix':'/unused'}, {row['row_id']:[{'kind':'count','text':text}]})
    assert row['quantity']==quantity and row['text']=='完整可见正文'


@pytest.mark.parametrize('frame', [
    {'name': 'unscoped tree text'}, {'panel': 'secret-chat', 'bounds_valid': True, 'bounds': [1, 2, 3, 4]},
    {'panel': 'comments', 'bounds_valid': True, 'bounds': [1, 2, 3, 4]},
    {'row': {'row_id': 'platform:1'}},
])
def test_unscoped_unknown_or_duplicate_output_is_rejected(frame):
    with pytest.raises(ValueError):
        native.parse_frames(encoded(frame), {10: '100'}, 'a' * 64)


def test_private_configuration_rejects_readable_files_and_duplicate_keys(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path/'reader.json'
    path.write_text('{}')
    path.chmod(0o644)
    with pytest.raises(ValueError):
        native.private_json(path)
    path.chmod(0o600)
    path.write_text('{"schema":1,"schema":2}')
    with pytest.raises(ValueError):
        native.private_json(path)


def test_main_process_is_exact_prefix_and_service_not_a_renderer(tmp_path):
    process(tmp_path)
    process(tmp_path, 11, child=True)
    process(tmp_path, 12, prefix='/other')
    process(tmp_path, 13, service=False)
    result = native.process_identity('/private/prefix', Path('/private/webcast_mate/13.2.4/直播伴侣.exe'), proc_root=tmp_path)
    assert result == {10: '100'}


def test_ambiguous_main_and_generation_changes_fail_closed(tmp_path, monkeypatch):
    folder = process(tmp_path)
    second = process(tmp_path, 11)
    with pytest.raises(ValueError):
        native.process_identity('/private/prefix', Path('/private/webcast_mate/13.2.4/直播伴侣.exe'), proc_root=tmp_path)
    for path in second.iterdir():
        path.unlink()
    second.rmdir()
    original = Path.read_text
    def changed(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        if path == folder/'stat' and value.endswith('100'):
            path.write_text(value[:-3] + '101')
        return value
    monkeypatch.setattr(Path, 'read_text', changed)
    with pytest.raises(ValueError):
        native.process_identity('/private/prefix', Path('/private/webcast_mate/13.2.4/直播伴侣.exe'), proc_root=tmp_path)


def test_fixed_ui_controls_are_the_only_live_basis_and_old_sdk_evidence_is_never_live():
    frames = [json.loads(line) for line in encoded().splitlines()]
    summary = frames[-1]['summary']
    summary.update(start_button=False, end_button=True)
    assert native.parse_frames(b'\n'.join(json.dumps(f).encode() for f in frames), {10:'100'}, 'a'*64)['live_state']=='live'
    summary.update(start_button=False, end_button=False, control_verified=False, control_groups=0, control_buttons=0)
    frames = [f for f in frames if 'control_anchor' not in f]
    assert native.parse_frames(b'\n'.join(json.dumps(f).encode() for f in frames), {10:'100'}, 'a'*64)['live_state']=='unknown'
    # Older binaries reported a guessed label/SDK object: not an approved UI proof.
    frames[-1] = {'summary':{'start_button':False,'end_button':True}}
    assert native.parse_frames(b'\n'.join(json.dumps(f).encode() for f in frames), {10:'100'}, 'a'*64)['live_state']=='unknown'
    frames[-1]['summary']['live_state_source']='companion_canvas_DEFAULT'
    with pytest.raises(ValueError):
        native.parse_frames(b'\n'.join(json.dumps(f).encode() for f in frames), {10:'100'}, 'a'*64)


@pytest.mark.parametrize('patch', [
    {'start_button':True,'end_button':True}, {'start_button':False,'end_button':False},
    {'control_verified':False}, {'control_groups':0}, {'control_buttons':2},
    {'control_cache_hit':True}, {'control_verified':1},
])
def test_ui_control_proof_rejects_inconsistent_or_ambiguous_native_state(patch):
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames[-1]['summary'].update(patch)
    with pytest.raises(ValueError):
        native.parse_frames(b'\n'.join(json.dumps(f).encode() for f in frames), {10:'100'}, 'a'*64)


@pytest.mark.parametrize('state_only',[False,True])
def test_snapshot_never_queries_legacy_sdk_transport_even_when_configured(monkeypatch,state_only):
    config={'schema':1,'scope':'companion_visible_ui','image_path':'/owned/直播伴侣.exe',
            'image_sha256':'a'*64,'prefix':'/owned/prefix','runtime_env':'/owned/runtime.json',
            'helper_path':'/owned/visible_native.exe','helper_sha256':'a'*64,'helper_so_sha256':'a'*64,
            'media_transport':'/owned/legacy-sdk.exe'}
    monkeypatch.setattr(native,'private_json',lambda path: (config,'same') if str(path)=='/owned/manifest.json'
                        else ({'WINEPREFIX':'/owned/prefix'},'runtime'))
    monkeypatch.setattr(native,'file_hash',lambda *args,**kwargs:'a'*64)
    monkeypatch.setattr(native,'desktop_unlocked',lambda:None)
    monkeypatch.setattr(native,'process_identity',lambda *args,**kwargs:{10:'100'})
    monkeypatch.setattr(native,'display_environment',lambda *args:{})
    reader=native.NativeReader('/owned/manifest.json');calls=[]
    def run(command,env,**kwargs):
        calls.append(command)
        assert command[0]=='/owned/visible_native.exe' and 'data' not in kwargs
        assert command[1]==('state' if state_only else 'snapshot')
        return 0,control_encoded() if state_only else encoded()
    monkeypatch.setattr(reader,'_run',run)
    result=reader.control_state(enabled=True) if state_only else reader.snapshot(enabled=True)
    assert result['live_state']=='offline'
    assert len(calls)==1
    if state_only:assert reader._cache_hint({10:'100'},'a'*64,state_only=True)=='0x100ac,32,-339'
    assert reader._cache_hint({10:'100'},'a'*64) is None  # Fixture has no pane IA2 ID.


def owned_reader(monkeypatch):
    config={'schema':1,'scope':'companion_visible_ui','image_path':'/owned/直播伴侣.exe',
            'image_sha256':'a'*64,'prefix':'/owned/prefix','runtime_env':'/owned/runtime.json',
            'helper_path':'/owned/visible_native.exe','helper_sha256':'a'*64,'helper_so_sha256':'a'*64}
    monkeypatch.setattr(native,'private_json',lambda path:(config,'same') if str(path)=='/owned/manifest.json'
                        else ({'WINEPREFIX':'/owned/prefix'},'runtime'))
    monkeypatch.setattr(native,'file_hash',lambda *args,**kwargs:'a'*64)
    monkeypatch.setattr(native,'desktop_unlocked',lambda:None)
    monkeypatch.setattr(native,'process_identity',lambda *args,**kwargs:{10:'100'})
    monkeypatch.setattr(native,'display_environment',lambda *args:{})
    reader=native.NativeReader('/owned/manifest.json')
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(0,encoded()))
    return reader,config


@pytest.mark.parametrize('failure',['lock','config','runtime','hash','process','bad_frame','ordinary'])
def test_every_hard_failure_clears_all_hints_and_proof(monkeypatch,failure):
    reader,_=owned_reader(monkeypatch);reader.snapshot(enabled=True)
    reader._control_cache={'seed':True}
    def reject(*_args,**_kwargs):raise ValueError('PRIVATE_DETAIL')
    if failure=='lock':monkeypatch.setattr(native,'desktop_unlocked',reject)
    elif failure=='config':monkeypatch.setattr(native,'private_json',reject)
    elif failure=='runtime':
        original=native.private_json
        monkeypatch.setattr(native,'private_json',lambda p:reject() if str(p).endswith('runtime.json') else original(p))
    elif failure=='hash':monkeypatch.setattr(native,'file_hash',reject)
    elif failure=='process':monkeypatch.setattr(native,'process_identity',reject)
    elif failure=='bad_frame':monkeypatch.setattr(reader,'_run',lambda *a,**k:(0,b'PRIVATE_BAD_FRAME'))
    else:monkeypatch.setattr(reader,'_run',reject)
    with pytest.raises(Exception):reader.snapshot(enabled=True)
    assert reader._panel_cache is reader._control_cache is reader._public_proof is None


def test_gdbus_timeout_is_a_hard_authority_failure_not_a_native_timeout(monkeypatch):
    original_guard=native.desktop_unlocked
    reader,_=owned_reader(monkeypatch);reader.snapshot(enabled=True)
    monkeypatch.setattr(native,'desktop_unlocked',original_guard)
    def timeout(*a,**k):raise subprocess.TimeoutExpired('PRIVATE_DBUS_COMMAND',.7)
    monkeypatch.setattr(native.subprocess,'run',timeout)
    with pytest.raises(native.ReaderRejected,match='desktop_locked_or_unknown') as failure:
        reader.snapshot(enabled=True)
    assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)
    assert reader._panel_cache is reader._control_cache is reader._public_proof is None


def test_native_timeout_is_soft_only_after_prior_success_and_post_authentication(monkeypatch):
    reader,_=owned_reader(monkeypatch)
    first=reader.snapshot(enabled=True)
    def timeout(*_args,**_kwargs):
        raise subprocess.TimeoutExpired('fixed-helper',8)
    monkeypatch.setattr(reader,'_run',timeout)
    with pytest.raises(native.ReadTemporarilyUnavailable) as failure:
        reader.snapshot(enabled=True)
    assert failure.value.identity==first['identity']
    cold,_=owned_reader(monkeypatch)
    monkeypatch.setattr(cold,'_run',timeout)
    with pytest.raises(native.ReaderRejected) as failure:
        cold.snapshot(enabled=True)
    assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)
    reader._public_proof['verified_at']-=46
    with pytest.raises(native.ReaderRejected) as failure:
        reader.snapshot(enabled=True)
    assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)


def test_verified_native_timeout_restores_metadata_only_without_renewing_proof(monkeypatch):
    reader,_=owned_reader(monkeypatch)
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames[1]['unique_id']=-42
    frames[-1]['summary'].update(start_button=False,end_button=True)
    live=b'\n'.join(json.dumps(frame).encode() for frame in frames)
    monkeypatch.setattr(reader,'_run',lambda *a,**k:(0,live))
    assert reader.snapshot(enabled=True)['live_state']=='live'
    stamp=reader._public_proof['verified_at'];hint=reader._panel_cache
    assert set(hint)=={'generation','image','identity','panels','control_group'}
    def timeout(*a,**k):raise subprocess.TimeoutExpired('owned-helper',8)
    monkeypatch.setattr(reader,'_run',timeout)
    with pytest.raises(native.ReadTemporarilyUnavailable):reader.snapshot(enabled=True)
    assert reader._panel_cache==hint and reader._public_proof['verified_at']==stamp
    unknown=[f for f in frames if 'control_anchor' not in f]
    unknown[-1]['summary'].update(start_button=False,end_button=False,control_verified=False,
        control_groups=0,control_buttons=0,control_group_hint=-339)
    def followup(command,*a,**k):
        assert command[-1]=='0x100ac,32,-42,0,-339'
        return 0,b'\n'.join(json.dumps(frame).encode() for frame in unknown)
    monkeypatch.setattr(reader,'_run',followup)
    assert reader.snapshot(enabled=True)['live_state']=='unknown'


@pytest.mark.parametrize('boundary',['expired','lock','context','bad_frame','state_only'])
def test_restored_hint_never_survives_a_hard_boundary(monkeypatch,boundary):
    reader,_=owned_reader(monkeypatch);reader.snapshot(enabled=True)
    def timeout(*a,**k):raise subprocess.TimeoutExpired('owned-helper',8)
    monkeypatch.setattr(reader,'_run',timeout)
    if boundary=='expired':reader._public_proof['verified_at']-=46
    elif boundary=='lock':
        def locked():raise native.ReaderRejected('desktop_locked_or_unknown')
        monkeypatch.setattr(native,'desktop_unlocked',locked)
    elif boundary=='context':reader._public_proof['context']=('different',)
    elif boundary=='bad_frame':
        with pytest.raises(native.ReadTemporarilyUnavailable):reader.snapshot(enabled=True)
        monkeypatch.setattr(reader,'_run',lambda *a,**k:(0,b'invalid-frame'))
    with pytest.raises(ValueError):
        reader.control_state(enabled=True) if boundary=='state_only' else reader.snapshot(enabled=True)
    assert reader._panel_cache is reader._control_cache is reader._public_proof is None


def test_timeout_progress_never_reaches_snapshot_parser_or_live_proof(monkeypatch):
    reader,_=owned_reader(monkeypatch);before=reader.snapshot(enabled=True)
    progress={'phase':'public','step':'name','nodes':68,'public_panels':2}
    def timeout(*_args,**_kwargs):
        error=subprocess.TimeoutExpired('private command',8,output=b'PRIVATE_ROW')
        error.native_progress=progress
        error.native_transport={'returncode':0,'summary_frames':1}
        raise error
    monkeypatch.setattr(reader,'_run',timeout)
    monkeypatch.setattr(native,'parse_frames',lambda *_args,**_kwargs:pytest.fail('partial must not become events or Live'))
    with pytest.raises(native.ReadTemporarilyUnavailable) as failure:reader.snapshot(enabled=True)
    assert failure.value.identity==before['identity'] and failure.value.native_progress==progress
    assert failure.value.native_transport=={'returncode':0,'summary_frames':1}
    assert str(failure.value)=='native_timeout' and failure.value.__suppress_context__


@pytest.mark.parametrize('change',['lock','process','manifest','runtime','image'])
def test_timeout_with_changed_authority_is_a_hard_failure(monkeypatch,change):
    reader,config=owned_reader(monkeypatch)
    reader.snapshot(enabled=True)
    changed=[False]
    def timeout(*_args,**_kwargs):
        changed[0]=True
        raise subprocess.TimeoutExpired('fixed-helper',8)
    monkeypatch.setattr(reader,'_run',timeout)
    if change=='lock':
        def unlocked():
            if changed[0]:raise native.ReaderRejected('desktop_locked_or_unknown')
        monkeypatch.setattr(native,'desktop_unlocked',unlocked)
    elif change=='process':
        monkeypatch.setattr(native,'process_identity',lambda *args,**kwargs:{10:'101' if changed[0] else '100'})
    elif change=='image':
        monkeypatch.setattr(native,'file_hash',lambda *args,**kwargs:'b'*64 if changed[0] else 'a'*64)
    else:
        def private(path):
            manifest=str(path)=='/owned/manifest.json'
            digest='same' if manifest else 'runtime'
            if changed[0] and manifest==(change=='manifest'):digest='changed'
            return (config if manifest else {'WINEPREFIX':'/owned/prefix'}),digest
        monkeypatch.setattr(native,'private_json',private)
    with pytest.raises(native.ReaderRejected) as failure:
        reader.snapshot(enabled=True)
    assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)


def missing_panels_encoded(*,state='unknown',**patch):
    frames=[json.loads(line) for line in encoded().splitlines()]
    frames=[frame for frame in frames if 'panel' not in frame]
    if state=='unknown':
        frames=[frame for frame in frames if 'control_anchor' not in frame]
        frames[-1]['summary'].update(start_button=False,end_button=False,control_verified=False,
                                      control_groups=0,control_buttons=0)
    elif state=='live':
        frames[-1]['summary'].update(start_button=False,end_button=True)
    else:
        assert state=='offline'
    frames[-1]['summary'].update(target_verified=True,verified=False,public_panels=0,rows_emitted=0)
    frames[-1]['summary'].update(patch)
    return b'\n'.join(json.dumps(frame).encode() for frame in frames)


@pytest.mark.parametrize('state',['unknown','live'])
def test_explicit_same_window_missing_panels_is_soft_but_bad_protocol_is_hard(monkeypatch,state):
    reader,_=owned_reader(monkeypatch)
    first=reader.snapshot(enabled=True)
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(3,missing_panels_encoded(state=state)))
    with pytest.raises(native.ReadTemporarilyUnavailable) as failure:
        reader.snapshot(enabled=True)
    assert str(failure.value)=='public_panel_temporarily_missing' and failure.value.identity==first['identity']
    for raw in (missing_panels_encoded(target_verified=False),encoded(),b'not-json'):
        monkeypatch.setattr(reader,'_run',lambda *args,data=raw,**kwargs:(3,data))
        with pytest.raises((native.ReaderRejected,ValueError)) as failure:
            reader.snapshot(enabled=True)
        assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(2,missing_panels_encoded()))
    with pytest.raises(native.ReaderRejected) as failure:
        reader.snapshot(enabled=True)
    assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)


def test_missing_panels_with_proven_offline_clears_old_feed_before_same_identity_live(monkeypatch):
    from tools.companion_events.visible_feed import VisibleFeed
    reader,_=owned_reader(monkeypatch)
    item={'row_id':'ia2:-1','kind':'comment','nickname':'合成观众','text':'点歌 let me go',
          'quantity':None,'self':False,'value_diamonds':None}
    def live(*rows):
        frames=[json.loads(line) for line in encoded(*({'row':row,'complete':True} for row in rows)).splitlines()]
        frames[-1]['summary'].update(start_button=False,end_button=True)
        return b'\n'.join(json.dumps(frame).encode() for frame in frames)
    f=VisibleFeed(reader.snapshot,clock=lambda:1000,background=False)
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(0,live()))
    f.accept(reader.snapshot(enabled=True))
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(0,live(item)))
    before=reader.snapshot(enabled=True);f.accept(before)
    pending=f.poll();assert len(pending['events'])==1
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(3,missing_panels_encoded(state='offline')))
    with pytest.raises(native.ReaderRejected) as failure:
        reader.snapshot(enabled=True)
    assert not isinstance(failure.value,native.ReadTemporarilyUnavailable)
    assert str(failure.value)=='public_room_offline'
    f._failed_read(failure.value)
    monkeypatch.setattr(reader,'_run',lambda *args,**kwargs:(0,live(item)))
    after=reader.snapshot(enabled=True);assert after['identity']==before['identity']
    f.accept(after)
    assert not f.poll()['events']
    assert f.ack(pending['batch_id'])=={'acknowledged':False}
    f.close()


def test_actual_c_control_probe_is_bounded_scoped_and_transition_safe_without_text_reads(tmp_path):
    source=Path(native.__file__).with_suffix('.c').read_text()
    flags=source[source.index('enum { CHAT='):source.index('static const WCHAR *CLASS_NAMES')]
    logic=source[source.index('static int control_kind('):source.index('static void scan(')]
    harness=r'''
#include <stddef.h>
#include <stdint.h>
typedef int LONG;typedef int HRESULT;typedef struct {int tag;} IAccessible;
typedef unsigned long long ULONGLONG;
static unsigned control_checks;static ULONGLONG control_ms;
static ULONGLONG GetTickCount64(void){static ULONGLONG ticks;return ticks++;}
typedef struct {int vt;IAccessible *dispatch;} VARIANT;
#define VT_DISPATCH 9
#define V_VT(v) ((v)->vt)
#define V_DISPATCH(v) ((v)->dispatch)
#define SUCCEEDED(hr) ((hr)>=0)
#define FAILED(hr) ((hr)<0)
#define STATE_SYSTEM_UNAVAILABLE 1
#define STATE_SYSTEM_INVISIBLE 32768
#define STATE_SYSTEM_OFFSCREEN 65536
'''+flags+r'''
static IAccessible group={1},button={2};static IAccessible *control_ref=&group;
static LONG control_group_id=-339;static const int ACC=0;
static unsigned group_bits=BUTTON_GROUP,button_bits=LIVE_BTN|START_BTN;
static LONG group_state=0,button_state=0,group_id=-339;
static LONG child_count=1;static int metadata_valid=1,child_valid=1,release_count=0;
static int control_metadata(IAccessible *acc,ClassBits *bits,LONG *id,LONG *state){
 if(!metadata_valid)return 0;
 if(acc==&group){*bits=group_bits;*id=group_id;*state=group_state;return 1;}
 if(acc==&button){*bits=button_bits;*id=-337;*state=button_state;return 1;}return 0;
}
static void VariantInit(VARIANT *v){v->vt=0;v->dispatch=NULL;}
static void VariantClear(VARIANT *v){(void)v;}
static HRESULT IAccessible_get_accChildCount(IAccessible *acc,LONG *total){(void)acc;*total=child_count;return 0;}
static HRESULT AccessibleChildren(IAccessible *acc,LONG start,LONG count,VARIANT *v,LONG *obtained){
 (void)acc;if(start||count!=1)return -1;*obtained=1;v->vt=VT_DISPATCH;v->dispatch=child_valid?&button:NULL;return 0;
}
static HRESULT IDispatch_QueryInterface(IAccessible *a,const int *iid,void **out){(void)iid;*out=a;return 0;}
static void IAccessible_Release(IAccessible *a){(void)a;release_count++;}
static int retained=0;
static void IAccessible_AddRef(IAccessible *a){(void)a;retained++;}
'''+logic+r'''
int main(void){
 struct ControlState first=observe_control();if(first.kind!=1||first.group_id!=-339||first.button_id!=-337)return 1;
 if(!same_control(first,observe_control()))return 2;
 button_bits=LIVE_BTN|OVER_BTN;struct ControlState live=observe_control();if(live.kind!=2||same_control(first,live))return 3;
 unsigned bad[]={LIVE_BTN,LIVE_BTN|START_BTN|OVER_BTN,LIVE_BTN|OVER_BTN|DISABLED_BTN,LIVE_BTN|OVER_BTN|WAITING_BTN,OVER_BTN};
 for(unsigned i=0;i<sizeof bad/sizeof *bad;i++){button_bits=bad[i];if(observe_control().kind)return 4;}
 button_bits=LIVE_BTN|OVER_BTN;
 LONG hidden[]={STATE_SYSTEM_UNAVAILABLE,STATE_SYSTEM_INVISIBLE,STATE_SYSTEM_OFFSCREEN};
 for(unsigned i=0;i<sizeof hidden/sizeof *hidden;i++){button_state=hidden[i];if(observe_control().kind)return 5;}
 button_state=0;child_count=2;if(observe_control().kind)return 6;
 child_count=1;group_state=STATE_SYSTEM_INVISIBLE;if(observe_control().kind)return 7;
 group_state=0;group_bits=BUTTON_GROUP|LIVE_BTN;if(observe_control().kind)return 8;
 group_bits=BUTTON_GROUP;group_id=-400;if(observe_control().kind)return 9;
 group_id=-339;metadata_valid=0;if(observe_control().kind)return 10;
 metadata_valid=1;child_valid=0;if(observe_control().kind)return 11;
 child_valid=1;control_ref=NULL;if(observe_control().kind)return 12;
 if(!release_count)return 13;
 /* Invalid first groups must not shadow a later usable main Live control. */
 group_state=STATE_SYSTEM_INVISIBLE;
 if(select_control(&group,-339)||control_ref||retained)return 14;
 group_state=0;button_bits=LIVE_BTN|OVER_BTN|WAITING_BTN;
 if(select_control(&group,-339)||control_ref||retained)return 15;
 button_bits=LIVE_BTN|OVER_BTN;
 if(!select_control(&group,-339)||control_ref!=&group||retained!=1)return 16;
 if(select_control(&group,-339)||retained!=1)return 17;
 return 0;
}
'''
    path=tmp_path/'control.c';path.write_text(harness)
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(path),'-o',str(tmp_path/'control')],check=True)
    subprocess.run([str(tmp_path/'control')],check=True)


def control_encoded(*extra, live='offline'):
    frames=[{'identity':{'hwnd':'0x100ac','windows_pid':32}},*extra]
    if live!='unknown':frames.append({'control_anchor':{'group_id':-339,'button_id':-337}})
    frames.append({'summary':{'state_only':True,'scoped_name_reads':0,'start_button':live=='offline',
        'end_button':live=='live','control_verified':live!='unknown','control_groups':int(live!='unknown'),
        'control_buttons':int(live!='unknown'),'control_cache_hit':0,
        'live_state_source':'companion_main_live_control'}})
    return b'\n'.join(json.dumps(f).encode() for f in frames)


def test_metadata_state_probe_reuses_proof_but_never_accepts_public_text_or_unscoped_frames():
    cache={}
    for live in ['live','offline','unknown']:
        result=native.parse_control_frames(control_encoded(live=live),{10:'100'},'a'*64,cache_out=cache)
        assert result['live_state']==live and 'rows' not in result and 'panels' not in result
        assert cache['control_group']==(-339 if live!='unknown' else 0)
    for frame in [{'panel':'comments','bounds_valid':True,'bounds':[1,2,3,4]},
                  {'row':{'text':'private canary'},'complete':True}, {'name':'unscoped'}]:
        with pytest.raises(ValueError):
            native.parse_control_frames(control_encoded(frame),{10:'100'},'a'*64)
    frames=[json.loads(line) for line in control_encoded().splitlines()]
    frames[-1]['summary']['scoped_name_reads']=1
    with pytest.raises(ValueError):
        native.parse_control_frames(b'\n'.join(json.dumps(f).encode() for f in frames),{10:'100'},'a'*64)


def test_disabled_state_probe_and_generation_bound_cache_are_inert(monkeypatch):
    reader=native.NativeReader('/missing')
    monkeypatch.setattr(native,'private_json',lambda _:pytest.fail('disabled state must do no I/O'))
    assert reader.control_state()['live_state']=='unknown'
    reader._control_cache={'generation':{10:'100'},'image':'a'*64,
        'identity':{'hwnd':'0x100ac','windows_pid':32},'control_group':-339}
    assert reader._cache_hint({10:'100'},'a'*64,state_only=True)=='0x100ac,32,-339'
    assert reader._cache_hint({10:'101'},'a'*64,state_only=True) is None
    assert reader._cache_hint({10:'100'},'b'*64,state_only=True) is None


def test_main_window_fallback_shares_limits_and_only_runs_for_missing_anchors(tmp_path):
    source = Path(native.__file__).with_suffix('.c').read_text()
    functions = source[source.index('static int discovery_complete(void)'):source.index('int main(int argc, char **argv)')]
    cached_entry = next(line.strip() for line in source.splitlines()
        if 'discover_roots(acc);' in line and ('cache_hits' in line or 'discovery_complete' in line))
    harness = tmp_path/'main-fallback.c'
    harness.write_text('''#include <stddef.h>
#define OBJID_CLIENT -4
#define SUCCEEDED(result) ((result)>=0)
typedef int IAccessible;
static IAccessible primary=1, alternate=2;
static void *root=(void*)123;
static int ACC, state_only, alive=1, fallback_available=1;
static unsigned phase_nodes, main_fallback_attempted, main_fallback_nodes;
typedef unsigned long long ULONGLONG;static ULONGLONG discovery_ms;
static ULONGLONG GetTickCount64(void){static ULONGLONG ticks;return ticks++;}
static IAccessible *control_ref, *panel_refs[2];
static unsigned primary_nodes=19, alternate_nodes=55, roots_requested, releases;
static int fill_primary, wrong_request;
static void progress(const char *phase) {(void)phase;}
static int target(void *window) {return window==root && alive;}
static int AccessibleObjectFromWindow(void *window,int object,void *iid,void **result) {
    roots_requested++;
    if(window!=root || object!=OBJID_CLIENT || iid!=&ACC) wrong_request=1;
    *result=fallback_available ? &alternate : NULL;
    return fallback_available ? 0 : -1;
}
static void IAccessible_Release(IAccessible *value) {if(value==&alternate)releases++;}
static void scan(IAccessible *value,unsigned depth,int inherited,void *row,void *span,IAccessible *parent) {
    (void)depth;(void)inherited;(void)row;(void)span;(void)parent;
    phase_nodes+=value==&primary ? primary_nodes : alternate_nodes;
    if(value==&alternate || fill_primary) {
        control_ref=&alternate;panel_refs[0]=panel_refs[1]=&alternate;
    }
}
'''+functions+'''
static void reuse_cache(void) {
    IAccessible *acc=&primary;unsigned cache_hits=1;(void)cache_hits;
'''+cached_entry+'''
}
static void reset(void) {
    phase_nodes=main_fallback_attempted=main_fallback_nodes=roots_requested=releases=0;
    control_ref=panel_refs[0]=panel_refs[1]=NULL;
    alive=fallback_available=1;fill_primary=state_only=0;primary_nodes=19;
}
int main(void) {
    reset();discover_roots(&primary);
    if(roots_requested!=1 || wrong_request || releases!=1 || !discovery_complete()
        || phase_nodes!=74 || main_fallback_nodes!=55 || main_fallback_attempted!=1)return 1;
    reset();fill_primary=1;discover_roots(&primary);
    if(roots_requested || main_fallback_attempted || phase_nodes!=19)return 2;
    reset();primary_nodes=512;discover_roots(&primary);
    if(roots_requested || main_fallback_attempted || phase_nodes!=512)return 3;
    reset();alive=0;discover_roots(&primary);
    if(roots_requested || main_fallback_attempted)return 4;
    reset();fallback_available=0;discover_roots(&primary);
    if(roots_requested!=1 || releases || main_fallback_nodes || discovery_complete())return 5;
    reset();state_only=1;control_ref=&primary;discover_roots(&primary);
    if(roots_requested || main_fallback_attempted)return 6;
    reset();control_ref=&primary;discover_roots(&primary);
    if(roots_requested!=1 || !discovery_complete())return 7;
    reset();discover_roots(NULL);
    if(roots_requested!=1 || phase_nodes!=55 || !discovery_complete())return 8;
    reset();control_ref=panel_refs[0]=&primary;reuse_cache();
    if(roots_requested!=1 || !discovery_complete())return 9;
    reset();control_ref=panel_refs[0]=panel_refs[1]=&primary;reuse_cache();
    return roots_requested || phase_nodes || !discovery_complete();
}
''')
    binary = tmp_path/'main-fallback'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
