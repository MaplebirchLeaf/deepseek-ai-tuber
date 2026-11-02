"""PipeWire quiet capture: a null sink for streaming, physical outputs stay muted."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from utils.config_write import write_config

SINK = 'dafeiyu_stream'
STATE = Path.home() / '.config/dafeiyu/audio-route.json'


def run(*args):
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.PIPE).strip()
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f'{args[0]} 执行失败，请检查本机 PipeWire 会话。') from error


def settings():
    return json.loads(STATE.read_text()) if STATE.exists() else {'enabled': False}


def nodes():
    return [(item['id'], item.get('info', {}).get('props', {}))
            for item in json.loads(run('pw-dump'))
            if item.get('info', {}).get('props', {}).get('media.class') == 'Audio/Sink']


def default_name():
    value = run('wpctl', 'inspect', '@DEFAULT_AUDIO_SINK@')
    match = re.search(r'node.name\s*=\s*"([^"]+)"', value)
    if not match:
        raise RuntimeError('无法识别系统默认输出，未更改路由。')
    return match.group(1)


def status():
    sinks = nodes()
    physical = [(number, props) for number, props in sinks if props.get('device.api')
                or props.get('node.name', '').startswith(('alsa_output.', 'bluez_output.'))]
    return {'enabled': bool(settings().get('enabled')), 'default_sink': default_name(),
            'physical_outputs_muted': all('[MUTED]' in run('wpctl', 'get-volume', str(number))
                                          for number, _ in physical),
            'virtual_sink_present': any(props.get('node.name') == SINK for _, props in sinks)}


def enable():
    previous = settings()
    sinks = nodes()
    original = default_name()
    for number, props in sinks:
        if props.get('device.api') or props.get('node.name', '').startswith(('alsa_output.', 'bluez_output.')):
            run('wpctl', 'set-mute', str(number), '1')
    virtual = next(((number, props) for number, props in sinks if props.get('node.name') == SINK), None)
    if virtual is None:
        run('pw-cli', 'create-node', 'adapter', '{ factory.name = support.null-audio-sink '
            'node.name = dafeiyu_stream node.description = "大肥鱼直播专用音频" '
            'media.class = Audio/Sink object.linger = true audio.position = [ FL FR ] }')
        for _ in range(10):
            virtual = next(((number, props) for number, props in nodes() if props.get('node.name') == SINK), None)
            if virtual:
                break
            time.sleep(.1)
    if virtual is None or virtual[1].get('factory.name') != 'support.null-audio-sink':
        raise RuntimeError('直播虚拟声卡未就绪，实体输出保持静音。')
    number = str(virtual[0])
    run('wpctl', 'set-default', number)
    run('wpctl', 'set-volume', number, '1.0')
    run('wpctl', 'set-mute', number, '0')
    fallback = next((props['node.name'] for _, props in sinks if props.get('device.api')), '')
    saved = {'enabled': True, 'previous_sink': original if original != SINK else previous.get('previous_sink') or fallback}
    if saved != previous:
        STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_config(STATE, saved)
    result = status()
    if result['default_sink'] != SINK or not result['physical_outputs_muted']:
        raise RuntimeError('静音采集检查失败，未允许开始声音测试。')
    return result


def restore():
    saved = settings()
    target = next((number for number, props in nodes() if props.get('node.name') == saved.get('previous_sink')), None)
    if target is None:
        raise RuntimeError('原输出设备未连接，请在系统声音设置中选择；当前路由保留。')
    # Restoring the route never unmutes a loudspeaker at night.
    run('wpctl', 'set-mute', str(target), '1')
    run('wpctl', 'set-default', str(target))
    write_config(STATE, {**saved, 'enabled': False})
    return status()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['mode', 'status', 'enable', 'restore'])
    action = parser.parse_args().action
    if action == 'mode':
        print('quiet' if settings().get('enabled') else 'system')
    else:
        print(json.dumps({'status': status, 'enable': enable, 'restore': restore}[action](), ensure_ascii=False))
