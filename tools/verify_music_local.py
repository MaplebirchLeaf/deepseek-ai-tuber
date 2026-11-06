"""Record music/replay locally; never starts a stream, bridge, model or TTS.

One operator owns music/recording during this test. Companion must be closed;
the core must already be running with manual game control and quiet capture.
"""
import argparse
import asyncio
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.obs_local import OBS, LOCAL_ENCODED_PROFILE
from tools.companion_local import relay
from tools.stream_audio import SINK, status as audio_route

BASE = 'http://127.0.0.1:8082'
MOUTH = 'http://127.0.0.1:5500/out/songroom/mouth.json'
HEADERS = {'X-Dafeiyu-Operator': '1'}


def api(path, data=None):
    reply = (requests.get(BASE+path, headers=HEADERS, timeout=3) if data is None else
             requests.post(BASE+path, headers=HEADERS, json=data, timeout=5))
    reply.raise_for_status()
    value = reply.json()
    if type(value) is not dict or value.get('code') != 200 or type(value.get('data')) is not dict:
        raise RuntimeError('本机核心未返回成功回执，未重试。')
    return value['data']


def state():
    return api('/music/status')


def control(action, keyword=''):
    return api('/music/control', {'action':action, **({'keyword':keyword} if action=='request' else {})})


def mouth():
    reply = requests.get(MOUTH, headers=HEADERS, timeout=3)
    reply.raise_for_status()
    return reply.json()


def companion_stopped():
    result = subprocess.run(['systemctl','--user','show','dafeiyu-companion.service',
        '--property=ActiveState','--value'], capture_output=True, text=True, timeout=3)
    return result.returncode == 0 and result.stdout.strip() == 'inactive'


def relay_status():
    return relay.run('status')


def valid_id(value):
    return type(value) is str and re.fullmatch('[a-f0-9]{32}', value) is not None


def playing_request(song, previous=None):
    return (song.get('playing') is True and song.get('current_source') == 'request'
            and not song.get('preparing') and not song.get('stopping')
            and valid_id(song.get('current_playback_id')) and song['current_playback_id'] != previous)


def voice_key(value, actor):
    if type(value) is not dict or type(value.get('session_count')) is not int:
        raise RuntimeError('口型会话状态未知。')
    if value['session_count'] == 0:
        return None
    updated = value.get('updated_at')
    if (value['session_count'] != 1 or not valid_id(value.get('playback_id'))
            or value.get('speaker') != actor or type(value.get('source_pid')) is not int
            or value['source_pid'] <= 0 or type(updated) not in (int,float)
            or not math.isfinite(updated) or not -1 <= time.time()-updated <= 3):
        raise RuntimeError('未取得新鲜、唯一且角色一致的人声播放证明。')
    return value['playback_id'], value['source_pid']


def save_report(value):
    parent = ROOT/'.local/music-test'
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder = Path(tempfile.mkdtemp(prefix='rehearsal-', dir=parent))
    path = folder/'verification.json'
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
    path.chmod(0o600)
    return path


async def verify(args):
    audio = args.audio
    if audio.is_symlink():
        raise ValueError('语音重放文件不能是符号链接。')
    audio = audio.resolve()
    if not audio.is_relative_to((ROOT/'out').resolve()) or not audio.is_file():
        raise ValueError('只允许重放 out/ 内已有的语音。')
    if not isinstance(args.text, str) or not 1 <= len(args.text.strip()) <= 4000:
        raise ValueError('请提供这段已有语音的真实字幕原文。')
    actor, second = args.actor, args.song_b or args.song_id
    interval = getattr(args, 'request_interval', 2.2)
    if actor not in ('main','pet'):
        raise ValueError('未知重放角色。')
    if type(interval) not in (int,float) or not 0 <= interval <= 120:
        raise ValueError('点歌间隔须为0–120秒，并不低于面板配置的冷却。')

    def guard():
        route = audio_route()
        if not companion_stopped():
            raise RuntimeError('请先正常关闭直播伴侣，本工具仅做 OBS 本地录制。')
        if (route.get('physical_outputs_muted') is not True or route.get('enabled') is not True
                or route.get('virtual_sink_present') is not True or route.get('default_sink') != SINK):
            raise RuntimeError('请先准备夜间虚拟声卡与实体静音；工具不更改系统声音。')
        runtime = api('/runtime/status')
        if (runtime.get('ready') is not True or runtime.get('mode') != 'running'
                or runtime.get('media_backend') != 'python-capability' or runtime.get('pending') != 0
                or runtime.get('inflight') is not False or runtime.get('cancelling') is not False
                or runtime.get('audio_muted') is not False or type(runtime.get('model_requests')) is not int
                or api('/game/status').get('mode') != 'manual'
                or api('/broadcast/status').get('source_state') not in ('waiting_live','disconnected')):
            raise RuntimeError('请先由操作者准备空闲运行核心、游戏手动与非直播来源。')
        return runtime

    initial = guard()
    songs = state()
    if (songs.get('available') is not True or songs.get('playing') is not False
            or songs.get('preparing') is not False or songs.get('queued_count') != 0
            or songs.get('resolving') or songs.get('pending_requests')
            or voice_key(mouth(), actor) is not None):
        raise RuntimeError('已有声音或点歌任务，未打断。请空闲时再测试。')
    transport = relay_status()
    if transport.get('running') is not False or transport.get('ready') is not False:
        raise RuntimeError('已有本地桥接输出，未启动录制。')

    report = {'passed':False, 'checks':[], 'samples':[], 'driver_model_requests':0, 'driver_tts_requests':0}
    async with OBS() as obs:
        if ((await obs.call('GetStreamStatus')).get('outputActive') is not False
                or (await obs.call('GetRecordStatus')).get('outputActive') is not False
                or (await obs.call('GetProfileList')).get('currentProfileName') != LOCAL_ENCODED_PROFILE
                or (await obs.call('GetInputSettings', {'inputName':'主播声音'})).get('inputSettings',{}).get('device_id') != SINK+'.monitor'):
            raise RuntimeError('请使用空闲的伴侣本地采集配置与主播虚拟声卡。')
        local = await obs.local_encoded_stream('status')
        if local.get('local_encoded_output') is not False or local.get('public_stream_active') is not False:
            raise RuntimeError('OBS 输出仍在运行，未启动录制。')
        recording = record_requested = music_owned = music_stopped = stop_requested = False
        began = time.monotonic()
        requested_at = began

        async def until(predicate, seconds=45, *, voice=None, silent=False):
            deadline = min(time.monotonic()+seconds, began+120)
            while time.monotonic() < deadline:
                song, signal = state(), mouth()
                if song.get('last_error'):
                    raise RuntimeError('歌曲解析或播放失败，未自动重试。')
                current = voice_key(signal, actor)
                if (voice is not None and current != voice) or (silent and current is not None):
                    raise RuntimeError('歌曲操作期间同一人声已结束或被替换，验收未通过。')
                if (await obs.call('GetStreamStatus')).get('outputActive') is not False:
                    raise RuntimeError('检测到新的 OBS 输出，已停止本轮验收。')
                if recording and (await obs.call('GetRecordStatus')).get('outputActive') is not True:
                    raise RuntimeError('本轮录制意外停止。')
                report['samples'].append({'seconds':round(time.monotonic()-began,2),
                    'song':{key:song.get(key) for key in ('playing','preparing','stopping','current_title','current_playback_id','queued_count')},
                    'mouth':{key:signal.get(key) for key in ('peak','session_count','speaker','playback_id')}})
                if len(report['samples']) > 512:
                    raise RuntimeError('达到本地验收采样上限。')
                if predicate(song, signal):
                    return song, signal
                await asyncio.sleep(.2)
            raise RuntimeError('本地播放证明等待超时，未重试操作。')

        def owned_guard():
            current = guard()
            if (current.get('epoch') != initial.get('epoch')
                    or current['model_requests'] != initial['model_requests']):
                raise RuntimeError('运行代际或模型请求计数发生变化，未继续验收。')

        async def request_song(query, voice=None):
            nonlocal requested_at, music_owned
            await until(lambda *_:time.monotonic()-requested_at >= interval,
                        interval+2, voice=voice, silent=voice is None)
            owned_guard()
            if not music_owned and any(state().get(key) for key in ('playing','preparing','queued_count','resolving','pending_requests')):
                raise RuntimeError('等待期间出现其它音乐任务，未打断。')
            requested_at=time.monotonic()
            music_owned=True
            control('request', query)

        try:
            owned_guard()
            await request_song(args.song_id)
            first, _ = await until(lambda s,_:playing_request(s), silent=True)
            first_id = first['current_playback_id']
            record_requested=True
            await obs.call('StartRecord');recording=True
            obs.audio_peaks['主播声音']=0
            owned_guard()
            replay = api('/send', {'type':'replay','data':{'speaker':actor,'file_path':str(audio),'content':args.text}})
            if replay.get('accepted') is not True or replay.get('state') != 'dispatched':
                raise RuntimeError('Rust 核心未接受已有语音重放，未重试。')
            _, signal = await until(lambda _,v:voice_key(v, actor) is not None, 10)
            voice = voice_key(signal, actor)
            await request_song(second, voice)
            inserted, _ = await until(lambda s,_:playing_request(s, first_id), voice=voice)
            second_id = inserted['current_playback_id']
            report.update(song_a_playback_id=first_id, song_b_playback_id=second_id,
                speech_playback_id=voice[0], insert_seconds=round(time.monotonic()-requested_at,3))
            report['checks'].append('new_request_replaced_current_music_with_same_speech')
            owned_guard();control('skip')
            await until(lambda s,_:s.get('current_playback_id') != second_id, 10, voice=voice)
            report['checks'].append('skip_kept_same_speech')
            await request_song(second, voice)
            await until(lambda s,_:playing_request(s, second_id), voice=voice)
            owned_guard();stop_requested=True
            control('stop');music_stopped=True
            await until(lambda s,_:not any(s.get(k) for k in ('playing','preparing','stopping','queued_count','resolving','pending_requests')), 10, voice=voice)
            report['checks'].append('stop_cleared_only_music_with_same_speech')
            await asyncio.sleep(1)
            await until(lambda *_:True, 2, voice=voice)
            owned_guard()
            report.update(obs_audio_peak=obs.audio_peaks.get('主播声音',0), model_request_delta=0,
                recording_stats=await obs.call('GetStats'), public_stream_active=False)
            if report['obs_audio_peak'] <= 0 or not any(s['mouth']['peak'] for s in report['samples']):
                raise RuntimeError('录制没有取得声音或口型信号。')
            report['passed']=True
        finally:
            errors=[]
            if music_owned and not stop_requested:
                try:control('stop')
                except Exception:errors.append('music_cleanup_failed')
            elif stop_requested and not music_stopped:
                errors.append('music_stop_unverified')
            if recording:
                try:
                    report['recording']=await obs.call('StopRecord')
                    # StopRecord can acknowledge before the encoder has closed
                    # its file. Poll the receipt; never press StopRecord twice.
                    deadline=min(time.monotonic()+5,began+120)
                    while (status:=(await obs.call('GetRecordStatus')).get('outputActive')) is not False:
                        if status is not True or time.monotonic()>=deadline:
                            errors.append('recording_stop_unverified')
                            break
                        await asyncio.sleep(.1)
                except Exception:errors.append('recording_cleanup_failed')
            elif record_requested:
                try:
                    if (await obs.call('GetRecordStatus')).get('outputActive') is not False:
                        errors.append('recording_start_unverified')
                except Exception:errors.append('recording_start_unverified')
            report['cleanup_errors']=errors
            if errors:report['passed']=False
            path=save_report(report)
            if errors:raise RuntimeError(f'本轮清理未确认，请查看本机报告：{path}')
    report['report_path']=str(path)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--song-id', required=True, help='A 曲网易云歌曲编号或链接')
    parser.add_argument('--song-b', help='B 曲；省略时同曲重播，以播放ID核实插播')
    parser.add_argument('--audio', type=Path, required=True, help='out/ 内已有语音，需覆盖验证时长')
    parser.add_argument('--text', required=True, help='已有语音的真实字幕原文')
    parser.add_argument('--actor', choices=('main','pet'), default='main')
    parser.add_argument('--request-interval', type=float, default=2.2,
                        help='请求最小间隔秒数，不低于面板点歌冷却；不修改原配置')
    try:
        result=asyncio.run(verify(parser.parse_args()))
        print(json.dumps({key:value for key,value in result.items() if key!='samples'},ensure_ascii=False))
    except (OSError,ValueError,RuntimeError,requests.RequestException) as error:
        parser.exit(1, str(error)+'\n')
