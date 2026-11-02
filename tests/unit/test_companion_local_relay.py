"""Local relay ownership tests; never execute FFmpeg or contact OBS/SRT."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

import pytest


@pytest.fixture(autouse=True)
def no_real_ffmpeg(monkeypatch):
    real = subprocess.Popen
    def guarded(argv, *args, **kwargs):
        assert Path(argv[0]).name != 'ffmpeg', 'real FFmpeg is forbidden in relay tests'
        return real(argv, *args, **kwargs)
    monkeypatch.setattr(subprocess, 'Popen', guarded)


def test_fixed_stream_copy_argv_exposes_no_arbitrary_target():
    from tools.companion_local import relay
    assert relay.CALLER_URL == 'srt://127.0.0.1:17533?mode=caller&transtype=live&latency=120000&pkt_size=1316&connect_timeout=3000'
    assert relay.LISTENER_URL == 'srt://127.0.0.1:17533?mode=listener&transtype=live&latency=120000&pkt_size=1316&listen_timeout=15000000'
    assert relay.COMMAND == (
        '/usr/bin/ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'warning',
        '-fflags', 'nobuffer', '-analyzeduration', '200000', '-probesize', '131072',
        '-i', relay.LISTENER_URL, '-map', '0:v:0', '-map', '0:a:0',
        '-c', 'copy', '-f', 'mpegts', '-mpegts_flags', '+resend_headers',
        '-flush_packets', '1', '-muxpreload', '0', '-muxdelay', '0', relay.OUTPUT_URL,
    )
    assert relay.OUTPUT_URL == 'udp://127.0.0.1:17532?pkt_size=1316&bitrate=12000000&burst_bits=673792'


def test_only_three_finite_actions_are_accepted():
    from tools.companion_local import relay
    for action in ('restart', 'startStream', '', None, {}):
        with pytest.raises(relay.RelayError, match='^relay_action_invalid$'):
            relay.run(action)


@pytest.fixture
def private_home(tmp_path, monkeypatch):
    from tools.companion_local import relay
    monkeypatch.setattr(relay.Path, 'home', lambda: tmp_path)
    return tmp_path / '.local/state/deepseek-ai-tuber/companion-relay'


def test_inactive_status_creates_only_private_state_not_a_child(private_home, monkeypatch):
    from tools.companion_local import relay
    monkeypatch.setattr(relay.subprocess, 'Popen', lambda *a, **kw: pytest.fail('must not spawn'))
    assert relay.run('status') == {'running': False, 'ready': False, 'pid': None,
                                   'local_only': True, 'transport': 'srt_to_udp'}
    assert private_home.stat().st_mode & 0o777 == 0o700
    assert (private_home/'lock').stat().st_mode & 0o777 == 0o600
    assert not (private_home/'process.json').exists()


@pytest.mark.parametrize('name', ['lock', 'process.json'])
def test_state_file_symlinks_are_refused_without_touching_target(private_home, name):
    from tools.companion_local import relay
    private_home.mkdir(parents=True, mode=0o700)
    target=private_home.parent/'private-target';target.write_text('preserve')
    (private_home/name).symlink_to(target)
    with pytest.raises(relay.RelayError, match='^relay_state_unsafe$'):
        relay.run('status')
    assert target.read_text() == 'preserve'


def test_symlinked_state_directory_is_refused(private_home):
    from tools.companion_local import relay
    private_home.parent.mkdir(parents=True)
    target=private_home.parent/'other';target.mkdir(mode=0o700)
    private_home.symlink_to(target, target_is_directory=True)
    with pytest.raises(relay.RelayError, match='^relay_state_unsafe$'):
        relay.run('status')
    assert list(target.iterdir()) == []


@pytest.mark.parametrize('mode', [0o644, 0o666])
def test_broad_metadata_permissions_are_not_silently_repaired(private_home, mode):
    from tools.companion_local import relay
    private_home.mkdir(parents=True, mode=0o700)
    metadata=private_home/'process.json';metadata.write_text('{}');metadata.chmod(mode)
    with pytest.raises(relay.RelayError, match='^relay_state_unsafe$'):
        relay.run('status')
    assert metadata.stat().st_mode & 0o777 == mode


def metadata(relay, pid=12345):
    return {'pid': pid, 'uid': os.getuid(), 'start_ticks': 123,
            'exe': str(Path(relay.COMMAND[0]).resolve()), 'argv': list(relay.COMMAND)}


def write_metadata(home, value):
    current=home.parents[3]
    for part in home.relative_to(current).parts:
        current=current/part;current.mkdir(mode=0o700, exist_ok=True)
    file=home/'process.json';file.write_text(json.dumps(value));file.chmod(0o600)


def test_stale_metadata_is_retired_without_signaling(private_home, monkeypatch):
    from tools.companion_local import relay
    write_metadata(private_home, metadata(relay))
    monkeypatch.setattr(relay, '_process', lambda pid: None)
    monkeypatch.setattr(relay.os, 'pidfd_open', lambda *a: pytest.fail('must not signal stale PID'))
    assert relay.run('stop')['running'] is False
    assert not (private_home/'process.json').exists()


@pytest.mark.parametrize('field', ['uid', 'start_ticks', 'exe', 'argv'])
def test_foreign_or_reused_pid_is_never_signaled(private_home, monkeypatch, field):
    from tools.companion_local import relay
    old=metadata(relay);current=dict(old)
    current[field] = {'uid': os.getuid()+1, 'start_ticks':124,
                      'exe':'/usr/bin/other', 'argv':['other']}[field]
    write_metadata(private_home, old)
    monkeypatch.setattr(relay, '_process', lambda pid: current)
    monkeypatch.setattr(relay.os, 'pidfd_open', lambda *a: pytest.fail('must not signal foreign PID'))
    with pytest.raises(relay.RelayError, match='^relay_identity_mismatch$'):
        relay.run('stop')
    assert (private_home/'process.json').exists()


def test_real_stdlib_udp_ownership_probe_never_connects_to_listener(monkeypatch):
    from tools.companion_local import relay
    script='import socket,time; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.bind(("127.0.0.1",0)); print(s.getsockname()[1],flush=True); time.sleep(10)'
    child=subprocess.Popen([sys.executable, '-u', '-c', script], stdout=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, text=True)
    try:
        port=int(child.stdout.readline())
        own=relay._process(child.pid)
        monkeypatch.setattr(socket, 'socket', lambda *a, **kw: pytest.fail('readiness must not open a peer socket'))
        assert relay._socket_bound(own, port)
        assert not relay._socket_bound(relay._process(os.getpid()), port)
    finally:
        child.terminate();child.wait(timeout=3);child.stdout.close()


@pytest.fixture
def fake_child(private_home, monkeypatch):
    from tools.companion_local import relay
    state={'identity':metadata(relay), 'alive':True, 'ready':True,
           'spawn':[], 'signals':[], 'ignore_term':False, 'waited':False}
    class Child:
        pid=12345
        def poll(self):
            return None if state['alive'] else -signal.SIGTERM
        def wait(self, timeout=0):
            assert not state['alive'];state['waited']=True
            return -signal.SIGTERM
    def spawn(argv, **kwargs):
        state['spawn'].append((argv, kwargs));return Child()
    def send(fd, sig):
        os.fstat(fd);state['signals'].append(sig)
        if sig != signal.SIGTERM or not state['ignore_term']:
            state['alive']=False
    monkeypatch.setattr(relay.subprocess,'Popen',spawn)
    monkeypatch.setattr(relay.os,'pidfd_open',lambda pid: os.open('/dev/null',os.O_RDONLY))
    monkeypatch.setattr(relay.signal,'pidfd_send_signal',send)
    monkeypatch.setattr(relay,'_wait_exit',lambda fd, timeout:not state['alive'])
    monkeypatch.setattr(relay,'_process',lambda pid:state['identity'] if state['alive'] else None)
    monkeypatch.setattr(relay,'_socket_bound',lambda identity:state['ready'])
    yield state
    relay._CHILDREN.clear()


def test_start_ready_persist_idempotent_stop_reaps_only_owned_child(private_home, fake_child):
    from tools.companion_local import relay
    first=relay.run('start');assert first['running'] and first['ready'] and first['pid']==12345
    reused=relay.run('start')
    assert first['created_here'] is True and first['start_ticks']==123
    assert reused=={**first,'created_here':False}
    assert relay.run('status')=={k:v for k,v in first.items() if k not in ('created_here','start_ticks')}
    assert len(fake_child['spawn'])==1
    argv,options=fake_child['spawn'][0]
    assert argv==relay.COMMAND and options['start_new_session'] and options['close_fds']
    assert options['stdin']==subprocess.DEVNULL
    assert options['env']=={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','LC_ALL':'C.UTF-8'}
    assert (private_home/'process.json').stat().st_mode&0o777==0o600
    assert (private_home/'relay.log').stat().st_mode&0o777==0o600
    assert json.loads((private_home/'process.json').read_text())==fake_child['identity']
    assert relay.run('stop')['running'] is False
    assert fake_child['signals']==[signal.SIGTERM] and fake_child['waited']
    assert not (private_home/'process.json').exists()


def test_failed_readiness_cleans_owned_child_and_metadata(private_home, fake_child, monkeypatch):
    from tools.companion_local import relay
    fake_child['ready']=False;monkeypatch.setattr(relay,'_START_TIMEOUT',0)
    with pytest.raises(relay.RelayError, match='^relay_listener_not_ready$'):
        relay.run('start')
    assert fake_child['signals']==[signal.SIGTERM] and fake_child['waited']
    assert not (private_home/'process.json').exists()


def test_metadata_write_failure_cannot_leave_untracked_child(private_home, fake_child, monkeypatch):
    from tools.companion_local import relay
    def fail(*args):raise OSError('do not expose sensitive input')
    monkeypatch.setattr(relay,'_write',fail)
    with pytest.raises(relay.RelayError):relay.run('start')
    assert fake_child['signals']==[signal.SIGTERM] and fake_child['waited']
    assert not (private_home/'process.json').exists()


def test_only_owned_pidfd_is_escalated_after_term_timeout(private_home, fake_child):
    from tools.companion_local import relay
    relay.run('start');fake_child['ignore_term']=True
    assert relay.run('stop')['running'] is False
    assert fake_child['signals']==[signal.SIGTERM,signal.SIGKILL]


def test_identity_read_failure_closes_new_pidfd(private_home, monkeypatch):
    from tools.companion_local import relay
    fd=os.open('/dev/null',os.O_RDONLY)
    monkeypatch.setattr(relay.os,'pidfd_open',lambda pid:fd)
    def fail(pid):raise relay.RelayError('relay_identity_unavailable')
    monkeypatch.setattr(relay,'_process',fail)
    try:
        with pytest.raises(relay.RelayError):relay._pin(metadata(relay))
        with pytest.raises(OSError):os.fstat(fd)
    finally:
        try:os.close(fd)
        except OSError:pass


def test_bridge_lock_is_nonblocking_separate_from_relay_lock(private_home):
    from tools.companion_local import relay
    with relay.bridge_lock():
        with pytest.raises(relay.RelayError,match='^relay_busy$'):
            with relay.bridge_lock():pytest.fail('nested bridge lock must reject')
        assert relay.run('status')['running'] is False
    assert (private_home/'bridge.lock').stat().st_mode&0o777==0o600


def test_bridge_lock_blocks_a_second_process_without_waiting(private_home):
    from tools.companion_local import relay
    script='import fcntl,os,sys; f=os.open(sys.argv[1],os.O_RDWR);\ntry: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError: sys.exit(7)'
    with relay.bridge_lock():
        result=subprocess.run([sys.executable,'-c',script,str(private_home/'bridge.lock')],timeout=2)
        assert result.returncode==7
    result=subprocess.run([sys.executable,'-c',script,str(private_home/'bridge.lock')],timeout=2)
    assert result.returncode==0


def test_pid_change_between_status_and_pidfd_pin_never_signals(private_home, monkeypatch):
    from tools.companion_local import relay
    old=metadata(relay);write_metadata(private_home,old)
    reads=iter([old,{**old,'start_ticks':124}]);opened=[]
    monkeypatch.setattr(relay,'_process',lambda pid:next(reads))
    def pin(pid):
        fd=os.open('/dev/null',os.O_RDONLY);opened.append(fd);return fd
    monkeypatch.setattr(relay.os,'pidfd_open',pin)
    monkeypatch.setattr(relay.signal,'pidfd_send_signal',lambda *args:pytest.fail('foreign process must not receive signal'))
    with pytest.raises(relay.RelayError,match='^relay_identity_mismatch$'):
        relay.run('stop')
    with pytest.raises(OSError):os.fstat(opened[0])
    assert (private_home/'process.json').exists()


def test_real_stdlib_owned_child_lifecycle_and_reaping(private_home, monkeypatch):
    from tools.companion_local import relay
    script='import socket,time; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.bind(("127.0.0.1",0)); print(s.getsockname()[1],flush=True); time.sleep(10)'
    monkeypatch.setattr(relay,'COMMAND',(sys.executable,'-u','-c',script))
    real_spawn=subprocess.Popen
    def spawn_ready(argv, **options):
        child=real_spawn(argv,**options)
        try:
            deadline=time.monotonic()+0.5
            while time.monotonic()<deadline:
                assert child.poll() is None
                if (private_home/'relay.log').read_text().splitlines():
                    return child
                time.sleep(0.005)
            pytest.fail('stdlib helper did not report its bound socket')
        except BaseException:
            child.terminate();child.wait(timeout=3)
            raise
    monkeypatch.setattr(relay.subprocess,'Popen',spawn_ready)
    real_probe=relay._socket_bound
    def probe(identity):
        lines=(private_home/'relay.log').read_text().splitlines()
        return bool(lines) and real_probe(identity,int(lines[0]))
    monkeypatch.setattr(relay,'_socket_bound',probe)
    child=None
    try:
        report=relay.run('start');child=relay._CHILDREN[report['pid']]
        assert report['ready'] and report['created_here']
        assert relay.run('status')=={k:v for k,v in report.items() if k not in ('created_here','start_ticks')}
        assert relay.run('start')=={**report,'created_here':False}
        assert relay.run('stop')['running'] is False
        assert child.returncode== -signal.SIGTERM
        assert report['pid'] not in relay._CHILDREN
        assert not (private_home/'process.json').exists()
    finally:
        if child is not None and child.poll() is None:
            child.terminate();child.wait(timeout=3)
        if child is not None:
            relay._CHILDREN.pop(child.pid,None)


@pytest.mark.parametrize('name',['lock','bridge.lock','process.json','relay.log'])
def test_hardlinked_private_state_is_refused(private_home, name):
    from tools.companion_local import relay
    with relay.bridge_lock():pass
    target=private_home/'preserved';target.write_text('preserve');target.chmod(0o600)
    destination=private_home/name
    if destination.exists():destination.unlink()
    os.link(target,destination)
    action=relay.bridge_lock if name=='bridge.lock' else lambda: relay.run('start' if name=='relay.log' else 'status')
    with pytest.raises(relay.RelayError,match='^relay_state_unsafe$'):
        if name=='bridge.lock':
            with action():pytest.fail('hardlink must reject')
        else:action()
    assert target.read_text()=='preserve'


def test_reused_existing_process_receipt_cannot_claim_cleanup_ownership(private_home, fake_child):
    from tools.companion_local import relay
    created=relay.run('start');reused=relay.run('start')
    assert created['created_here'] is True and reused['created_here'] is False
    assert relay.stop_created(reused)=={'stopped':False}
    assert fake_child['alive'] and fake_child['signals']==[]
    assert relay.stop_created(created)=={'stopped':True}
    assert not fake_child['alive']


def test_old_receipt_cannot_stop_a_later_generation_even_if_pid_reused(private_home, fake_child):
    from tools.companion_local import relay
    old=relay.run('start');assert relay.stop_created(old)=={'stopped':True}
    fake_child['alive']=True
    fake_child['identity']={**fake_child['identity'],'start_ticks':124}
    new=relay.run('start');before=list(fake_child['signals'])
    assert new['pid']==old['pid'] and new['start_ticks']!=old['start_ticks']
    assert relay.stop_created(old)=={'stopped':False}
    assert fake_child['alive'] and fake_child['signals']==before
    assert relay.stop_created(new)=={'stopped':True}


@pytest.mark.parametrize('change',[
    'extra','missing','pid_bool','ticks_bool','created_string','running_false',
    'ready_false','local_false','transport_other',
])
def test_cleanup_rejects_invalid_receipt_without_signaling(private_home, fake_child, change):
    from tools.companion_local import relay
    receipt=relay.run('start')
    if change=='extra':receipt['argv']=['other']
    elif change=='missing':del receipt['start_ticks']
    else:
        key,value={'pid_bool':('pid',True),'ticks_bool':('start_ticks',True),
                   'created_string':('created_here','true'),'running_false':('running',False),
                   'ready_false':('ready',False),'local_false':('local_only',False),
                   'transport_other':('transport','remote')}[change]
        receipt[key]=value
    with pytest.raises(relay.RelayError,match='^relay_receipt_invalid$'):
        relay.stop_created(receipt)
    assert fake_child['alive'] and fake_child['signals']==[]


def test_initial_owned_child_transient_identity_unavailable_then_exact_match(private_home, fake_child, monkeypatch):
    from tools.companion_local import relay
    calls=[]
    def process(pid):
        calls.append(pid)
        if len(calls)==1:
            raise relay.RelayError('relay_identity_unavailable')
        return fake_child['identity']
    monkeypatch.setattr(relay,'_process',process)
    report=relay.run('start')
    assert report['ready'] and report['created_here']
    assert len(calls)>=2 and fake_child['signals']==[]


def test_initial_child_mismatching_argv_is_never_waited_into_acceptance(private_home, fake_child, monkeypatch):
    from tools.companion_local import relay
    calls=[]
    def process(pid):
        calls.append(pid)
        return {**fake_child['identity'],'argv':['other']} if len(calls)==1 else fake_child['identity']
    monkeypatch.setattr(relay,'_process',process)
    with pytest.raises(relay.RelayError,match='^relay_start_failed$'):
        relay.run('start')
    assert len(calls)==1 and fake_child['signals']==[signal.SIGTERM]
    assert not (private_home/'process.json').exists()


@pytest.mark.parametrize('action',['start','status','stop'])
def test_existing_metadata_identity_failure_is_never_retried(private_home, monkeypatch, action):
    from tools.companion_local import relay
    write_metadata(private_home,metadata(relay))
    def unavailable(pid):raise relay.RelayError('relay_identity_unavailable')
    monkeypatch.setattr(relay,'_process',unavailable)
    monkeypatch.setattr(relay.time,'sleep',lambda delay:pytest.fail('existing PID must not be waited into acceptance'))
    monkeypatch.setattr(relay.os,'pidfd_open',lambda pid:pytest.fail('must not signal unverified PID'))
    with pytest.raises(relay.RelayError,match='^relay_identity_unavailable$'):
        relay.run(action)
    assert (private_home/'process.json').exists()


@pytest.mark.parametrize('total_deadline',[3.0,0.02])
def test_initial_identity_wait_is_bounded_by_half_second_and_start_deadline(monkeypatch,total_deadline):
    from tools.companion_local import relay
    now=[0.0];waits=[]
    class Child:
        pid=12345
        def poll(self):return None
    def unavailable(pid):raise relay.RelayError('relay_identity_unavailable')
    def advance(delay):waits.append(delay);now[0]+=delay
    monkeypatch.setattr(relay,'_process',unavailable)
    monkeypatch.setattr(relay.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(relay.time,'sleep',advance)
    with pytest.raises(relay.RelayError,match='^relay_identity_unavailable$'):
        relay._initial_identity(Child(),total_deadline)
    assert relay._INITIAL_IDENTITY_TIMEOUT==0.5
    assert sum(waits)<=min(0.5,total_deadline)+1e-12
    assert now[0]==min(0.5,total_deadline)
