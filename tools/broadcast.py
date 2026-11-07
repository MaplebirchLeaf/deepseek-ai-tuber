#!/usr/bin/env python3
"""Compose the existing local broadcaster; public start is explicit and single-shot."""
import argparse
import asyncio
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
STATE = HOME / '.local/state/deepseek-ai-tuber/one-click'
CONTROLLER = HOME / '.local/share/deepseek-ai-tuber/companion-controls-owner-20261106/controller.py'
COMPANION = HOME / '.local/share/dafeiyu/wine11-wayland-trial/companion_session.py'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))


class NotReady(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise NotReady(message)


def api(path, data=None, port=8082, timeout=8):
    request = urllib.request.Request(
        f'http://127.0.0.1:{port}{path}',
        data=None if data is None else json.dumps(data, ensure_ascii=False).encode(),
        headers={'Content-Type': 'application/json', 'X-Dafeiyu-Operator': '1'})
    # Loopback must never depend on the current TUN/system HTTP proxy setting.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        value = json.loads(response.read(262145))
    require(isinstance(value, dict), '本机服务响应无效。')
    return value.get('data', value)


def command(arguments, timeout=30):
    result = subprocess.run(arguments, cwd=ROOT, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
    require(result.returncode == 0, '本机启动命令失败；请检查对应程序的私有日志。')


def active(unit):
    return subprocess.run(['systemctl', '--user', 'is-active', '--quiet', unit],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode == 0


def wait_for(check, seconds, message):
    deadline = time.monotonic() + seconds
    while True:
        try:
            value = check()
            if value:
                return value
        except (OSError, RuntimeError, ValueError):
            pass
        require(time.monotonic() < deadline, message)
        time.sleep(.5)  # Readiness polling only: mutations/model requests are never retried.


def load_controls(manifest):
    from tools.companion_events.visible_native import file_hash, private_json
    settings, _ = private_json(manifest)
    require(settings.get('review_approved') is True
            and settings.get('scope') == 'companion_fixed_broadcast_controls'
            and type(settings.get('expires_at')) is int and settings['expires_at'] > time.time(),
            '需要当前有效的已审定控件清单；本脚本不会续期或改变授权。')
    file_hash(CONTROLLER)  # Existing owned controller; never import a path supplied by a viewer.
    spec = importlib.util.spec_from_file_location('owned_broadcast_controls', CONTROLLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Controls(manifest)


def prepare():
    from tools.stream_audio import enable
    from utils.probably_stolen_control import client_request
    enable()  # Existing quiet route, never unmutes physical speakers.
    if not active('deepseek-ai-tuber.service'):
        command(['systemctl', '--user', 'start', 'deepseek-ai-tuber.service'])
    wait_for(lambda: api('/api/health', port=8081), 20, '控制面板未就绪。')
    status = api('/api/status', port=8081)
    if status.get('children', {}).get('core', {}).get('running') is not True:
        api('/api/process', {'action': 'start'}, port=8081, timeout=35)
    wait_for(lambda: api('/runtime/status').get('ready') is True, 30, 'Rust 核心未就绪。')
    if not active('dafeiyu-companion.service'):
        require(COMPANION.is_file(), '缺少本机原伴侣启动器。')
        command(['/usr/bin/python3', str(COMPANION), 'start'])
    try:
        game_ready = client_request('status').get('ready') is True
    except RuntimeError:
        game_ready = False
    if not game_ready and not active('dafeiyu-steam-session.service'):
        # Steam retains the original isolated launch option and the user's saves.
        command(['systemd-run', '--user', '--collect', '--unit=dafeiyu-steam-session',
                 '--property=KillMode=control-group', '--property=UMask=0077',
                 '/usr/bin/steam', '-applaunch', '4348910'])
    if not active('dafeiyu-obs-session.service'):
        command(['systemd-run', '--user', '--collect', '--unit=dafeiyu-obs-session',
                 '--property=KillMode=control-group', '--property=UMask=0077',
                 '/bin/bash', str(ROOT / 'tools/start_obs_local.sh')])
    from tools.companion_local.bridge import run
    wait_for(lambda: asyncio.run(run('status')), 30, 'OBS 未就绪；请检查崩溃提示或原配置。')
    asyncio.run(run('start'))  # Fixed loopback only; does not publish to Douyin.


async def preflight():
    from tools.companion_local.bridge import run
    from tools.stream_audio import status as audio_status
    state = api('/runtime/status')
    require(state.get('ready') is True, 'Rust 核心未就绪。')
    require(not state.get('last_error'), '核心存在错误，请先查看面板。')
    audio = audio_status()
    require(audio.get('physical_outputs_muted') is True and audio.get('virtual_sink_present') is True,
            '静音采集未就绪；电脑实体输出必须静音。')
    bridge = await run('status')
    require(bridge.get('local_picture_output') is True, '本机声画桥未启动；请先运行 --prepare。')
    game = api('/game/status')
    require(game.get('ready') is True and game.get('degraded') is False
            and game.get('simulated') is not True, '原游戏未就绪，未启用自主操作。')
    observed = api('/game/state')
    require(observed.get('status') == 'ok' and observed.get('source') == 'live_process',
            '尚未读到当前游戏状态；请先加载原存档，勿停在菜单。')
    return {'core_ready': True, 'game_live_state': True, 'local_bridge': True,
            'physical_outputs_muted': True, 'mode': state.get('mode')}


async def voices():
    """Two bounded operator turns, on the original memory/model/TTS/playback path."""
    from tools.obs_local import OBS
    require(api('/runtime/status').get('mode') == 'running', '先恢复 AI，再检查语音。')
    results = []
    async with OBS() as obs:
        video = await obs.call('GetVideoSettings')
        require((video.get('baseWidth'), video.get('baseHeight')) == (1920, 1080),
                'OBS 不是既有 1920×1080 场景。')
        for actor in ('main', 'pet'):
            wall, started = time.time(), time.monotonic()
            result = {'actor': actor, 'positive_pcm_samples': 0, 'caption_same_playback': False}
            obs.audio_peaks.clear()
            reply = api('/send', {'type': 'tuning', 'data': {
                'speaker': actor, 'username': '主人',
                'content': '跟大家自然地打个简短招呼，最多一句话。',
                'session_id': 'operator-one-click-preflight'}})
            require(reply.get('accepted') is True, '本机语音预检未被接收，不重试。')
            ended = False
            while time.monotonic() - started < 65:
                mouth = api('/out/songroom/mouth.json', port=5500)
                caption = api('/state', port=5500)
                if (mouth.get('speaker') == actor and mouth.get('updated_at', 0) >= wall
                        and mouth.get('session_count') == 1 and mouth.get('peak', 0) > .01):
                    result['positive_pcm_samples'] += 1
                    result.setdefault('first_pcm_ms', round((time.monotonic()-started)*1000))
                    result['caption_same_playback'] |= bool(mouth.get('playback_id')) and (
                        caption.get('playback_id') == mouth['playback_id'] and caption.get('speaker') == actor)
                if (result['positive_pcm_samples'] >= 2 and mouth.get('speaker') == actor
                        and mouth.get('session_count') == 0):
                    runtime = api('/runtime/status')
                    if not runtime.get('inflight') and not runtime.get('pending'):
                        ended = True
                        break
                await asyncio.sleep(.1)
            result['obs_audio_present'] = max(obs.audio_peaks.values(), default=0) > 0
            require(ended and result['caption_same_playback'] and result['obs_audio_present'],
                    '角色语音、字幕或 OBS 声道未通过；未执行公开开播。')
            results.append(result)
    return results


def ready_for_start():
    # Voice generation can take a while: none of the earlier readiness snapshots
    # is authority to publish after a game, bridge, or physical route has changed.
    asyncio.run(preflight())
    runtime = api('/runtime/status')
    require(runtime.get('ready') is True and runtime.get('mode') == 'running'
            and not runtime.get('last_error'), '语音后核心状态改变，未执行公开开播。')


def go_live(controls, voice_check):
    context = controls._context()  # Original helper validates identity, expiry and unlocked desktop.
    if controls._live(context[0]):
        return {'public_live': True, 'already_live': True, 'start_calls': 0}
    controls.inspect('start_live')  # Resolve the exact original button before any model request.
    require(api('/runtime/status').get('mode') == 'paused', '开播预检需 AI 暂停；不会中断运行中的会话。')
    api('/runtime/control', {'action': 'resume'})
    try:
        actors = voice_check()
        ready_for_start()
        api('/game/control', {'action': 'resume'})
    except BaseException:
        api('/runtime/control', {'action': 'pause'})
        raise
    controls.apply('start_live')  # Exactly once. Delivery alone is not Live proof.
    wait_for(lambda: controls._live(controls._context()[0]), 30,
             '开播按钮已调用，但官方状态未确认；不重试，请核对手机。')
    wait_for(lambda: api('/runtime/status').get('public_source_state') == 'live', 20,
             '官方显示直播，但观众入口未确认 Live；请核对面板，不重复开播。')
    return {'public_live': True, 'already_live': False, 'start_calls': 1, 'actors': actors}


def main(argv=None):
    parser = argparse.ArgumentParser(description='一键准备原主播链路；公开开播必须显式 --go-live。')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare', action='store_true', help='启动本地原程序/游戏/环回，不公开开播')
    mode.add_argument('--go-live', action='store_true', help='准备、双角色真实语音预检、单次官方开播')
    parser.add_argument('--controls-manifest', type=Path, help='当前有效、已审定的本机私有清单')
    args = parser.parse_args(argv)
    if args.go_live and args.controls_manifest is None:
        parser.error('--go-live 需要 --controls-manifest，不能自动续期旧授权')
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    controls = None
    try:
        with (STATE / 'launch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.go_live:
                controls = load_controls(args.controls_manifest.expanduser().absolute())
                if active('dafeiyu-companion.service') and controls._live(controls._context()[0]):
                    print('已经在直播；未重复启动、发声或点击开播。')
                    return 0
            if args.prepare or args.go_live:
                prepare()
            result = asyncio.run(preflight())
            if args.go_live:
                result = go_live(controls, lambda: asyncio.run(voices()))
            receipt = STATE / ('latest-live.json' if args.go_live else 'latest-preflight.json')
            receipt.write_text(json.dumps({'at': time.time(), **result}, ensure_ascii=False, indent=2))
            print('已确认公开直播，AI 持续运行。' if args.go_live else '本地预检通过；未操作公开开播。')
            print(f'本机收据：{receipt}')
            return 0
    except BlockingIOError:
        print('另一份一键启动正在运行；未重复操作。', file=sys.stderr)
    except NotReady as error:
        print(str(error), file=sys.stderr)
    except Exception:
        # HTTP errors, SDK responses and process output may contain credentials.
        print('未完成：请查看本机控制面板与对应私有日志；未自动重试开播或模型请求。', file=sys.stderr)
    finally:
        if controls is not None:
            controls.close()
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
