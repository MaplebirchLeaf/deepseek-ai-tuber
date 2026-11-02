"""Control worker tests use synthetic data and never call a provider or host tool."""
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from utils.runtime_store import RuntimeStore

TOKEN = 'test-worker-token-that-is-not-a-real-credential'
SECRET = 'private-fixture-value-must-not-be-returned'


@pytest.fixture
def worker(tmp_path):
    from control_worker.app import create_app
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    store.save_turn('main-custom', 'offline:test', 'owner', 'old question', 'old answer')
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'database': {'path': store.db_file}, 'runtime_storage': {'enabled': True},
        'openai': {'api': 'https://api.example.test/v1', 'api_key': [SECRET]},
        'chatgpt': {'preset': 'main persona', 'character_id': 'main-custom', 'channel': 'offline:test',
                    'memory': {'enabled': True, 'persist': True, 'max_turns': 12, 'facts': 'important fact'}},
        'small_character': {'name': 'little fish', 'preset': 'pet persona', 'memory': {'persist': True}},
        'custom': {'keep': [1, 2, 3], 'nested': {'password': SECRET}},
        'stage': {'cast': 'both', 'announcement': 'hello', 'reactions': True}}), encoding='utf-8')
    app = create_app(config, TOKEN, root=tmp_path, state_dir=tmp_path / 'private-state')
    client = TestClient(app, headers={'X-Dafeiyu-Worker-Token': TOKEN})
    return client, config, store, app


def test_all_routes_require_worker_token(worker):
    _, _, _, app = worker
    client = TestClient(app)
    for method, path in [('GET', '/api/health'), ('GET', '/api/config'), ('POST', '/callback')]:
        response = client.request(method, path, json={} if method == 'POST' else None)
        assert response.status_code == 403
        assert TOKEN not in response.text


def test_config_masks_preserves_unknown_fields_and_detects_conflicts(worker):
    client, path, store, _ = worker
    source = path.read_bytes()
    original_history = store.fetch_all('SELECT * FROM conversation_turns')
    first = client.get('/api/config').json()['data']
    assert SECRET not in json.dumps(first)
    assert first['config']['openai']['api_key'] == ['__DAFEIYU_KEEP_SECRET__']
    first['config']['chatgpt']['preset'] = 'updated persona'
    saved = client.put('/api/config', json=first)
    assert saved.status_code == 200
    assert SECRET not in saved.text
    data = json.loads(path.read_text())
    assert data['openai']['api_key'] == [SECRET]
    assert data['custom'] == {'keep': [1, 2, 3], 'nested': {'password': SECRET}}
    assert data['chatgpt']['character_id'] == 'main-custom'
    assert data['chatgpt']['channel'] == 'offline:test'
    assert data['chatgpt']['preset'] == 'updated persona'
    backups = list((path.parent / 'backups').glob('*.json'))
    assert len(backups) == 1 and backups[0].read_bytes() == source
    snapshot = path.read_bytes()
    assert client.put('/api/config', json=first).status_code == 409
    assert path.read_bytes() == snapshot
    assert store.fetch_all('SELECT * FROM conversation_turns') == original_history


def test_config_rejects_invalid_memory_without_replacing_file(worker):
    client, path, _, _ = worker
    body = client.get('/api/config').json()['data']
    body['config']['chatgpt']['memory']['max_turns'] = 0
    old = path.read_bytes()
    assert client.put('/api/config', json=body).status_code == 400
    assert path.read_bytes() == old


def test_callback_and_records_reuse_database_and_do_not_expose_current_credentials(worker):
    client, _, store, _ = worker
    payload = {'type': 'llm', 'data': {'content_type': 'question', 'username': 'owner',
        'type': '弹幕信息', 'content': 'hello ' + SECRET, 'timestamp': '2026-11-01 20:00'}}
    assert client.post('/callback', json=payload).status_code == 200
    rows = store.history('chat')
    assert len(rows) == 1 and rows[0]['name'] == 'owner'
    response = client.get('/api/records?kind=chat&limit=20')
    assert response.status_code == 200 and SECRET not in response.text
    assert len(response.json()['data']['items']) == 1
    assert client.get('/api/records?kind=integral').status_code == 422


@pytest.mark.parametrize('data', [None, {'content_type': 'other'},
    {'content_type': 'answer', 'username': 'owner', 'type': 'chatgpt', 'content': 123, 'timestamp': 'now'}])
def test_invalid_callbacks_are_rejected_before_any_record_is_written(worker, data):
    client, _, store, _ = worker
    response = client.post('/callback', json={'type': 'llm', 'data': data})
    assert response.status_code == 400
    assert store.history('chat') == []


def test_export_restore_preserves_existing_store_and_custom_identity(worker, tmp_path):
    client, path, store, _ = worker
    before = path.read_bytes()
    result = client.post('/api/memory/export', json={})
    assert result.status_code == 200, result.text
    archive = result.json()['data']['archive']
    assert Path(archive).is_file()
    inspected = client.post('/api/memory/inspect', json={'archive_path': archive})
    assert inspected.json()['data']['table_counts']['conversation_turns'] == 1
    destination = tmp_path / 'new-computer'
    restored = client.post('/api/memory/restore', json={'archive_path': archive, 'destination': str(destination)})
    assert restored.status_code == 200, restored.text
    restored_profile = json.loads((destination / 'profile.json').read_text())
    assert restored_profile['chatgpt']['character_id'] == 'main-custom'
    assert restored_profile['chatgpt']['channel'] == 'offline:test'
    assert restored_profile['chatgpt']['memory']['facts'] == 'important fact'
    assert restored_profile['openai']['api_key'] == []
    assert path.read_bytes() == before
    assert store.conversation_history('main-custom', 'offline:test', 'owner', 12) == [('old question', 'old answer')]
    assert client.post('/api/memory/restore', json={'archive_path': archive, 'destination': str(destination)}).status_code == 409


def test_cleanup_requires_server_preview_and_confirmation(worker):
    client, _, store, _ = worker
    store.append('log', 'first', created_at=1)
    preview = client.post('/api/storage/preview', json={'category': 'log', 'days': 0}).json()['data']
    assert preview['count'] == 1 and 'token' in preview
    assert client.post('/api/storage/clean', json={'token': preview['token'], 'confirm': False}).status_code == 400
    assert client.post('/api/storage/clean', json={'token': 'forged', 'confirm': True}).status_code == 409
    assert len(store.tail_logs()) == 1
    store.append('log', 'arrived later')
    cleaned = client.post('/api/storage/clean', json={'token': preview['token'], 'confirm': True})
    assert cleaned.status_code == 200
    assert store.tail_logs() == ['arrived later']
    assert client.post('/api/storage/clean', json={'token': preview['token'], 'confirm': True}).status_code == 409
    assert client.post('/api/storage/preview', json={'category': 'conversation_turns', 'days': 0}).status_code == 422
    assert store.fetch_all('SELECT COUNT(*) FROM conversation_turns') == [(1,)]


def test_preview_cannot_clean_a_different_database_after_external_config_switch(worker, tmp_path):
    client, path, original, _ = worker
    original.append('log', 'old database', created_at=1)
    second = RuntimeStore(tmp_path / 'second.db', tmp_path)
    second.append('log', 'other database', created_at=1)
    preview = client.post('/api/storage/preview', json={'category': 'log', 'days': 0}).json()['data']
    data = json.loads(path.read_text())
    data['database']['path'] = second.db_file
    path.write_text(json.dumps(data))  # Another process changed the selected profile.
    response = client.post('/api/storage/clean', json={'token': preview['token'], 'confirm': True})
    assert response.status_code == 409
    assert original.tail_logs() == ['old database']
    assert second.tail_logs() == ['other database']


def test_validation_errors_never_echo_supplied_credentials(worker):
    client, _, _, _ = worker
    response = client.put('/api/music/credential', json={'value': SECRET, 'unexpected': SECRET})
    assert response.status_code == 422
    assert SECRET not in response.text


def test_missing_database_is_not_silently_replaced(worker, tmp_path):
    client, path, _, _ = worker
    absent = tmp_path / 'missing.db'
    update = client.get('/api/config').json()['data']
    update['config']['database']['path'] = str(absent)
    before = path.read_bytes()
    assert client.put('/api/config', json=update).status_code == 400
    assert path.read_bytes() == before
    data = json.loads(path.read_text())
    data['database']['path'] = str(absent)
    path.write_text(json.dumps(data))
    assert client.get('/api/memory').status_code == 404
    assert not absent.exists()


def test_original_provider_credential_aliases_are_masked_and_survive_save(worker):
    client, path, _, _ = worker
    raw = json.loads(path.read_text())
    raw['providers'] = {key: SECRET for key in ('ACCESS_KEY_ID', 'ACCESS_KEY_SECRET', 'api_secret',
        'app_token', 'bot_token', 'subscription_key', 'appkey', 'sendkey')}
    raw['providers']['signed_url'] = 'https://example.test/resource?token=' + SECRET
    path.write_text(json.dumps(raw))
    body = client.get('/api/config').json()['data']
    assert SECRET not in json.dumps(body)
    assert client.put('/api/config', json=body).status_code == 200
    assert json.loads(path.read_text())['providers'] == raw['providers']


def test_bilibili_authorization_code_is_masked_and_retained(worker):
    client, path, store, _ = worker
    auth_code = 'fixture-room-owner-code-must-not-escape'
    raw = json.loads(path.read_text())
    raw['bilibili'] = {'open_live': {'ROOM_OWNER_AUTH_CODE': auth_code}}
    raw['oauth'] = {'auth_code': auth_code}
    path.write_text(json.dumps(raw))
    store.append('log', 'historical authorization code: ' + auth_code)
    body = client.get('/api/config').json()['data']
    assert auth_code not in json.dumps(body)
    assert body['config']['bilibili']['open_live']['ROOM_OWNER_AUTH_CODE'] == '__DAFEIYU_KEEP_SECRET__'
    assert auth_code not in client.get('/api/records?kind=log').text
    assert client.put('/api/config', json=body).status_code == 200
    assert json.loads(path.read_text())['bilibili'] == raw['bilibili']


@pytest.mark.parametrize('change', [
    {'login': {'enable': True}}, {'api_ip': '0.0.0.0'},
    {'database': {'path': ''}}, {'chatgpt': {'memory': {'max_turns': 0}}},
])
def test_external_invalid_profile_is_revalidated_before_data_access(worker, change):
    client, path, store, app = worker
    raw = json.loads(path.read_text())
    raw.update(change)
    path.write_text(json.dumps(raw))
    source = path.read_bytes()
    with pytest.raises(ValueError):
        app.state.config_service.private()
    response = client.get('/api/memory')
    assert response.status_code == 400
    assert path.read_bytes() == source
    assert store.fetch_all('SELECT COUNT(*) FROM conversation_turns') == [(1,)]


@pytest.mark.parametrize('change', [
    {'webui': {'ip': '0.0.0.0'}}, {'api_ip': '192.0.2.10'},
    {'api_port': 8081}, {'api_port': True}, {'login': {'enable': True}},
    {'openai': {'api': 'http://example.test/v1'}},
])
def test_save_rejects_public_bindings_login_bypass_and_remote_plain_http(worker, change):
    client, path, _, _ = worker
    body = client.get('/api/config').json()['data']
    body['config'] = change
    before = path.read_bytes()
    assert client.put('/api/config', json=body).status_code == 400
    assert path.read_bytes() == before


def test_external_invalid_config_returns_a_safe_error_without_replacing_it(worker):
    client, path, _, _ = worker
    path.write_text('{invalid json')
    response = client.get('/api/config')
    assert response.status_code == 400
    assert '当前配置不可读取' in response.json()['message']
    assert path.read_text() == '{invalid json'
