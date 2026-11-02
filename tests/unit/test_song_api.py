from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from utils.song_api import register_song_api


def test_song_control_is_local_operator_only_and_validates_action():
    calls = []
    service = SimpleNamespace(status=lambda: {'playing': False},
        control=lambda action: calls.append(action) or {},
        request=lambda keyword: calls.append(keyword) or {})
    app = FastAPI()
    register_song_api(app, SimpleNamespace(song_requests=service))
    headers = {'X-Dafeiyu-Operator': '1'}
    with TestClient(app, client=('127.0.0.1', 12345)) as client:
        assert client.post('/music/control', json={'action': 'skip'}).status_code == 403
        assert client.post('/music/control', headers={**headers, 'Origin': 'https://other.test'},
                           json={'action': 'skip'}).status_code == 403
        assert client.post('/music/control', headers=headers, json={'action': 'stop_audio'}).status_code == 422
        assert client.post('/music/control', headers=headers, json={'action': 'request', 'keyword': 'x'*121}).status_code == 422
        assert client.post('/music/control', headers=headers, json={'action': 'skip'}).status_code == 200
        assert client.get('/music/status').json()['data'] == {'playing': False}
    assert calls == ['skip']
    with TestClient(app, client=('192.0.2.10', 12345)) as client:
        assert client.post('/music/control', headers=headers, json={'action': 'skip'}).status_code == 403
