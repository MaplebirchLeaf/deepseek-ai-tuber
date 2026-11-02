"""Private configuration stays editable; public content checks are a separate boundary."""
import json

import pytest

from control_worker.config_service import ConfigService, validate


def profile(**extra):
    return {'database': {'path': 'fixture.db'}, **extra}


@pytest.mark.parametrize('section', [None, [], 'PRIVATE_SENTINEL', 123])
def test_content_safety_section_requires_an_object_without_echoing_values(section):
    with pytest.raises(ValueError) as error:
        validate(profile(content_safety=section))
    assert 'content_safety' in str(error.value)
    assert 'PRIVATE_SENTINEL' not in str(error.value)


@pytest.mark.parametrize('key', ['private_terms', 'blocked_terms', 'allowed_terms'])
@pytest.mark.parametrize('terms', [None, 'PRIVATE_SENTINEL', [123], [''], ['  '], ['!!!'], ['\u200b\ufeff'], ['PRIVATE_SENTINEL' * 40], ['word'] * 4097])
def test_term_lists_enforce_type_count_and_length_without_echoing_entries(key, terms):
    with pytest.raises(ValueError) as error:
        validate(profile(content_safety={key: terms}))
    assert f'content_safety.{key}' in str(error.value)
    assert 'PRIVATE_SENTINEL' not in str(error.value)


def test_empty_optional_lists_and_boundary_values_are_valid():
    validate(profile())
    validate(profile(content_safety={}))
    validate(profile(content_safety={'private_terms': [], 'blocked_terms': ['x' * 512],
                                     'allowed_terms': ['word'] * 4096}))


def test_private_policy_can_be_saved_without_applying_public_text_guard(tmp_path):
    path = tmp_path / 'config.json'
    original = profile(openai={'api_key': ['fixture-secret']},
                       chatgpt={'preset': 'retained main preset'},
                       custom_vendor={'nested': ['kept']})
    path.write_text(json.dumps(original), encoding='utf-8')
    service = ConfigService(path)
    snapshot = service.public()
    saved = service.update(snapshot['revision'], {'content_safety': {
        'private_terms': ['DeepSeek-chan', 'PRIVATE_SENTINEL'],
        'blocked_terms': [], 'allowed_terms': ['AI']}})
    restored = json.loads(path.read_text(encoding='utf-8'))
    assert restored['content_safety']['private_terms'] == ['DeepSeek-chan', 'PRIVATE_SENTINEL']
    assert restored['openai'] == original['openai']
    assert restored['chatgpt'] == original['chatgpt']
    assert restored['custom_vendor'] == original['custom_vendor']
    assert saved['config']['openai']['api_key'] == ['__DAFEIYU_KEEP_SECRET__']
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('terms', [['PRIVATE_SENTINEL' * 40], ['!!!'], ['\u200b\ufeff']])
def test_rejected_policy_update_preserves_config_and_avoids_backup_side_effects(tmp_path, terms):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(profile()), encoding='utf-8')
    original = path.read_bytes()
    service = ConfigService(path)
    with pytest.raises(ValueError) as error:
        service.update(service.public()['revision'], {
            'content_safety': {'private_terms': terms}})
    assert 'PRIVATE_SENTINEL' not in str(error.value)
    assert path.read_bytes() == original
    assert not (path.parent / 'backups').exists()
