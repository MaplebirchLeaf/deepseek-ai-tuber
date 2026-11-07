"""Protected backup credentials stay independent through save/redact/reload."""
import json

import pytest

from control_worker.config_service import ConfigService, KEEP_SECRET, validate


@pytest.mark.parametrize('patch', [
    None, [], {'mode': 'retry_forever'}, {'mode': True},
    {'api': 'https://key@example.test/v1'}, {'api': 'http://example.test'},
    {'api': 'https://example.test/?key=secret'}, {'api': 'https://example.test/#secret'},
    {'api': 'not-a-url'}, {'model': ''}, {'model': ['model']},
    {'api_key': ['fixture-key']}, {'api_key': 123}, {'api_key': 'key\nsecret'},
    {'api': 'https://exam\x00ple.test'}, {'model': 'model\nvalue'},
    {'model': 'm' * 161}, {'api_key': 'k' * 8193}, {'unknown': True},
])
def test_invalid_failover_never_replaces_a_saved_profile(tmp_path, patch):
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps({'database': {'path': 'fixture.db'}}))
    service = ConfigService(path)
    previous = path.read_bytes()
    with pytest.raises(ValueError):
        service.update(service.public()['revision'], {'llm_failover': patch})
    assert path.read_bytes() == previous


def test_failover_key_roundtrip_preserves_primary_roles_and_hidden_key(tmp_path):
    path = tmp_path / 'profile.json'
    original = {'database': {'path': 'fixture.db'},
                'openai': {'api': 'https://relay.example.test/v1', 'api_key': ['primary-fixture']},
                'chatgpt': {'preset': 'main-persona'}, 'small_character': {'preset': 'pet-persona'}}
    path.write_text(json.dumps(original))
    service = ConfigService(path)
    saved = service.update(service.public()['revision'], {'llm_failover': {
        'mode': 'auto', 'api': 'https://api.deepseek.com',
        'model': 'deepseek-flash', 'api_key': 'backup-fixture'}})
    assert saved['config']['llm_failover']['api_key'] == KEEP_SECRET
    assert 'backup-fixture' not in json.dumps(saved)
    assert 'primary-fixture' not in json.dumps(saved)
    saved['config']['llm_failover']['mode'] = 'backup'
    service.update(saved['revision'], saved['config'])
    actual = ConfigService(path).private()
    assert actual['llm_failover']['api_key'] == 'backup-fixture'
    assert actual['llm_failover']['mode'] == 'backup'
    for key, value in original.items():
        assert actual[key] == value


def test_absent_failover_and_explicit_off_keep_legacy_profiles_valid():
    validate({'database': {'path': 'fixture.db'}})
    validate({'database': {'path': 'fixture.db'}, 'llm_failover': {'mode': 'off'}})
