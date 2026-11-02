"""Real Rust HTTP gates replace the retired Python route-AST tests; no paid provider."""
import json
import pytest
from rust_host import Host


@pytest.fixture(scope='module')
def core():
    with Host() as host:
        yield host


PAYLOADS = [
    ('/send', {'type': 'comment', 'data': {'username': '观众', 'content': '你好'}}),
    ('/llm', {'type': 'chatgpt', 'username': '观众', 'content': '你好'}),
    ('/tts', {'content': '你好'}),
]


@pytest.mark.parametrize('path,payload', PAYLOADS)
@pytest.mark.parametrize('origin', ['https://evil.test', 'null', 'http://127.0.0.1:9999'])
def test_unconfigured_origins_are_rejected_before_provider_or_media(core, path, payload, origin):
    before = core.status()['model_requests']
    status, result = core.request(path, payload, origin=origin)
    assert status == 403
    assert core.status()['model_requests'] == before
    assert 'SYNTHETIC' not in json.dumps(result)


@pytest.mark.parametrize('path,payload', PAYLOADS)
@pytest.mark.parametrize('forbidden', ['PRIVATE_SENTINEL', 'DeepSeek-chan', 'sk-fixture-only-123456789012'])
def test_content_gate_precedes_every_public_entry(core, path, payload, forbidden):
    payload = json.loads(json.dumps(payload))
    data = payload.get('data', payload)
    data['content'] = forbidden
    before = core.status()['model_requests']
    status, result = core.request(path, payload)
    assert status == 422
    assert forbidden not in json.dumps(result)
    assert core.status()['model_requests'] == before


@pytest.mark.parametrize('path,payload', PAYLOADS[:2])
def test_private_display_names_are_not_logged_or_sent_to_models(core, path, payload):
    payload = json.loads(json.dumps(payload))
    payload.get('data', payload)['username'] = 'PRIVATE_SENTINEL'
    before = core.status()['model_requests']
    status, result = core.request(path, payload)
    assert status == 422 and 'PRIVATE_SENTINEL' not in json.dumps(result)
    assert core.status()['model_requests'] == before


@pytest.mark.parametrize('kind', ['replay', 'reread', 'reread_top_priority', 'tuning', 'gift', 'entrance'])
def test_other_event_types_cannot_bypass_content_gate(core, kind):
    before = core.status()['model_requests']
    status, result = core.request('/send', {'type': kind, 'data': {'username': '观众', 'content': 'PRIVATE_SENTINEL'}})
    assert status == 422 and 'PRIVATE_SENTINEL' not in json.dumps(result)
    assert core.status()['model_requests'] == before
