"""Record real member music plus an existing reply; never calls LLM or TTS."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.obs_local import OBS
from tools.stream_audio import enable, status as audio_route

BASE = 'http://127.0.0.1:8082'


def state():
    reply = requests.get(BASE + '/music/status', timeout=3)
    reply.raise_for_status()
    return reply.json()['data']


def control(action, keyword=''):
    reply = requests.post(BASE + '/music/control', headers={'X-Dafeiyu-Operator': '1'},
                          json={'action': action, 'keyword': keyword}, timeout=3)
    reply.raise_for_status()
    return reply.json()['data']


def mouth():
    return json.loads((ROOT / 'out/songroom/mouth.json').read_text())


async def wait_for(predicate, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = state()
        if value.get('last_error'):
            raise RuntimeError(value['last_error'])
        if predicate(value):
            return value
        await asyncio.sleep(.2)
    raise RuntimeError('歌曲状态等待超时。')


async def verify(args):
    audio = args.audio.resolve()
    if not audio.is_relative_to((ROOT / 'out').resolve()) or not audio.is_file():
        raise ValueError('只允许重放 out/ 内已有的语音。')
    enable()
    initial = state()
    if initial['playing'] or initial['queued_count'] or initial['resolving'] or initial['pending_requests'] or mouth().get('session_count'):
        raise RuntimeError('已有声音或点歌任务，未打断。请空闲时再测试。')
    async with OBS() as obs:
        if (await obs.call('GetStreamStatus'))['outputActive'] or (await obs.call('GetRecordStatus'))['outputActive']:
            raise RuntimeError('已有推流或录制，未执行测试。')
        profile = (await obs.call('GetProfileList'))['currentProfileName']
        capture = (await obs.call('GetInputSettings', {'inputName': '主播声音'}))['inputSettings']['device_id']
        if profile != 'DFYLocal' or capture != 'dafeiyu_stream.monitor':
            raise RuntimeError('请先配置 DFYLocal 和夜间虚拟声音采集。')
        started = False
        samples, checks = [], []
        try:
            # 同一首曲目排三次，只下载/复用该曲，验证跳过后保留队列和停止后清队列。
            for index in range(3):
                control('request', args.song_id)
                if index < 2:
                    await asyncio.sleep(2.2)
            await wait_for(lambda s: s['playing'] and s['queued_count'] == 2)
            await obs.call('StartRecord')
            started = True
            reply = requests.post(BASE + '/send', json={'type': 'replay', 'data': {
                'type': 'replay', 'file_path': str(audio), 'content': '晚上好呀，我是大肥鱼，来陪你唠两句～'}}, timeout=5)
            if reply.json().get('code') != 200:
                raise RuntimeError('原语音重放队列拒绝请求。')
            begin = time.monotonic()
            skipped = stopped = False
            while time.monotonic() - begin < 20:
                elapsed = time.monotonic() - begin
                voice, song = mouth(), state()
                samples.append({'seconds': round(elapsed, 2), 'mouth': voice, 'song': song})
                await obs.call('GetRecordStatus')
                if elapsed > 2 and not skipped and voice.get('session_count'):
                    control('skip')
                    await wait_for(lambda s: s['playing'] and not s['stopping'] and s['queued_count'] == 1, 10)
                    after = mouth()
                    assert after['session_count'] == 1 and after['source_pid'] == voice['source_pid'], '切歌中断了聊天'
                    checks.append('skip_kept_speech_and_next_song')
                    skipped = True
                if elapsed > 5 and skipped and not stopped:
                    control('stop')
                    await wait_for(lambda s: not s['playing'] and s['queued_count'] == 0, 10)
                    assert mouth()['session_count'] == 1, '停止歌曲中断了聊天'
                    checks.append('stop_cleared_only_songs')
                    stopped = True
                await asyncio.sleep(.15)
            assert skipped and stopped and mouth()['session_count'] == 0
            result = {'checks': checks, 'samples': samples, 'audio_route': audio_route(),
                'obs_audio_peak': obs.audio_peaks.get('主播声音', 0),
                'stream_active': (await obs.call('GetStreamStatus'))['outputActive'],
                'stats': await obs.call('GetStats'), 'new_llm_requests': 0, 'new_tts_requests': 0}
        finally:
            try:
                control('stop')
            finally:
                recording = await obs.call('StopRecord') if started else None
        result['recording'] = recording
        folder = ROOT / '.local/music-test'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'obs-verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(json.dumps({k: v for k, v in result.items() if k != 'samples'}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--song-id', default='347230')
    parser.add_argument('--audio', type=Path, required=True, help='已有的至少18秒语音重放文件')
    asyncio.run(verify(parser.parse_args()))
