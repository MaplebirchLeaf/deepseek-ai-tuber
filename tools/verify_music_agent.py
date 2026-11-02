"""Explicit, single-run paid-model verification; hard cap two calls, no retries."""
import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from tools.obs_local import OBS
from tools.stream_audio import enable, status as audio_route
from tools.verify_music_local import BASE, control, mouth, state, wait_for


def selected_config_path():
    return Path(os.environ.get('LUNA_CONFIG_PATH') or Path.home() / '.config/deepseek-ai-tuber/config.json')


class MeteredCompletion:
    def __init__(self, complete, receipt, save):
        self.complete, self.receipt, self.save = complete, receipt, save

    def __call__(self, messages, tools):
        calls = self.receipt['model_calls']
        if len(calls) >= 2:
            raise RuntimeError('Two-request verification budget exhausted')
        row = {'attempt': len(calls) + 1, 'started_at': datetime.now(timezone.utc).isoformat()}
        calls.append(row)
        self.save()  # A failed/timeout attempt still consumes the budget.
        started = time.monotonic()
        try:
            reply = self.complete(messages, tools)
            row['tool_names'] = [item.get('function', {}).get('name') for item in reply.get('tool_calls', [])]
            row['has_text'] = bool(reply.get('content'))
            return reply
        except Exception as error:
            row['error_type'] = type(error).__name__
            row['http_status'] = getattr(error, 'status_code', None)
            raise
        finally:
            row['elapsed_seconds'] = round(time.monotonic() - started, 3)
            self.save()


class CoreSongs:
    def __init__(self, receipt):
        self.receipt = receipt

    def status(self):
        return state()

    def request(self, keyword, username=''):
        result = control('request', keyword)
        self.receipt['executed_tools'].append({'name': 'music_request', 'keyword': keyword, 'result': result,
                                              'mouth': mouth()})
        return result

    def control(self, action):
        before = mouth()
        result = control(action)
        self.receipt['executed_tools'].append({'name': 'music_' + action, 'result': result,
                                              'mouth_before': before, 'mouth_after': mouth()})
        return result


async def verify(args):
    if not args.execute:
        raise SystemExit('No model request sent. Use --execute only for an explicitly authorized run.')
    destination = args.output.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # A second invocation of the same authorized run cannot consume more calls.
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    config_path = selected_config_path()
    os.environ['LUNA_CONFIG_PATH'] = str(config_path)
    from utils.gpt_model.chatgpt import Chatgpt
    from utils.music_agent import MusicAgent
    config = json.loads(config_path.read_text())
    brain = deepcopy(config['chatgpt'])
    brain.update(request_limit=2, retry_unsupported_params=False, stream=False)
    adapter = Chatgpt(config['openai'], brain)
    receipt = {'model': brain['model'], 'budget': 2, 'automatic_retries': False,
               'model_calls': [], 'executed_tools': [], 'samples': [], 'phase': 'preflight'}
    def save():
        value = json.dumps(receipt, ensure_ascii=False, indent=2)
        for key in adapter.get_api_keys():
            value = value.replace(key, '[REDACTED]')
        temporary = destination.with_suffix('.tmp')
        temporary.write_text(value)
        temporary.chmod(0o600)
        os.replace(temporary, destination)
    save()
    agent = MusicAgent({'enable': True}, CoreSongs(receipt), adapter,
                      MeteredCompletion(adapter.get_tool_completion, receipt, save))
    audio = args.audio.resolve()
    if not audio.is_relative_to((ROOT / 'out').resolve()) or not audio.is_file():
        raise ValueError('只能重放 out/ 内已有的长语音。')
    enable()
    initial = state()
    if initial['playing'] or initial['queued_count'] or initial['resolving'] or mouth().get('session_count'):
        raise RuntimeError('已有音频/点歌任务，未打断。')
    async with OBS() as obs:
        if (await obs.call('GetStreamStatus'))['outputActive'] or (await obs.call('GetRecordStatus'))['outputActive']:
            raise RuntimeError('已有推流或录制，未执行。')
        if (await obs.call('GetInputSettings', {'inputName': '主播声音'}))['inputSettings'].get('device_id') != 'dafeiyu_stream.monitor':
            raise RuntimeError('OBS 未采集直播虚拟声卡。')
        recording = False
        try:
            control('request', '347230')
            await asyncio.sleep(2.2)
            control('request', '347230')
            await wait_for(lambda s: s['playing'] and s['queued_count'] == 1)
            await obs.call('StartRecord')
            recording = True
            response = requests.post(BASE + '/send', json={'type': 'replay', 'data': {
                'type': 'replay', 'file_path': str(audio), 'content': '本地音乐工具验证，重放已有回复。'}}, timeout=5)
            response.raise_for_status()
            if response.json().get('code') != 200:
                raise RuntimeError('原重放队列未接受语音。')
            for _ in range(30):
                if mouth().get('session_count'):
                    break
                await asyncio.sleep(.1)
            else:
                raise RuntimeError('没有检测到重放中的聊天音频。')
            receipt['phase'] = 'model'
            prompt = '这是本地测试。请把现在正在播放的歌切到下一首，再把网易云歌曲编号347230加入队列。请合并处理这两个操作，最后用一句话说明实际提交结果。'
            work = asyncio.create_task(asyncio.to_thread(agent.respond, '本地音乐工具实测', prompt))
            begin = time.monotonic()
            while not work.done():
                receipt['samples'].append({'seconds': round(time.monotonic() - begin, 2), 'mouth': mouth(), 'song': state()})
                await obs.call('GetRecordStatus')
                await asyncio.sleep(.2)
            receipt['reply'] = await work
            await asyncio.sleep(2)
            receipt['post_model_song'] = state()
            receipt['reserved_requests'] = adapter.request_count
            names = [item['name'] for item in receipt['executed_tools']]
            receipt['both_tools_executed'] = 'music_skip' in names and 'music_request' in names
            receipt['speech_active_after_tools'] = mouth().get('session_count') == 1
            receipt['phase'] = 'finished'
        except Exception as error:
            receipt['phase'] = 'failed'
            receipt['error_type'] = type(error).__name__
            raise
        finally:
            try:
                control('stop')
            finally:
                if recording:
                    receipt['recording'] = await obs.call('StopRecord')
                receipt['audio_route'] = audio_route()
                receipt['obs_audio_peak'] = obs.audio_peaks.get('主播声音', 0)
                receipt['stream_active'] = (await obs.call('GetStreamStatus'))['outputActive']
                save()
    print(json.dumps({k: v for k, v in receipt.items() if k not in ('samples',)}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--output', type=Path, required=True, help='本次授权唯一收据文件；已存在则拒绝执行')
    parser.add_argument('--audio', type=Path, required=True, help='out/内已有的至少35秒语音重放')
    asyncio.run(verify(parser.parse_args()))
