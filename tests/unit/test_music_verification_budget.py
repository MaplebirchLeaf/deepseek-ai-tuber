import pytest

from tools.verify_music_agent import MeteredCompletion


def test_verification_never_exceeds_two_transport_attempts_or_saves_reasoning():
    count = []
    def complete(*args):
        count.append(1)
        return {'role': 'assistant', 'reasoning_content': 'private', 'content': '已提交',
                'tool_calls': [{'function': {'name': 'music_skip'}}]}
    receipt = {'model_calls': []}
    run = MeteredCompletion(complete, receipt, lambda: None)
    run([], [])
    run([], [])
    with pytest.raises(RuntimeError):
        run([], [])
    assert len(count) == 2
    assert 'private' not in repr(receipt)


def test_timeout_consumes_an_attempt_without_retry():
    count = []
    def complete(*args):
        count.append(1)
        raise TimeoutError('do not persist raw exception or credentials')
    receipt = {'model_calls': []}
    run = MeteredCompletion(complete, receipt, lambda: None)
    with pytest.raises(TimeoutError):
        run([], [])
    assert len(count) == 1
    assert receipt['model_calls'][0]['error_type'] == 'TimeoutError'
    assert 'credentials' not in repr(receipt)
