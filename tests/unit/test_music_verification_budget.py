"""Request accounting is owned by the real Rust host, replacing the retired SDK verifier."""
from rust_host import Host


def test_global_budget_never_restarts_after_controls_or_retries_a_denied_request():
    with Host(request_limit=2) as host:
        # Every host boot starts paused until the operator explicitly resumes it.
        assert host.request('/runtime/control', {'action': 'resume'})[0] == 200
        payload = {'type': 'chatgpt', 'username': '观众', 'content': '只测试Mock回复'}
        assert host.request('/llm', payload)[0] == 200
        assert host.request('/llm', payload)[0] == 200
        assert host.status()['model_requests'] == 2
        assert host.request('/runtime/control', {'action': 'pause'})[0] == 200
        assert host.request('/runtime/control', {'action': 'resume'})[0] == 200
        status, _ = host.request('/llm', payload)
        assert status == 429
        assert host.status()['model_requests'] == 2
