"""Send the existing OBS scene to the companion over loopback; never start a live stream."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.obs_local import OBS
from tools.stream_audio import status as audio_status

PROFILE = '伴侣本地采集'
URL = 'udp://127.0.0.1:17532?pkt_size=1316&bitrate=12000000&burst_bits=673792'


async def run(action):
    async with OBS() as obs:
        profile = (await obs.call('GetProfileList'))['currentProfileName']
        live = (await obs.call('GetStreamStatus'))['outputActive']
        recording = (await obs.call('GetRecordStatus'))['outputActive']
        route = audio_status()
        if action != 'status':
            if profile != PROFILE or live:
                raise RuntimeError('请选择 OBS 的「伴侣本地采集」配置，并保持未开播。')
            actual = await obs.call('GetProfileParameter', {
                'parameterCategory': 'AdvOut', 'parameterName': 'FFURL'})
            if actual['parameterValue'] != URL:
                raise RuntimeError('本地输出地址与已验证的匀速环回配置不符，未修改输出。')
            if action == 'start' and not route['physical_outputs_muted']:
                raise RuntimeError('实体扬声器尚未静音，未启动本地输出。')
            if action == 'start' and not recording:
                await obs.call('StartRecord')
            elif action == 'stop' and recording:
                await obs.call('StopRecord')
            expected = action == 'start'
            for _ in range(30):
                recording = (await obs.call('GetRecordStatus'))['outputActive']
                if recording == expected:
                    break
                await asyncio.sleep(.1)
            if recording != expected:
                raise RuntimeError('OBS 本地输出状态未完成切换。')
        return {'profile': profile, 'local_picture_output': recording,
                'public_stream_active': live, 'physical_outputs_muted': route['physical_outputs_muted']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'start', 'stop'], default='status', nargs='?')
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.action)), ensure_ascii=False))
    except (OSError, RuntimeError, asyncio.TimeoutError) as error:
        parser.exit(1, str(error) + '\n')
