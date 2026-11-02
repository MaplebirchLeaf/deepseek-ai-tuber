"""The demo stays on its own loopback servers and validates local speech."""
import json
from functools import partial
from http.server import ThreadingHTTPServer
import threading
from urllib.request import urlopen

import pytest

from tools import demo_live2d as demo


def test_manifest_resolves_media_and_rejects_invalid_roles(tmp_path):
    audio = tmp_path / 'voice.wav'
    audio.write_bytes(b'local-audio')
    manifest = tmp_path / 'speech.json'
    clips = [{'speaker': role, 'text': f'{role}的本地台词', 'audio': 'voice.wav'}
             for role in ('main', 'pet', 'main')]
    manifest.write_text(json.dumps(clips))
    loaded = demo.load_speech(manifest)
    assert loaded[0]['audio'] == audio
    assert loaded[1]['speaker'] == 'pet'
    clips[1]['speaker'] = 'unknown'
    manifest.write_text(json.dumps(clips))
    with pytest.raises(ValueError):
        demo.load_speech(manifest)


@pytest.mark.parametrize('url', ['https://127.0.0.1:15500', 'http://example.test:15500',
                                 'http://127.0.0.1:5500', 'http://127.0.0.1:15500/private',
                                 'http://user:pass@127.0.0.1:15500'])
def test_demo_rejects_remote_or_original_services(url):
    with pytest.raises(ValueError):
        demo.validate_signal_url(url)


def test_demo_renderer_serves_only_its_own_mouth_signal(tmp_path):
    state = {'peak': .7, 'speaker': 'pet'}
    (tmp_path / 'mouth.json').write_text(json.dumps(state))
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(demo.DemoRenderer, signal_dir=tmp_path))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        base = f'http://127.0.0.1:{server.server_port}'
        with urlopen(base + '/out/songroom/mouth.json') as response:
            assert json.load(response) == state
        with urlopen(base + '/Live2D/stage-settings.json') as response:
            assert json.load(response)['cast'] == 'both'
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
