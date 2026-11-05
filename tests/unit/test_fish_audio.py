"""No network: validate the existing Fish adapter's request and failure boundaries."""
import json
import io
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
import uuid

import pytest
from utils.audio_handle import my_tts


@pytest.fixture
def fish(tmp_path, monkeypatch):
    monkeypatch.delenv('FISH_API_KEY', raising=False)
    errors = []
    monkeypatch.setattr(my_tts, 'logger', SimpleNamespace(error=lambda *args: errors.append(args), info=lambda *args: None))
    engine = object.__new__(my_tts.MY_TTS)
    engine.audio_out_path = str(tmp_path)
    engine.common = SimpleNamespace(get_bj_time=lambda _: 'local',
        get_new_audio_path=lambda folder, name: str(Path(folder) / name))
    return engine, errors


@pytest.mark.parametrize('model', ['', None, 's2.1-pro', 's2.1-pro-fre', 'S2.1-PRO-FREE'])
def test_unknown_or_paid_models_never_reach_the_api(fish, monkeypatch, model):
    def forbidden(*args, **kwargs):
        pytest.fail('A rejected model must not open a connection')
    monkeypatch.setattr('urllib.request.urlopen', forbidden)
    assert fish[0].fish_audio_api({'api_key': 'FAKE_FISH_KEY', 'model': model, 'content': '测试'}) is None


def test_default_free_model_uses_original_reference_and_returns_audio(fish, monkeypatch):
    seen = []
    def request(req, **kwargs):
        seen.append(req)
        return io.BytesIO(b'ID3-local-test')
    monkeypatch.setattr('urllib.request.urlopen', request)
    result = fish[0].fish_audio_api({'api_key': 'FAKE_FISH_KEY', 'content': '测试',
        'reference_id': 'fe50cdf3040449298470d58ff0991e1d', 'speed': 1.0})
    assert Path(result).read_bytes() == b'ID3-local-test'
    assert seen[0].get_header('Model') == 's2.1-pro-free'
    body = json.loads(seen[0].data)
    assert body['reference_id'] == 'fe50cdf3040449298470d58ff0991e1d'
    assert body['prosody']['speed'] == 1


@pytest.mark.parametrize('latency', ['normal', 'balanced', 'low'])
def test_latency_mode_is_forwarded_without_changing_voice_or_bitrate(fish, monkeypatch, latency):
    requests = []
    def request(req, **kwargs):
        requests.append(req)
        return io.BytesIO(b'ID3-local-test')
    monkeypatch.setattr('urllib.request.urlopen', request)
    path = fish[0].fish_audio_api({'api_key':'FAKE_FISH_KEY','content':'测试',
        'reference_id':'original-voice','latency':latency})
    assert Path(path).read_bytes() == b'ID3-local-test'
    body = json.loads(requests[0].data)
    assert body['latency'] == latency and body['reference_id'] == 'original-voice'
    assert body['format'] == 'mp3' and body['mp3_bitrate'] == 192
    assert requests[0].get_header('Model') == 's2.1-pro-free'
    assert fish[0].last_fish_timing['bytes'] == 14
    assert set(fish[0].last_fish_timing) == {'latency','headers_ms','first_byte_ms','complete_ms','bytes'}


@pytest.mark.parametrize('latency', [None, '', 'fast', 'LOW', True, {'latency':'low'}])
def test_invalid_latency_fails_before_sending_or_reusing_old_timing(fish, monkeypatch, latency):
    fish[0].last_fish_timing = {'old':True}
    monkeypatch.setattr('urllib.request.urlopen', lambda *_args,**_kwargs: pytest.fail('invalid mode must not send'))
    assert fish[0].fish_audio_api({'api_key':'FAKE_FISH_KEY','content':'测试','latency':latency}) is None
    assert fish[0].last_fish_timing is None


@pytest.mark.parametrize('error', [HTTPError('https://api.fish.audio/v1/tts', 401, 'FAKE_FISH_KEY', {}, None),
                                 RuntimeError('FAKE_FISH_KEY')])
def test_errors_never_log_server_echoed_credentials(fish, monkeypatch, error):
    def failed(*args, **kwargs):
        raise error
    monkeypatch.setattr('urllib.request.urlopen', failed)
    assert fish[0].fish_audio_api({'api_key': 'FAKE_FISH_KEY', 'content': '测试'}) is None
    assert 'FAKE_FISH_KEY' not in repr(fish[1])
    assert fish[1]


def test_repeated_synthesis_and_new_instances_preserve_existing_audio(fish, monkeypatch):
    first = fish[0]
    second = object.__new__(my_tts.MY_TTS)
    second.audio_out_path, second.common = first.audio_out_path, first.common
    old = Path(first.audio_out_path) / 'fish_audio_local.mp3'
    old.write_bytes(b'previous audition')
    clips = [b'first reply', b'second reply', b'new instance reply']
    responses = iter(clips)
    monkeypatch.setattr('urllib.request.urlopen', lambda *a, **k: io.BytesIO(next(responses)))
    paths = [engine.fish_audio_api({'api_key': 'FAKE_FISH_KEY', 'content': '测试'})
             for engine in (first, first, second)]
    assert len(set(paths)) == 3
    assert [Path(path).read_bytes() for path in paths] == clips
    assert old.read_bytes() == b'previous audition'


def test_uuid_collision_cannot_truncate_existing_audio(fish, monkeypatch):
    monkeypatch.setattr(uuid, 'uuid4', lambda: SimpleNamespace(hex='same-id'))
    old = Path(fish[0].audio_out_path) / 'fish_audio_same-id.mp3'
    old.write_bytes(b'previous audition')
    monkeypatch.setattr('urllib.request.urlopen', lambda *a, **k: io.BytesIO(b'new reply'))
    assert fish[0].fish_audio_api({'api_key': 'FAKE_FISH_KEY', 'content': '测试'}) is None
    assert old.read_bytes() == b'previous audition'
