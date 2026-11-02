"""Only the session model count is configurable; turn and tool bounds remain."""
import json

import pytest

from utils.game_agent import GameAgent


def agent(**settings):
    result = GameAgent({'enable': True, **settings},
                       lambda *_: {'role': 'assistant', 'content': '正常对话'})
    result.control('resume')
    return result


def test_explicit_zero_allows_more_mock_requests_than_default_limit():
    game = agent(session_model_request_limit=0)
    game.MAX_MODEL_REQUESTS = 2
    for _ in range(7):
        assert game.respond('观众', '你好').text == '正常对话'
    assert game.status()['model_requests'] == 7
    assert game.status()['model_request_limit'] == 0


def test_positive_configured_limit_is_effective_instead_of_default_constant():
    game = agent(session_model_request_limit=2)
    game.MAX_MODEL_REQUESTS = 1
    for _ in range(4):
        game.respond('观众', '你好')
    assert game.status()['model_requests'] == 2
    assert game.status()['model_request_limit'] == 2


def test_missing_setting_uses_instance_default_dynamically():
    game = agent()
    game.MAX_MODEL_REQUESTS = 2
    assert game.status()['model_request_limit'] == 2
    for _ in range(4):
        game.respond('观众', '你好')
    assert game.status()['model_requests'] == 2


@pytest.mark.parametrize('value', [None, True, False, -1, 1.5, '0', {}, []])
def test_invalid_session_request_limit_is_rejected(value):
    with pytest.raises(ValueError, match='请求上限'):
        agent(session_model_request_limit=value)


def test_unlimited_session_retains_model_round_and_tool_limits():
    game = agent(session_model_request_limit=0)
    game.MAX_MODEL_REQUESTS = 1
    calls = []
    def complete(*_):
        calls.append(1)
        return {'role': 'assistant', 'tool_calls': [{'id': f'observe-{len(calls)}', 'type': 'function',
            'function': {'name': 'game_observe', 'arguments': json.dumps({})}}]}
    game.complete = complete
    game.respond('观众', '观察一下')
    assert len(calls) == game.MAX_MODEL_ROUNDS
    assert sum(event['event'] == 'tool_result' for event in game.status()['events']) == game.MAX_TOOL_CALLS
    assert game.status()['model_requests'] == game.MAX_MODEL_ROUNDS
