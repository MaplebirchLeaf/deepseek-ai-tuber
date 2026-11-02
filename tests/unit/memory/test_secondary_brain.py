"""The small character owns its persona/history but shares the original budget."""
from copy import deepcopy

import pytest

from fakes import FakeConfig
from utils.broadcast_guard import BroadcastGuard
from utils.gpt_model import chatgpt as module
from utils.runtime_control import RuntimeControl
from utils.runtime_store import RuntimeStore
from utils.secondary_brain import create_small_brain


@pytest.fixture
def setup(monkeypatch, tmp_path):
    store = RuntimeStore(tmp_path / 'memory.db', tmp_path)
    monkeypatch.setattr(module, 'get_store', lambda: store)
    primary = module.Chatgpt({'api': 'https://mock.invalid/v1', 'api_key': ['FAKE_LOCAL_KEY']}, {
        'preset': '公开主角色人设', 'model': 'mock-model', 'temperature': .7,
        'max_tokens': 8192, 'request_limit': 2, 'character_id': 'main', 'channel': 'live',
        'memory': {'enabled': True, 'persist': True, 'max_turns': 32,
                   'facts': '主角色公开事实', 'quick_replies': {'主问候': '主角色回答'}}})
    primary.runtime_control = RuntimeControl({'min_interval_seconds': 0})
    primary.broadcast_guard = BroadcastGuard({'private_terms': ['FAKE_PRIVATE_SMALL_SENTINEL']})
    config = FakeConfig({'small_character': {'autonomy': {'enabled': True},
        'name': '小鲸鱼', 'preset': '公开小角色人设', 'character_id': 'pet', 'channel': 'live',
        'memory': {'enabled': True, 'persist': True, 'max_turns': 32,
                   'facts': '小角色公开事实', 'quick_replies': {'小问候': '小角色回答'}}}})
    return primary, config, store


@pytest.mark.parametrize('section', [{}, {'autonomy': {'enabled': False}},
                                  {'autonomy': {'enabled': 'true'}}])
def test_secondary_brain_is_opt_in_without_constructing_a_provider(section, monkeypatch):
    from utils import secondary_brain
    monkeypatch.setattr(secondary_brain, 'Chatgpt', lambda *_: pytest.fail('disabled role must not construct adapter'))
    assert create_small_brain(FakeConfig({'small_character': section}), None) is None


def test_provider_sampling_are_inherited_but_role_configuration_is_independent(setup):
    primary, config, _ = setup
    before = deepcopy(primary.data_chatgpt)
    small = create_small_brain(config, primary)
    assert small.data_openai == primary.data_openai and small.data_openai is not primary.data_openai
    for key in ('model', 'temperature', 'max_tokens', 'request_limit'):
        assert small.data_chatgpt[key] == primary.data_chatgpt[key]
    assert small.session_config['msg'][0]['content'].startswith('公开小角色人设')
    assert small.memory['facts'] == '小角色公开事实'
    assert small.memory['quick_replies'] == {'小问候': '小角色回答'}
    assert small.character_id == 'pet' and small.channel == 'live'
    assert small.sessions is not primary.sessions and small.turn_lock is not primary.turn_lock
    assert small.runtime_control is primary.runtime_control
    assert small.broadcast_guard is primary.broadcast_guard
    assert primary.data_chatgpt == before
    assert not hasattr(small, 'game_agent')


def test_main_and_small_persist_and_restore_only_their_own_turns(setup):
    primary, config, store = setup
    small = create_small_brain(config, primary)
    primary.chat_with_gpt = lambda *_: '主角色公开回答'
    small.chat_with_gpt = lambda *_: '小角色公开回答'
    assert primary.get_gpt_resp('同一观众', '主角色问题') == '主角色公开回答'
    assert small.get_gpt_resp('同一观众', '小角色问题') == '小角色公开回答'
    assert store.conversation_history('main', 'live', '同一观众', 32) == [('主角色问题', '主角色公开回答')]
    assert store.conversation_history('pet', 'live', '同一观众', 32) == [('小角色问题', '小角色公开回答')]
    restored = create_small_brain(config, primary).get_chat_session('同一观众')['msg']
    assert restored[-2:] == [{'role': 'user', 'content': '小角色问题'},
                              {'role': 'assistant', 'content': '小角色公开回答'}]
    assert '主角色问题' not in str(restored)


def test_secondary_requests_use_current_primary_budget_instead_of_a_new_allowance(setup):
    primary, config, _ = setup
    small = create_small_brain(config, primary)
    assert primary.reserve_request()
    assert small.reserve_request()
    assert not small.reserve_request()
    assert primary.request_count == 2
    primary.data_chatgpt['request_limit'] = 3
    assert small.reserve_request()
    assert not primary.reserve_request() and primary.request_count == 3


def test_secondary_respects_shared_runtime_and_content_guard_without_calling_model(setup):
    primary, config, store = setup
    small = create_small_brain(config, primary)
    small.chat_with_gpt = lambda *_: pytest.fail('blocked input cannot call any provider')
    assert small.get_gpt_resp('观众', 'FAKE_PRIVATE_SMALL_SENTINEL') is None
    assert small.broadcast_blocked
    assert not small.sessions
    primary.runtime_control.control('pause')
    assert small.get_gpt_resp('观众', '正常问题') is None
    assert not small.reserve_request() and primary.request_count == 0
    assert not store.conversation_history('pet', 'live', '观众', 32)


def test_secondary_rejects_same_role_and_channel_as_main(setup):
    primary, config, _ = setup
    config.config['small_character'].update(character_id='main', channel='live')
    with pytest.raises(ValueError, match='记忆范围'):
        create_small_brain(config, primary)
