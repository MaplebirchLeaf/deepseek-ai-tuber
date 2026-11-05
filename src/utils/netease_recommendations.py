"""Daily or official popular list: private metadata cache and bounded retry.

Protocol reference (no upstream source copied):
https://github.com/feeluown/feeluown-netease/blob/master/fuo_netease/api.py
Uses the existing system OpenSSL for standard AES-CBC; installs no package.
"""
import base64
from datetime import date
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import time
import urllib.request

from utils.config_write import write_config
from utils.netease_music import (HEADERS, NeteaseError, _NeteaseRedirect, _http_get, _json_body,
                                _read_music_u, _safe_url, _song_ids)

ENDPOINT = 'https://music.163.com/weapi/v3/discovery/recommend/songs'
POPULAR_ID = 3778678  # NetEase's 热歌榜, creator userId=1; never a configured URL.
CACHE = Path.home()/'.local/share/deepseek-ai-tuber/music/daily-recommendations.json'


def _weapi(body):
    secret = os.urandom(16).hex()[:16].encode('ascii')
    def aes(value, key):
        try:
            result = subprocess.run(['/usr/bin/openssl', 'enc', '-aes-128-cbc', '-K', key.hex(),
                '-iv', b'0102030405060708'.hex()], input=value, capture_output=True, timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            raise NeteaseError('每日推荐所需的本机加密组件不可用。') from None
        if result.returncode: raise NeteaseError('每日推荐请求封装失败。')
        return base64.b64encode(result.stdout)
    modulus = int('00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615'
        'bb7b725152b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf'
        '695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46'
        'bee255932575cce10b424d813cfe4875d3e82047b97ddef52741d546b'
        '8e289dc6935b3ece0462db0a22b8e7', 16)
    wrapped = aes(aes(json.dumps(body).encode(), b'0CoJUm6Qyw8W8jud'), secret)
    envelope = format(pow(int.from_bytes(secret[::-1], 'big'), 65537, modulus), '0256x')
    from urllib.parse import urlencode
    return urlencode({'params': wrapped.decode('ascii'), 'encSecKey': envelope}).encode('ascii')


def _post(url, headers, payload):
    _safe_url(url, authenticated=True)
    request = urllib.request.Request(url, headers=headers, data=payload, method='POST')
    try:
        with urllib.request.build_opener(_NeteaseRedirect()).open(request, timeout=10) as response:
            raw = response.read(1024*1024+1)
        if len(raw)>1024*1024: raise NeteaseError('每日推荐响应超过大小上限。')
        return _json_body(raw)
    except (OSError, ValueError, http.client.HTTPException):
        raise NeteaseError('网易云每日推荐暂不可用，稍后自动退避重试。') from None


def _tracks(raw):
    if type(raw) is not list: raise NeteaseError('网易云自动播放曲目格式已变化。')
    result, seen = [], set()
    for item in raw[:100]:
        if type(item) is not dict: continue
        try: identifier, name, artist, _ = _song_ids(item)
        except NeteaseError: continue
        if identifier in seen or type(item.get('name')) is not str or not item['name'].strip(): continue
        seen.add(identifier)
        result.append({'id':identifier, 'name':name, 'artists':[{'name':artist}]})
        if len(result)==30: break
    if not result: raise NeteaseError('暂时没有可用的自动播放曲目。')
    return result


def fetch_daily_recommendations():
    token = _read_music_u()
    if not token: raise NeteaseError('请先保存网易云 MUSIC_U 登录凭据。')
    response = _post(ENDPOINT, {**HEADERS, 'Cookie':f'MUSIC_U={token}; os=pc; appver=2.9.7',
        'Content-Type':'application/x-www-form-urlencoded'}, _weapi({'csrf_token':''}))
    if response.get('code') != 200:
        raise NeteaseError('网易云未提供会员每日推荐，请在本机检查登录状态。')
    data = response.get('data')
    if type(data) is not dict: raise NeteaseError('网易云每日推荐格式已变化。')
    return _tracks(data.get('dailySongs'))


def fetch_popular_recommendations():
    """Public chart metadata only; the existing resolver still checks playback rights."""
    body, _ = _http_get(f'https://music.163.com/api/playlist/detail?id={POPULAR_ID}', HEADERS, 10)
    response = _json_body(body)
    playlist = response.get('result')
    if (response.get('code')!=200 or type(playlist) is not dict or playlist.get('id')!=POPULAR_ID):
        raise NeteaseError('网易云热歌榜暂不可用，稍后自动退避重试。')
    return _tracks(playlist.get('tracks'))


def _member_key():
    token = _read_music_u()
    if not token: raise NeteaseError('请先保存网易云 MUSIC_U 登录凭据。')
    return hashlib.sha256(token.encode()).hexdigest()


class DailyRecommendations:
    def __init__(self, *, cache=CACHE, fetch=None, clock=time.time,
                 day=lambda:date.today().isoformat(), source='daily'):
        if source not in ('daily','popular'): raise NeteaseError('自动播放来源只支持每日推荐或网易云热歌榜。')
        self.source=source
        if source=='popular' and cache==CACHE: cache=CACHE.with_name('popular-recommendations.json')
        if fetch is None: fetch=fetch_popular_recommendations if source=='popular' else fetch_daily_recommendations
        self.cache, self.fetch, self.clock, self.day = Path(cache), fetch, clock, day
        self._state = None
        self._unloaded_failures = 0
        self._unloaded_retry_at = 0

    def _load(self):
        key, day = _member_key(), self.day()
        if self._state is not None and (self._state['member'],self._state['day'])==(key,day): return
        self._state = dict(schema=3, source=self.source, member=key, day=day, tracks=[], cursor=0, failures=0, retry_at=0, exhausted=False)
        try:
            fd=os.open(self.cache,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as stream:
                info=os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>65536: return
                value=json.loads(stream.read(65537))
            if type(value) is dict and value.get('schema') in (1,2) and self.source=='daily':
                expected=set(self._state)-{'source'}-({'exhausted'} if value['schema']==1 else set())
                if set(value)==expected: value={'exhausted':False,**value,'schema':3,'source':'daily'}
            if (type(value) is dict and set(value)==set(self._state) and value['schema']==3
                    and value['source']==self.source and value['member']==key and value['day']==day
                    and type(value['cursor']) is int and value['cursor']>=0
                    and type(value['failures']) is int and 0<=value['failures']<=3
                    and type(value['retry_at']) in (int,float) and 0<=value['retry_at']<2**63
                    and type(value['exhausted']) is bool):
                value['tracks']=_tracks(value['tracks']) if value['tracks'] else []
                self._state=value
        except (OSError,ValueError,TypeError,NeteaseError): pass

    def _save(self):
        try:
            self.cache.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            self.cache.parent.chmod(0o700)
            write_config(self.cache,self._state)
        except OSError: raise NeteaseError('自动播放缓存无法保存，未连续拉取曲目。') from None

    def failed(self):
        if self._state is None:
            self._unloaded_failures=min(3,self._unloaded_failures+1)
            self._unloaded_retry_at=self.clock()+(120,240,900)[self._unloaded_failures-1]
            return
        self._state['failures']=min(3,self._state['failures']+1)
        self._state['retry_at']=self.clock()+(120,240,900)[self._state['failures']-1]
        self._save()

    def next_song(self):
        if self.clock()<self._unloaded_retry_at: raise NeteaseError('自动播放正在退避，请稍后再试。')
        try:return self._next_song()
        except NeteaseError:
            # Missing credentials and a failed cache write happen before the
            # resolver starts. They still need a delay, even without a state.
            state=self.status()
            if not state['retry_seconds'] and not state['blocked_today']:
                try:self.failed()
                except NeteaseError:pass
            raise

    def _next_song(self):
        self._load()
        if self._state['exhausted']: raise NeteaseError('今天的推荐暂没有可播放曲目，仍可手动点歌。')
        if self.clock()<self._state['retry_at']: raise NeteaseError('自动播放正在退避，请稍后再试。')
        if not self._state['tracks']:
            try: self._state['tracks']=_tracks(self.fetch())
            except Exception as error:
                self.failed()
                if isinstance(error,NeteaseError): raise
                raise NeteaseError('网易云自动播放曲目暂不可用，稍后自动退避重试。') from None
        item=self._state['tracks'][self._state['cursor']%len(self._state['tracks'])]
        self._state['cursor']+=1
        self._save()
        return dict(item)

    def skip_unavailable(self, identifier):
        """Drop only the failed daily candidate; never change a viewer's request."""
        self._load()
        tracks=self._state['tracks']
        index=next((i for i,item in enumerate(tracks) if item['id']==identifier),None)
        if index is None: raise NeteaseError('推荐曲目身份已变化，未跳过其他歌曲。')
        tracks.pop(index)
        self._state.update(cursor=index%len(tracks) if tracks else 0,
                           exhausted=not tracks, retry_at=self.clock()+2)
        self._save()

    def succeeded(self):
        self._load()
        self._unloaded_failures=0
        self._unloaded_retry_at=0
        if self._state['failures']:
            self._state.update(failures=0,retry_at=0);self._save()

    def status(self):
        value=self._state or {}
        if value.get('day')!=self.day(): value={}
        return {'cached_songs':len(value.get('tracks',[])), 'failures':max(value.get('failures',0),self._unloaded_failures),
                'retry_seconds':max(0,math.ceil(max(value.get('retry_at',0),self._unloaded_retry_at)-self.clock())),
                'blocked_today':value.get('exhausted',False)}
