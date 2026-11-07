"""Authenticated OBS helper; streaming control is restricted to fixed local SRT."""
import argparse
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import uuid
import time
import sys
from collections import deque
from urllib.parse import urlsplit
import requests

import websockets
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.stream_audio import SINK, enable as enable_quiet, settings as audio_settings, status as audio_route_status
from tools.companion_local.relay import CALLER_URL as LOCAL_ENCODED_URL

CREDENTIALS = Path.home() / '.config/dafeiyu/obs-local.json'
_REQUEST_TIMEOUT = 15
_STREAM_STATE_TIMEOUT = 15
LOCAL_ENCODED_PROFILE = '伴侣本地采集'
_STREAM_STATES = {
    'OBS_WEBSOCKET_OUTPUT_STARTING', 'OBS_WEBSOCKET_OUTPUT_STARTED',
    'OBS_WEBSOCKET_OUTPUT_STOPPING', 'OBS_WEBSOCKET_OUTPUT_STOPPED',
    'OBS_WEBSOCKET_OUTPUT_RECONNECTING', 'OBS_WEBSOCKET_OUTPUT_RECONNECTED',
}


class OBS:
    async def __aenter__(self):
        settings = json.loads(CREDENTIALS.read_text())
        self.ws = await websockets.connect('ws://127.0.0.1:4455', open_timeout=5, max_size=16 * 1024 * 1024)
        try:
            hello = json.loads(await self.ws.recv())['d']
            auth = hello.get('authentication')
            identify = {'rpcVersion': 1, 'eventSubscriptions': (1 << 16) | 64}
            if auth:
                secret = base64.b64encode(hashlib.sha256((settings['password'] + auth['salt']).encode()).digest()).decode()
                identify['authentication'] = base64.b64encode(hashlib.sha256((secret + auth['challenge']).encode()).digest()).decode()
            await self.ws.send(json.dumps({'op': 1, 'd': identify}))
            result = json.loads(await self.ws.recv())
            if result['op'] != 2:
                raise RuntimeError('OBS authentication failed')
        except BaseException:
            await self.ws.close()
            raise
        self.events = deque(maxlen=256)
        self.audio_peaks = {}
        self._pending = {}
        self._receiver_error = None
        self.output_control_lock = asyncio.Lock()
        self._stream_sequence = 0
        self._stream_state = None
        self._stream_changed = asyncio.Event()
        self._receiver = asyncio.create_task(self._receive())
        return self

    async def __aexit__(self, *args):
        if self._receiver_error is None:
            self._receiver_error = RuntimeError('OBS connection closed')
        self._stream_changed.set()
        self._receiver.cancel()
        await asyncio.gather(self._receiver, return_exceptions=True)
        await self.ws.close()

    async def _receive(self):
        # Drain subscribed events even between calls so WebSocket flow control
        # cannot block keepalive frames. This is the only post-handshake reader.
        try:
            while True:
                value = json.loads(await self.ws.recv())
                if value['op'] == 5:
                    event = value['d']
                    self.events.append(event)
                    if event.get('eventType') == 'StreamStateChanged':
                        state = event.get('eventData', {}).get('outputState')
                        self._stream_sequence += 1
                        self._stream_state = state if isinstance(state, str) and state in _STREAM_STATES else 'unknown'
                        self._stream_changed.set()
                    if event.get('eventType') == 'InputVolumeMeters':
                        for item in event['eventData']['inputs']:
                            peak = max((channel[1] for channel in item.get('inputLevelsMul', [])), default=0)
                            name = item['inputName']
                            self.audio_peaks[name] = max(self.audio_peaks.get(name, 0), peak)
                elif value['op'] == 7:
                    result = value['d']
                    future = self._pending.get(result['requestId'])
                    if future is not None and not future.done():
                        future.set_result(result)
        except Exception as error:
            self._receiver_error = error
        finally:
            if self._receiver_error is None:
                self._receiver_error = RuntimeError('OBS connection closed')
            self._stream_changed.set()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(self._receiver_error)

    async def call(self, request, data=None):
        # This helper intentionally has no general-purpose CLI request passthrough.
        if ('Stream' in request and request != 'GetStreamStatus') or 'VirtualCam' in request:
            raise ValueError('Only local scene and recording operations are allowed')
        return await self._exchange(request, data)

    async def _exchange(self, request, data=None):
        """Transport primitive; callers must expose only their fixed validated operations."""
        if self._receiver_error is not None:
            raise RuntimeError('OBS connection unavailable') from self._receiver_error
        rid = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self._pending[rid] = future

        async def exchange():
            await self.ws.send(json.dumps({'op': 6, 'd': {'requestType': request, 'requestId': rid, 'requestData': data or {}}}))
            return await future

        try:
            result = await asyncio.wait_for(exchange(), _REQUEST_TIMEOUT)
            if not result['requestStatus']['result']:
                raise RuntimeError(f"{request}: {result['requestStatus'].get('comment', 'failed')}")
            return result.get('responseData', {})
        finally:
            self._pending.pop(rid, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()  # Also retrieve errors if send() failed first.

    @property
    def stream_state(self):
        return self._stream_state

    def mark_stream_state(self):
        if self._receiver_error is not None:
            raise RuntimeError('OBS connection unavailable') from self._receiver_error
        return self._stream_sequence

    async def wait_stream_state(self, state, *, after, timeout=None):
        """Wait for an exact new stream terminal event on this connection."""
        timeout = _STREAM_STATE_TIMEOUT if timeout is None else timeout
        if (state not in ('OBS_WEBSOCKET_OUTPUT_STARTED', 'OBS_WEBSOCKET_OUTPUT_STOPPED')
                or type(after) is not int or not 0 <= after <= self._stream_sequence
                or type(timeout) not in (int, float) or not 0 < timeout <= 30):
            raise ValueError('Invalid OBS stream state wait')
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            if self._receiver_error is not None:
                raise RuntimeError('OBS connection unavailable') from self._receiver_error
            if self._stream_state == 'unknown':
                raise RuntimeError('OBS stream state unknown')
            if self._stream_sequence > after and self._stream_state == state:
                return
            self._stream_changed.clear()
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError('OBS local stream state did not complete')
            await asyncio.wait_for(self._stream_changed.wait(), remaining)

    async def _local_encoded_snapshot(self):
        profile = await self.call('GetProfileList')
        service = await self._exchange('GetStreamServiceSettings')
        settings = service.get('streamServiceSettings')
        if (profile.get('currentProfileName') != LOCAL_ENCODED_PROFILE
                or service.get('streamServiceType') != 'rtmp_custom'
                or not isinstance(settings, dict)
                or settings.get('server') != LOCAL_ENCODED_URL
                or settings.get('key') != '' or settings.get('use_auth') is not False
                or settings.get('username') != '' or settings.get('password') != ''):
            raise RuntimeError('OBS local encoded target rejected')
        status = await self.call('GetStreamStatus')
        recording = await self.call('GetRecordStatus')
        active = status.get('outputActive')
        if (type(active) is not bool or status.get('outputReconnecting') is not False
                or recording.get('outputActive') is not False):
            raise RuntimeError('OBS local output status unknown or conflicting')
        state = self._stream_state
        if (state not in (None, 'OBS_WEBSOCKET_OUTPUT_STARTED', 'OBS_WEBSOCKET_OUTPUT_STOPPED',
                          'OBS_WEBSOCKET_OUTPUT_RECONNECTED')
                or state == 'OBS_WEBSOCKET_OUTPUT_STOPPED' and active
                or state in ('OBS_WEBSOCKET_OUTPUT_STARTED', 'OBS_WEBSOCKET_OUTPUT_RECONNECTED') and not active):
            raise RuntimeError('OBS local stream is not in a stable state')
        return active

    async def local_encoded_stream(self, action):
        """Control only the fixed local encoded SRT target, with no URL input.

        Requires an exclusive owner session: OBS has no atomic service-check and
        start operation. Checks before/after a command do not prevent concurrent
        external UI changes. Terminal events are logical lifecycle notifications,
        not a native-resource teardown barrier. No automatic retry is performed.
        """
        if action not in ('status', 'start', 'stop'):
            raise ValueError('Unsupported local encoded stream action')
        async with self.output_control_lock:
            try:
                active = await self._local_encoded_snapshot()
                route = audio_route_status()
                muted = route.get('physical_outputs_muted')
                if type(muted) is not bool or action == 'start' and not muted:
                    raise RuntimeError('OBS local physical audio status rejected')
                if action != 'status':
                    expected = action == 'start'
                    # Re-read the target immediately before any side effect.
                    active = await self._local_encoded_snapshot()
                    if expected and audio_route_status().get('physical_outputs_muted') is not True:
                        raise RuntimeError('OBS local physical audio status rejected')
                    if active is not expected:
                        mark = self.mark_stream_state()
                        await self._exchange('StartStream' if expected else 'StopStream')
                        target = 'OBS_WEBSOCKET_OUTPUT_STARTED' if expected else 'OBS_WEBSOCKET_OUTPUT_STOPPED'
                        await self.wait_stream_state(target, after=mark)
                    active = await self._local_encoded_snapshot()
                    if active is not expected:
                        raise RuntimeError('OBS local encoded state readback rejected')
                    muted = audio_route_status().get('physical_outputs_muted')
                    if type(muted) is not bool or expected and not muted:
                        raise RuntimeError('OBS local physical audio status rejected')
                return {'local_encoded_output': active, 'target_matches': True,
                        'public_stream_active': False, 'recording_active': False,
                        'physical_outputs_muted': muted}
            except asyncio.TimeoutError:
                raise asyncio.TimeoutError('OBS 本地编码输出切换超时。') from None
            except Exception:
                raise RuntimeError('OBS 本地编码输出未完成验证或切换。') from None


async def sync_audio_source(obs, quiet):
    """Update only the existing local broadcaster input and disable monitoring."""
    if (await obs.call('GetProfileList'))['currentProfileName'] != 'DFYLocal':
        raise RuntimeError('请先选择 OBS 的 DFYLocal 配置。')
    await obs.call('SetInputSettings', {'inputName': '主播声音', 'inputSettings': {
        'device_id': SINK + '.monitor' if quiet else 'default'}})
    await obs.call('SetInputAudioMonitorType', {'inputName': '主播声音',
        'monitorType': 'OBS_MONITORING_TYPE_NONE'})


async def set_preview(obs, enabled):
    if type(enabled) is not bool:
        raise ValueError('预览状态必须为布尔值。')
    scene, source = '本地聊天直播', '主播画面'
    if (await obs.call('GetProfileList'))['currentProfileName'] != 'DFYLocal':
        raise RuntimeError('请先选择 OBS 的 DFYLocal 配置。')
    if (await obs.call('GetCurrentProgramScene'))['currentProgramSceneName'] != scene:
        raise RuntimeError('请先选择 OBS 的本地聊天直播场景。')
    settings = await obs.call('GetInputSettings', {'inputName': source})
    url = urlsplit(settings['inputSettings'].get('url', ''))
    if (settings.get('inputKind') != 'browser_source' or url.scheme != 'http'
            or url.netloc != '127.0.0.1:12345'
            or url.path not in ('/Live2D/stage-portrait.html', '/Live2D/stage-landscape.html')):
        raise RuntimeError('主播画面不是原本地舞台浏览器源，未修改预览。')
    item = {'sceneName': scene, 'sceneItemId': (await obs.call('GetSceneItemId', {
        'sceneName': scene, 'sourceName': source}))['sceneItemId']}
    current = (await obs.call('GetSceneItemEnabled', item))['sceneItemEnabled']
    outputs = (await obs.call('GetOutputList')).get('outputs')
    if not isinstance(outputs, list) or any(output.get('outputActive') is not False for output in outputs):
        raise RuntimeError('OBS 输出未停止或状态未知；请先停止推流、录制、虚拟摄像头和回放缓存。')
    if not enabled and settings['inputSettings'].get('shutdown') is not True:
        await obs.call('SetInputSettings', {'inputName': source, 'inputSettings': {'shutdown': True}, 'overlay': True})
    if current is not enabled:
        await obs.call('SetSceneItemEnabled', {**item, 'sceneItemEnabled': enabled})
    actual = (await obs.call('GetSceneItemEnabled', item))['sceneItemEnabled']
    if actual is not enabled:
        raise RuntimeError('OBS 预览状态未按请求更新，请检查当前场景。')
    return actual


async def configure(obs):
    profiles = await obs.call('GetProfileList')
    if profiles['currentProfileName'] != 'DFYLocal':
        raise RuntimeError('Select the isolated DFYLocal profile before configuration')
    scene = '本地聊天直播'
    scenes = await obs.call('GetSceneList')
    if scene not in [item['sceneName'] for item in scenes['scenes']]:
        await obs.call('CreateScene', {'sceneName': scene})
    await obs.call('SetCurrentProgramScene', {'sceneName': scene})
    inputs = await obs.call('GetInputList')
    names = {item['inputName'] for item in inputs['inputs']}
    capture_device = SINK + '.monitor' if audio_settings().get('enabled') else 'default'
    specifications = [
        ('主播画面', 'browser_source', {'url': 'http://127.0.0.1:12345/Live2D/stage-portrait.html', 'width': 1080, 'height': 1920, 'fps': 30, 'css': '', 'shutdown': False, 'restart_when_active': False}),
        ('主播声音', 'pulse_output_capture', {'device_id': capture_device}),
    ]
    for name, kind, settings in specifications:
        if name not in names:
            await obs.call('CreateInput', {'sceneName': scene, 'inputName': name, 'inputKind': kind, 'inputSettings': settings, 'sceneItemEnabled': True})
        elif name == '主播声音':
            await obs.call('SetInputSettings', {'inputName': name, 'inputSettings': settings})
    await obs.call('SetInputAudioMonitorType', {'inputName': '主播声音', 'monitorType': 'OBS_MONITORING_TYPE_NONE'})
    await obs.call('SetInputMute', {'inputName': '主播声音', 'inputMuted': False})
    existing = {item['filterName'] for item in (await obs.call('GetSourceFilterList', {'sourceName': '主播声音'}))['filters']}
    for name, kind, settings in [('音量补偿', 'gain_filter', {'db': 3.0}), ('峰值保护', 'limiter_filter', {'threshold': -1.0, 'release_time': 60})]:
        if name not in existing:
            await obs.call('CreateSourceFilter', {'sourceName': '主播声音', 'filterName': name, 'filterKind': kind, 'filterSettings': settings})
    devices = await obs.call('GetInputPropertiesListPropertyItems', {'inputName': '主播声音', 'propertyName': 'device_id'})
    print(json.dumps({'scene': scene, 'devices': devices, 'video': await obs.call('GetVideoSettings')}, ensure_ascii=False))


async def verify(obs, args):
    if args.audio is None or args.text is None:
        raise ValueError('verify requires --audio and --text; it replays an existing reply')
    item = await obs.call('GetSceneItemId', {'sceneName': '本地聊天直播', 'sourceName': '主播画面'})
    if (await obs.call('GetSceneItemEnabled', {'sceneName': '本地聊天直播',
            'sceneItemId': item['sceneItemId']}))['sceneItemEnabled'] is not True:
        raise RuntimeError('主播画面已隐藏；请先恢复舞台绘制，再录制验证。')
    if (await obs.call('GetRecordStatus'))['outputActive']:
        raise RuntimeError('An existing recording is active; it has not been stopped')
    if audio_settings().get('enabled'):
        enable_quiet()
        await obs.call('SetInputSettings', {'inputName': '主播声音', 'inputSettings': {'device_id': SINK + '.monitor'}})
        await obs.call('SetInputAudioMonitorType', {'inputName': '主播声音', 'monitorType': 'OBS_MONITORING_TYPE_NONE'})
    # The renderer starts before the original core finishes importing providers.
    # Wait using a read-only local probe, before opening a recording or replaying.
    deadline = time.monotonic() + 10
    while True:
        try:
            ready = requests.get('http://127.0.0.1:8082/get_sys_info', timeout=1)
            ready.raise_for_status()
            if ready.json().get('code') == 200:
                break
        except requests.RequestException:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError('Local core is not ready; no recording or replay was started')
        await asyncio.sleep(.25)
    root = Path(__file__).resolve().parents[1]
    folder = root / '.local/obs'
    settings = requests.get('http://127.0.0.1:12345/Live2D/stage-settings.json', timeout=3).json()
    cast = settings['cast']
    await obs.call('StartRecord')
    rows = []
    start = time.monotonic()
    try:
        requests.get('http://127.0.0.1:5500/interaction', params={'kind': 'comment', 'username': '本地演示观众', 'text': '你好呀，今天聊些什么？'}, timeout=3).raise_for_status()
        requests.get('http://127.0.0.1:5500/thinking', params={'on': 1}, timeout=3).raise_for_status()
        await asyncio.sleep(1)
        requests.get('http://127.0.0.1:5500/thinking', params={'on': 0}, timeout=3).raise_for_status()
        result = requests.post('http://127.0.0.1:8082/send', headers={'X-Dafeiyu-Operator': '1'}, json={'type': 'replay', 'data': {'type': 'replay', 'file_path': str(args.audio.resolve()), 'content': args.text}}, timeout=5).json()
        if result.get('code') != 200:
            raise RuntimeError('Original replay queue rejected audio')
        captured = gift_sent = gift_captured = False
        while time.monotonic() - start < 18:
            elapsed = time.monotonic() - start
            signal = requests.get('http://127.0.0.1:5500/out/songroom/mouth.json', timeout=3)
            signal.raise_for_status()
            mouth = signal.json()
            rows.append({'elapsed': round(elapsed, 2), 'mouth': mouth})
            await obs.call('GetRecordStatus')
            if not captured and elapsed > 3.2 and mouth.get('session_count'):
                await obs.call('SaveSourceScreenshot', {'sourceName': '本地聊天直播', 'imageFormat': 'png', 'imageFilePath': str(folder / f'{cast}-speaking.png')})
                captured = True
            if not gift_sent and elapsed > 12:
                requests.get('http://127.0.0.1:5500/interaction', params={'kind': 'gift', 'username': '本地演示观众', 'text': '小心心（模拟） × 1'}, timeout=3).raise_for_status()
                gift_sent = True
            if gift_sent and not gift_captured and elapsed > 14:
                await obs.call('SaveSourceScreenshot', {'sourceName': '本地聊天直播', 'imageFormat': 'png', 'imageFilePath': str(folder / f'{cast}-gift.png')})
                gift_captured = True
            await asyncio.sleep(.1)
    finally:
        recording = await obs.call('StopRecord')
    result = {'cast': cast, 'recording': recording, 'new_llm_requests': 0, 'new_tts_requests': 0,
              'max_mouth_peak': max(row['mouth'].get('peak', 0) for row in rows),
              'final_mouth': rows[-1]['mouth'], 'obs_audio_peak': obs.audio_peaks.get('主播声音', 0),
              'stream': await obs.call('GetStreamStatus'), 'stats': await obs.call('GetStats'), 'samples': rows}
    if audio_settings().get('enabled'):
        result['audio_route'] = audio_route_status()
    (folder / f'{cast}-verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({key: value for key, value in result.items() if key != 'samples'}, ensure_ascii=False))


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'configure', 'refresh', 'verify', 'record', 'stop', 'screenshot'])
    parser.add_argument('--output', type=Path)
    parser.add_argument('--audio', type=Path)
    parser.add_argument('--text')
    args = parser.parse_args()
    async with OBS() as obs:
        if args.action == 'verify':
            await verify(obs, args)
        elif args.action == 'configure':
            await configure(obs)
        elif args.action == 'status':
            print(json.dumps({'version': await obs.call('GetVersion'), 'video': await obs.call('GetVideoSettings'), 'record': await obs.call('GetRecordStatus'), 'inputs': await obs.call('GetInputList')}, ensure_ascii=False))
        elif args.action == 'refresh':
            await obs.call('SetInputSettings', {'inputName': '主播画面', 'inputSettings': {'url': 'http://127.0.0.1:12345/Live2D/stage-portrait.html?local_refresh=' + uuid.uuid4().hex}})
            print('Browser source refreshed')
        elif args.action == 'record':
            await obs.call('StartRecord')
            print('Local recording started')
        elif args.action == 'stop':
            print(json.dumps(await obs.call('StopRecord'), ensure_ascii=False))
        else:
            if args.output is None:
                parser.error('--output is required for screenshot')
            scene = await obs.call('GetCurrentProgramScene')
            await obs.call('SaveSourceScreenshot', {'sourceName': scene['sceneName'], 'imageFormat': 'png', 'imageFilePath': str(args.output.resolve())})
            print(str(args.output.resolve()))


if __name__ == '__main__':
    asyncio.run(main())
