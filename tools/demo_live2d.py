"""Isolated two-actor rehearsal using the existing renderer, signals and player.

Serve: python tools/demo_live2d.py --serve
Play:  python tools/demo_live2d.py --play --speech-json .local/live2d-demo/speech.json
No LLM/TTS requests are made; audio must already exist locally.
"""
import argparse
from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

from tools import caption_printer
from tools.serve_linux_live2d import RendererHandler

DEFAULT_SIGNAL_DIR = ROOT / '.local/live2d-demo'


def emit(phase, **details):
    print(json.dumps({'phase': phase, 'at': time.time(), **details}, ensure_ascii=False), flush=True)


def json_response(handler, payload):
    raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    handler.send_response(200)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


class DemoRenderer(RendererHandler):
    def __init__(self, *args, signal_dir=DEFAULT_SIGNAL_DIR, **kwargs):
        self.signal_dir = Path(signal_dir)
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/out/songroom/mouth.json':
            mouth = self.signal_dir / 'mouth.json'
            data = json.loads(mouth.read_text()) if mouth.is_file() else {'peak': 0, 'session_count': 0}
            json_response(self, data)
        elif path == '/Live2D/stage-settings.json':
            json_response(self, {'cast': 'both', 'reactions': True,
                                 'announcement': '双角色本地演示 · 未连接直播平台'})
        else:
            super().do_GET()

    def log_message(self, *args):
        pass


class DemoSignal(caption_printer.Handler):
    def do_GET(self):
        if urlsplit(self.path).path == '/health':
            json_response(self, {'service': 'local-caption-printer', 'demo': True,
                                 'renderer_port': self.server.renderer_port})
        else:
            super().do_GET()


def validate_signal_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost')
            or parsed.username or parsed.password or parsed.path not in ('', '/')
            or parsed.query or parsed.fragment or not parsed.port
            or parsed.port in (5500, 8081, 8082, 12345)):
        raise ValueError('演示只连接独立回环端口，不能连接原后台或舞台服务')
    return url.rstrip('/')


def request(base, path, **query):
    url = base + path + ('?' + urlencode(query) if query else '')
    with urlopen(url, timeout=3) as response:
        return json.load(response)


def load_speech(path):
    path = Path(path).resolve()
    clips = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(clips, list) or not 3 <= len(clips) <= 8:
        raise ValueError('speech-json 需要 3 至 8 句本地音频台词')
    result = []
    for clip in clips:
        if (not isinstance(clip, dict) or clip.get('speaker') not in ('main', 'pet')
                or not isinstance(clip.get('text'), str) or not clip['text'].strip()
                or not isinstance(clip.get('audio'), str)):
            raise ValueError('每句需要 speaker(main/pet)、text 和 audio')
        audio = (path.parent / clip['audio']).resolve()
        if not audio.is_file():
            raise ValueError(f'本地音频不存在：{audio.name}')
        result.append({'speaker': clip['speaker'], 'text': clip['text'][:1000], 'audio': audio})
    if {clip['speaker'] for clip in result} != {'main', 'pet'}:
        raise ValueError('双角色演示必须包含两位角色的台词')
    return result


def silence(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    value = {'updated_at': time.time(), 'peak': 0, 'source_pid': os.getpid(),
             'session_count': 0, 'speaker': 'main', 'source': 'isolated-demo'}
    temporary = directory / f'mouth.{os.getpid()}.tmp'
    temporary.write_text(json.dumps(value))
    temporary.replace(directory / 'mouth.json')


def serve(renderer_port, signal_port, directory):
    if renderer_port in (12345, 8081, 8082, 5500) or signal_port in (12345, 8081, 8082, 5500):
        raise ValueError('请使用独立演示端口')
    renderer = ThreadingHTTPServer(('127.0.0.1', renderer_port), partial(DemoRenderer, signal_dir=directory))
    try:
        signals = ThreadingHTTPServer(('127.0.0.1', signal_port), DemoSignal)
    except OSError:
        renderer.server_close()
        raise
    caption_printer.OUT = Path(directory)
    caption_printer.get_store = lambda: None
    signals.renderer_port = renderer_port
    silence(directory)
    worker = threading.Thread(target=signals.serve_forever, daemon=True)
    worker.start()
    emit('ready', url=f'http://127.0.0.1:{renderer_port}/Live2D/stage-landscape.html?stage_port={signal_port}')
    try:
        renderer.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        renderer.server_close()
        signals.shutdown()
        signals.server_close()
        worker.join(timeout=2)
        silence(directory)


def play(base, clips, directory, minimum_duration=40):
    base = validate_signal_url(base)
    health = request(base, '/health')
    if health.get('demo') is not True or health.get('service') != 'local-caption-printer':
        raise ValueError('目标不是隔离演示服务，未发送舞台事件')
    renderer_port = health.get('renderer_port')
    if type(renderer_port) is not int or not 1024 <= renderer_port <= 65535:
        raise ValueError('演示画面端口无效')
    renderer_url = validate_signal_url(f'http://127.0.0.1:{renderer_port}')
    # This process uses the same playback adapter, with its meter redirected below.
    os.environ['LUNA_LINUX_LIPSYNC'] = '0'
    from utils.audio_handle.playback_stream import PlaybackStream
    from utils.audio_handle.linux_lipsync import PlaybackMeter
    stream = PlaybackStream(0)
    meter = None
    started = time.monotonic()
    completed = False

    def effect(name, actor='both'):
        return request(base, '/effect', name=name, actor=actor)

    def phase(name, **details):
        emit(name, **details)

    try:
        phase('welcome')
        request(base, '/interaction', kind='entrance', username='本地测试观众')
        effect('live2d:performance:welcome')
        time.sleep(3)
        for index, clip in enumerate(clips):
            actor = clip['speaker']
            if index:
                phase('thinking', speaker=actor)
                request(base, '/thinking', on=1, actor=actor)
                time.sleep(2)
                request(base, '/thinking', on=0, actor=actor)
            phase('speaking', speaker=actor, text=clip['text'], audio=clip['audio'].name)
            request(base, '/send_message', content=clip['text'], speaker=actor)
            stream.set_speaker(actor)
            stream.load(str(clip['audio']))
            stream.play()
            if not stream.get_busy():
                raise RuntimeError('音频通道未开始播放')
            meter = PlaybackMeter(stream._channel.get_sound(), stream._channel,
                                  Path(directory) / 'mouth.json', speaker=actor)
            meter.start()
            while stream.get_busy():
                time.sleep(.05)
            meter.close()
            meter = None
            phase('listening', actor='pet' if actor == 'main' else 'main')
            time.sleep(1)
        # Resolve the declared action name rather than assuming an English/Chinese alias.
        profile = request(renderer_url, '/Live2D/live2d-model/DSWhale/DSWhale.model3.json')
        selfie = next(entry['name'] for entry in profile['LocalControls']['motions'] if entry['group'] == 'Selfie')
        phase('pet_motion', motion=selfie)
        effect('live2d:motion:' + selfie, actor='pet')
        time.sleep(6)
        phase('confused', speaker='main')
        effect('live2d:performance:confused', actor='main')
        time.sleep(3)
        phase('happy', speaker='pet')
        effect('live2d:performance:happy', actor='pet')
        time.sleep(3)
        phase('idle')
        effect('live2d:reset')
        time.sleep(max(3, minimum_duration - (time.monotonic() - started)))
        completed = True
    finally:
        if meter is not None:
            meter.close()
        stream.quit()
        silence(directory)
        try:
            request(base, '/thinking', on=0, actor='main')
            effect('live2d:reset')
        except (OSError, ValueError) as error:
            phase('cleanup_warning', error=type(error).__name__)
        finally:
            phase('finished', completed=completed, elapsed=round(time.monotonic() - started, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--serve', action='store_true')
    action.add_argument('--play', action='store_true')
    parser.add_argument('--renderer-port', type=int, default=12346)
    parser.add_argument('--signal-port', type=int, default=15500)
    parser.add_argument('--signal-dir', type=Path, default=DEFAULT_SIGNAL_DIR)
    parser.add_argument('--speech-json', type=Path)
    parser.add_argument('--audio-main', type=Path)
    parser.add_argument('--audio-pet', type=Path)
    args = parser.parse_args()
    if args.serve:
        serve(args.renderer_port, args.signal_port, args.signal_dir)
    else:
        if args.speech_json:
            clips = load_speech(args.speech_json)
        elif args.audio_main and args.audio_pet and args.audio_main.is_file() and args.audio_pet.is_file():
            clips = [{'speaker': actor, 'text': f'{label}缓存语音片段演示（未标注台词）', 'audio': audio.resolve()}
                     for actor, label, audio in [('main', '大肥鱼', args.audio_main), ('pet', '小肥鱼', args.audio_pet)]]
        else:
            parser.error('--play 需要 --speech-json 或两条已存在的 --audio-main/--audio-pet')
        play(f'http://127.0.0.1:{args.signal_port}', clips, args.signal_dir)


if __name__ == '__main__':
    main()
