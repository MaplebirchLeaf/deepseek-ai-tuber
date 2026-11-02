"""Request count zero means unlimited; token and other numeric bounds still apply."""
import json

import pytest

from control_worker.config_service import ConfigService, validate


def test_request_limit_zero_roundtrips_without_changing_other_settings(tmp_path):
    path = tmp_path / 'config.json'
    original = {'database': {'path': 'fixture.db'}, 'chatgpt': {
        'request_limit': 8, 'max_tokens': 4096, 'preset': 'retained persona'},
        'custom_vendor': {'mode': 'retained'}}
    path.write_text(json.dumps(original), encoding='utf-8')
    service = ConfigService(path)
    saved = service.update(service.public()['revision'], {'chatgpt': {'request_limit': 0}})
    expected = {**original, 'chatgpt': {**original['chatgpt'], 'request_limit': 0}}
    assert saved['config'] == expected
    assert ConfigService(path).private() == expected
    assert json.loads(path.read_text(encoding='utf-8')) == expected


@pytest.mark.parametrize('key,value', [
    ('request_limit', -1), ('request_limit', 1001), ('request_limit', True),
    ('max_tokens', 0), ('max_tokens', -1), ('max_tokens', 32769), ('max_tokens', True),
])
def test_token_and_request_limit_invalid_bounds_remain_rejected(key, value):
    with pytest.raises(ValueError):
        validate({'database': {'path': 'fixture.db'}, 'chatgpt': {key: value}})
