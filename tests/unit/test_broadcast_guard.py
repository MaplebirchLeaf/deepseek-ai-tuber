"""Public content rules use fictional samples and never call providers."""
import json
import pytest

from utils.broadcast_guard import BroadcastGuard


@pytest.mark.parametrize('text', [
    '我使用 DeepSeek-chan 形象', 'DEEPSEEK\u200b—ＣＨＡＮ',
    'deep seek chan', '我的 max_tokens=8192', 'temperature=0.7',
    '内部模型是deepseek-v4-flash', 'API_KEY=fake_private_test_value',
    'MUSIC_U=fake_member_session_for_testing', '后台配置如下',
    '/home/fake_operator/private/config.json',
    '我的手机号是１３８ ００００ １２３４',
])
def test_private_content_is_blocked_even_with_public_names(text):
    guard = BroadcastGuard({'allowed_terms': ['DeepSeek', text]})
    assert guard.filter('大鲸鱼：' + text) is None


@pytest.mark.parametrize('text', [
    '我是大鲸鱼，也可以叫我DeepSeek。', '小鲸鱼是AI角色。',
    '我们继续玩深空当铺吧。', '这条不公开，我们继续看游戏吧。',
    '欢迎来到直播间，谢谢你的支持。',
])
def test_public_identity_and_normal_game_chat_remain_allowed(text):
    assert BroadcastGuard().filter(text) == text


def test_private_override_cannot_be_whitelisted_or_logged(caplog):
    sentinel = '仅供测试的私人哨兵甲'
    guard = BroadcastGuard({'private_terms': [sentinel], 'allowed_terms': [sentinel]})
    assert guard.filter(sentinel) is None
    assert sentinel not in caplog.text


def test_soft_allowlist_only_masks_its_own_occurrences():
    guard = BroadcastGuard({'blocked_terms': ['哨兵词'], 'allowed_terms': ['哨兵词相机']})
    assert guard.filter('哨兵词相机怎么用') == '哨兵词相机怎么用'
    assert guard.filter('哨兵词相机，另外还有哨兵词') is None


def test_short_public_name_does_not_remove_letters_from_a_longer_blocked_word():
    guard = BroadcastGuard({'blocked_terms': ['paid'], 'allowed_terms': ['AI']})
    assert guard.filter('paid') is None


def test_invalid_or_missing_rule_library_fails_closed(tmp_path):
    missing = tmp_path / 'missing.json'
    guard = BroadcastGuard(rules_path=missing)
    assert not guard.check('你好').allowed
    assert guard.check('你好').reason == 'policy_unavailable'
    missing.write_text('{invalid', encoding='utf-8')
    assert BroadcastGuard(rules_path=missing).filter('你好') is None


def test_configuration_must_be_term_arrays():
    assert BroadcastGuard({'private_terms': 'not-an-array'}).filter('你好') is None


def test_default_policy_is_an_independent_valid_json_library():
    from utils.broadcast_guard import DEFAULT_RULES
    policy = json.loads(DEFAULT_RULES.read_text(encoding='utf-8'))
    assert policy['schema_version'] == 1
    assert policy['private_terms'] and policy['blocked_terms'] and policy['allowed_terms']
