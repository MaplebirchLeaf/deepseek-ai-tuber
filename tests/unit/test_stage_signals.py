"""Actor routing over the existing local stage signal service."""
from collections import deque
from http.server import ThreadingHTTPServer
import json
import threading
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest

from tools import caption_printer as stage


@pytest.fixture
def signals(monkeypatch, tmp_path):
    monkeypatch.setattr(stage, 'OUT', tmp_path)
    monkeypatch.setattr(stage, 'STATE', {'id': 0, 'text': '', 'at': 0})
    monkeypatch.setattr(stage, 'THINKING', {'on': False, 'at': 0})
    monkeypatch.setattr(stage, 'EFFECT', {'name': '', 'seq': 0, 'at': 0})
    monkeypatch.setattr(stage, 'INTERACTIONS', deque(maxlen=12))
    monkeypatch.setattr(stage, 'emit', lambda event: None)
    server = ThreadingHTTPServer(('127.0.0.1', 0), stage.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get(path, **params):
        with urlopen(f'http://127.0.0.1:{server.server_port}{path}?{urlencode(params)}', timeout=2) as response:
            return json.load(response)

    yield get
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_actor_signals_keep_legacy_defaults_and_route_pet(signals, tmp_path):
    signals('/send_message', content='大肥鱼先说')
    signals('/thinking', on=1)
    signals('/effect', name='clap')
    first = signals('/state')
    assert (first['speaker'], first['thinking_actor'], first['effect_actor']) == ('main', 'main', 'both')
    long_name = 'live2d:expression:' + '眼镜开关' * 8
    signals('/send_message', content='小肥鱼来回答', speaker='pet')
    signals('/thinking', on=1, actor='pet')
    signals('/effect', name=long_name, actor='pet')
    second = signals('/state')
    assert second['speaker'] == second['thinking_actor'] == second['effect_actor'] == 'pet'
    assert second['effect'] == long_name
    assert second['effect_seq'] == first['effect_seq'] + 1
    assert second['at'] >= first['at'] and second['effect_at'] >= first['effect_at']
    assert json.loads((tmp_path / 'caption-last.json').read_text())['speaker'] == 'pet'


@pytest.mark.parametrize('path,params', [
    ('/send_message', {'speaker': 'both', 'content': 'bad'}),
    ('/thinking', {'actor': 'unknown', 'on': 1}),
    ('/effect', {'actor': 'unknown', 'name': 'clap'}),
])
def test_invalid_actor_rejected_without_mutation(signals, path, params):
    before = signals('/state')
    with pytest.raises(HTTPError) as error:
        signals(path, **params)
    assert error.value.code == 400
    after = signals('/state')
    for key in ('id', 'text', 'at', 'speaker', 'thinking', 'thinking_actor', 'effect_seq', 'effect_actor'):
        assert after[key] == before[key]
