"""Real Rust /tts errors keep credentials private and urgent control remains responsive."""
import json
import pytest
from rust_host import Host


@pytest.fixture(scope='module')
def core():
    with Host(start_paused=True) as host:
        yield host


def test_paused_operator_preview_never_returns_provider_configuration(core):
    # Mock media has no synthesizer: a truthful failure must not expose SDK data.
    status, result = core.request('/tts', {'content': '合成预览'})
    assert status == 409
    public = json.dumps(result)
    assert 'SYNTHETIC' not in public and 'never-contact' not in public
    assert 'api_key' not in public and 'reasoning_content' not in public
    assert core.status()['model_requests'] == 0


def test_latched_estop_rejects_new_synthesis(core):
    assert core.request('/runtime/control', {'action': 'estop'})[0] == 200
    status, result = core.request('/tts', {'content': '此时不应合成'})
    assert status == 409 and 'SYNTHETIC' not in json.dumps(result)
    assert core.status()['mode'] == 'estopped'
    assert core.status()['model_requests'] == 0
