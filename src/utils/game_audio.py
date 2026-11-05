"""A saved gain for this Steam game's owned playback streams, never a sink or voice bus."""
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from utils.config_write import write_config

APP_ID=4348910
PREFERENCE=Path.home()/'.config/deepseek-ai-tuber/game-audio.json'


def _preference(path):
    try: descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return None
    with os.fdopen(descriptor,'rb') as source:
        info=os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>4096):
            raise ValueError('game_audio_preference_unsafe')
        value=json.loads(source.read(4097))
    if (type(value) is not dict or set(value)!={'schema','app_id','volume_percent'}
            or type(value['schema']) is not int or value['schema']!=1 or value['app_id']!=APP_ID
            or type(value['volume_percent']) is not int or not 0<=value['volume_percent']<=100):
        raise ValueError('game_audio_preference_invalid')
    return value['volume_percent']


def save_preference(percent,*,path=PREFERENCE):
    if type(percent) is not int or not 0<=percent<=100:raise ValueError('game_audio_volume_invalid')
    path=Path(path)
    if path.exists() or path.is_symlink():_preference(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    path.parent.chmod(0o700)
    write_config(path,{'schema':1,'app_id':APP_ID,'volume_percent':percent})


class GameAudioPolicy:
    def __init__(self,*,path=PREFERENCE,run=subprocess.run,clock=time.monotonic,proc_root=Path('/proc')):
        self.path=Path(path)
        self.percent=_preference(self.path)
        self.run,self.clock,self.proc_root=run,clock,Path(proc_root)
        self.next_poll=0
        self.seen=set()

    def game_identity(self,pid,start):
        try:
            folder=self.proc_root/str(pid)
            if folder.stat().st_uid!=os.getuid():return False
            before=(folder/'stat').read_text().rsplit(')',1)[1].split()
            if before[0] in ('Z','X') or before[19]!=start:return False
            args=(folder/'cmdline').read_bytes().split(b'\0')[:3]
            if not any(Path(arg.decode().replace('\\','/')).name=='Probably Stolen.exe' for arg in args):return False
            env=dict(item.split(b'=',1) for item in (folder/'environ').read_bytes().split(b'\0') if b'=' in item)
            if any(env.get(key)!=str(APP_ID).encode() for key in (b'SteamAppId',b'SteamGameId')):return False
            return (folder/'stat').read_text().rsplit(')',1)[1].split()[19]==start
        except (OSError,ValueError,IndexError,UnicodeError):return False

    def _command(self,*args):
        value=self.run(list(args),capture_output=True,text=True,timeout=2)
        if value.returncode:raise ValueError('game_audio_command_failed')
        return value.stdout

    def _nodes(self):
        raw=self._command('/usr/bin/pw-dump')
        if len(raw)>2*1024*1024:raise ValueError('game_audio_snapshot_too_large')
        nodes=json.loads(raw)
        if type(nodes) is not list or any(type(node) is not dict for node in nodes):raise ValueError('game_audio_snapshot_invalid')
        return nodes

    def _target(self,node,owned):
        try:
            props=node['info']['props'];pid=int(props['application.process.id']);serial=int(props['object.serial'])
            identifier=node['id'];start=owned.get(pid)
            if (type(identifier) is not int or not 0<identifier<2**32 or serial<=0
                    or props['media.class']!='Stream/Output/Audio' or not start
                    or not self.game_identity(pid,start)):return None
            return {'node_id':identifier,'serial':serial,'pid':pid,'start':start}
        except (KeyError,TypeError,ValueError):return None

    def _same(self,target,owned):
        return any(self._target(node,owned)==target for node in self._nodes() if node.get('id')==target['node_id'])

    def _volume(self,identifier):
        value=self._command('/usr/bin/wpctl','get-volume',str(identifier)).strip()
        match=re.fullmatch(r'Volume: ([0-9]+(?:\.[0-9]+)?)(?: \[MUTED\])?',value)
        if not match or not math.isfinite(float(match[1])):raise ValueError('game_audio_volume_unavailable')
        return value,float(match[1])

    def poll(self,owned):
        """Caller supplies its current PID/start identities; run inside the existing game loop."""
        result={'changed':0,'attempted':0,'streams':[]}
        if self.clock()<self.next_poll:return result
        self.next_poll=self.clock()+5
        try:percent=_preference(self.path)
        except (OSError,ValueError):
            result['error']='game_audio_preference_invalid'
            return result
        if percent!=self.percent:self.seen.clear()
        self.percent=percent
        if self.percent is None:return result
        eligible={pid:start for pid,start in owned.items() if self.game_identity(pid,start)}
        if not eligible:return result
        try:
            for node in self._nodes():
                target=self._target(node,eligible)
                if target is None:continue
                key=(target['serial'],target['pid'],target['start'],self.percent)
                if key in self.seen:continue
                before,_=self._volume(target['node_id'])
                if not self._same(target,eligible):raise ValueError('game_audio_identity_changed')
                result['attempted']+=1
                # wpexec binds this serial/PID once and writes through the Node
                # proxy; a removed/reused numeric ID cannot retarget the write.
                outcome=self._command('/usr/bin/wpexec',str(Path(__file__).with_name('game_audio_bound.lua')),
                    json.dumps({'serial':target['serial'],'pid':target['pid'],'percent':self.percent}))
                if outcome.strip()!='GAME_AUDIO_BOUND_APPLIED':raise ValueError('game_audio_readback_failed')
                if not self._same(target,eligible):raise ValueError('game_audio_identity_changed')
                after,volume=self._volume(target['node_id'])
                if abs(volume-self.percent/100)>.005:raise ValueError('game_audio_readback_failed')
                self.seen.add(key);result['changed']+=1
                result['streams'].append({**target,'before':before,'after':after})
        except (OSError,ValueError,subprocess.TimeoutExpired) as error:
            result['error']=str(error) if type(error) is ValueError and str(error).startswith('game_audio_') else 'game_audio_unavailable'
        return result
