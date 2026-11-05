"""Only isolated loopback ports, temporary state and the optional local Rust binary."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import select
import socket
import subprocess
import sys
import time
from urllib.parse import urlencode

import pytest

from tools import caption_printer as stage
from tools.stage_signal_backend import RUST_BINARY, StageSignals


@pytest.fixture
def storage(monkeypatch, tmp_path):
    monkeypatch.setattr(stage, 'OUT', tmp_path)
    monkeypatch.setattr(stage, 'STATE', {'id': 0, 'text': '', 'at': 0, 'speaker': 'main'})
    monkeypatch.setattr(stage, 'THINKING', {'on': False, 'at': 0, 'actor': 'main'})
    monkeypatch.setattr(stage, 'EFFECT', {'name': '', 'seq': 0, 'at': 0, 'actor': 'both'})
    monkeypatch.setattr(stage, 'INTERACTIONS', deque(maxlen=12))
    monkeypatch.setattr(stage, 'INTERACTION_SEQ', 0)
    # Exercise the real emit -> SQLite append path, outside the user's data directory.
    from utils.runtime_store import RuntimeStore
    store = RuntimeStore(tmp_path / 'events.db', root=tmp_path)
    monkeypatch.setattr(stage, 'get_store', lambda: store)
    return store


def request(service, path, method='GET', origin=None, body=None, **query):
    connection = http.client.HTTPConnection('127.0.0.1', service.port, timeout=3)
    if query:
        path += '?' + urlencode(query)
    connection.request(method, path, body=body, headers={} if origin is None else {'Origin': origin})
    response = connection.getresponse()
    raw = response.read()
    connection.close()
    return response.status, dict(response.getheaders()), json.loads(raw) if response.status == 200 else None


def wait_for(predicate, seconds=3):
    until = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= until:
            raise AssertionError('isolated stage did not reach expected state')
        time.sleep(.01)


def rust_service():
    if not RUST_BINARY.is_file():
        pytest.skip('optional Rust binary: cargo build --offline --release --manifest-path rust/stage-signal/Cargo.toml')
    service = StageSignals('rust', port=0)
    if service.backend != 'rust':
        service.close()
        pytest.fail('Rust unexpectedly fell back during native integration test')
    return service


def test_default_and_missing_binary_use_original_python(storage, tmp_path):
    for backend, binary in [('python', RUST_BINARY), ('rust', tmp_path / 'missing-binary')]:
        service = StageSignals(backend, port=0, binary=binary)
        try:
            assert service.backend == 'python'
            assert request(service, '/health')[2] == {'code': 200, 'service': 'local-caption-printer'}
        finally:
            service.close()


def test_occupied_port_is_not_taken_over(storage, tmp_path):
    with socket.socket() as existing:
        existing.bind(('127.0.0.1', 0))
        existing.listen()
        with pytest.raises(OSError):
            StageSignals('rust', port=existing.getsockname()[1], binary=tmp_path / 'missing')
        assert existing.fileno() >= 0


def test_rust_actor_limits_headers_methods_and_event_persistence(storage, tmp_path):
    service = rust_service()
    try:
        text = '鱼🐳e\u0301' * 400
        assert request(service, '/send_message', content=text, speaker='pet')[2]['id'] == 1
        assert request(service, '/thinking', on='True', actor='pet')[0] == 200
        assert request(service, '/effect', name='动' * 110, actor='pet')[0] == 200
        for index in range(14):
            assert request(service, '/interaction', kind='gift', username='鱼'*30, text='鲸'*170)[0] == 200
        _, headers, value = request(service, '/state', origin='http://127.0.0.1:12345')
        assert value['speaker'] == value['thinking_actor'] == value['effect_actor'] == 'pet'
        assert len(value['text']) == 1000 and len(value['effect']) == 96
        assert len(value['interactions']) == 12 and value['interactions'][0]['id'] == 3
        assert len(value['interactions'][0]['username']) == 24 and len(value['interactions'][0]['text']) == 160
        assert headers['Cache-Control'] == 'no-store' and headers['Vary'] == 'Origin'
        assert headers['Access-Control-Allow-Origin'] == 'http://127.0.0.1:12345'
        for path, query in [('/send_message', {'speaker': 'both'}), ('/thinking', {'actor':'bad'}),
                            ('/effect', {'actor':'bad'}), ('/interaction', {'kind':'bad'})]:
            assert request(service, path, **query)[0] == 400
        for origin in ('https://evil.test', 'http://127.1', 'null'):
            assert request(service, '/state', origin=origin)[0] == 403
        assert request(service, '/send_message', method='POST', body='{bad JSON')[0] == 501
        assert request(service, '/state', method='HEAD')[0] == 501
        saved = json.loads((tmp_path / 'caption-last.json').read_text())
        assert saved['text'] == text[:1000] and saved['speaker'] == 'pet'
        def logged():
            return [json.loads(row[0]) for row in storage.fetch_all('SELECT message FROM runtime_records ORDER BY id')]
        wait_for(lambda: len(logged()) == 3)
        assert [event['event'] for event in logged()] == ['CAPTION_RECEIVED', 'THINKING', 'EFFECT']
        assert logged()[1] == {'event':'THINKING','on':True}
    finally:
        service.close()


def test_rust_crash_falls_back_with_state_and_monotonic_sequences(storage, tmp_path):
    service = rust_service()
    try:
        request(service, '/send_message', content='故障前', speaker='pet', playback_id='a'*32)
        request(service, '/thinking', on=1, actor='pet')
        request(service, '/effect', name='nod', actor='pet')
        request(service, '/interaction', kind='comment', text='保留互动')
        service.child.kill()
        wait_for(lambda: service.backend == 'python')
        value = request(service, '/state')[2]
        assert value['id'] == value['effect_seq'] == 1
        assert value['playback_id'] == 'a'*32
        assert value['thinking_actor'] == 'pet' and value['thinking'] is True
        assert value['interactions'][0]['id'] == 1
        assert request(service, '/send_message', content='回退后', speaker='main')[2]['id'] == 2
        assert request(service, '/effect', name='clap')[2]['seq'] == 2
        request(service, '/interaction', kind='status', text='新互动')
        time.sleep(.05)
        final = request(service, '/state')[2]
        assert final['text'] == '回退后' and final['id'] == final['effect_seq'] == 2
        assert 'playback_id' not in final
        assert final['interactions'][-1]['id'] == 2
        assert json.loads((tmp_path / 'caption-last.json').read_text())['id'] == 2
    finally:
        service.close()


def test_concurrent_rust_captions_publish_the_latest_complete_json(storage, tmp_path):
    service = rust_service()
    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            replies = list(executor.map(lambda number: request(service, '/send_message', content=f'字幕{number}'), range(24)))
        assert all(reply[0] == 200 for reply in replies)
        value = request(service, '/state')[2]
        assert value['id'] == 24
        assert json.loads((tmp_path / 'caption-last.json').read_text()) == {key:value[key] for key in ('id','text','at','speaker')}
    finally:
        service.close()


@pytest.mark.parametrize('backend', ['python', 'rust'])
def test_caption_playback_identity_is_optional_validated_and_replaced(storage, tmp_path, backend):
    service = rust_service() if backend == 'rust' else StageSignals(port=0)
    try:
        identity = '0123456789abcdef'*2
        assert request(service, '/send_message', content='hello', speaker='pet', playback_id=identity)[0] == 200
        assert request(service, '/state')[2]['playback_id'] == identity
        assert json.loads((tmp_path/'caption-last.json').read_text())['playback_id'] == identity
        for bad in ['a'*31, 'A'*32, 'g'*32, 'a'*33, '../private']:
            assert request(service, '/send_message', content='bad', playback_id=bad)[0] == 400
            assert request(service, '/state')[2]['id'] == 1
        assert request(service, '/send_message', content='')[0] == 200
        assert 'playback_id' not in request(service, '/state')[2]
    finally:
        service.close()


def test_rust_header_deadline_releases_slow_connection(storage):
    service = rust_service()
    try:
        with socket.create_connection(('127.0.0.1', service.port), timeout=3) as peer:
            peer.sendall(b'GET /state HTTP/1.0\r\nX-Slow: ')
            time.sleep(1.2)
            peer.sendall(b'x')
            time.sleep(1.0)
            assert peer.recv(16) == b''  # Deadline is total, not reset by that byte.
    finally:
        service.close()


def test_killed_parent_releases_rust_child_and_port(storage, tmp_path):
    if not RUST_BINARY.is_file() or not hasattr(os, 'pidfd_open'):
        pytest.skip('requires the optional Rust binary and Linux pidfd')
    code = '''
import json, sys, threading
from pathlib import Path
from tools import caption_printer as stage
from tools.stage_signal_backend import StageSignals
stage.OUT=Path(sys.argv[1])
service=StageSignals('rust',port=0)
assert service.backend=='rust'
print(json.dumps({'pid':service.child.pid,'port':service.port}),flush=True)
threading.Event().wait()
'''
    parent = subprocess.Popen([sys.executable, '-c', code, str(tmp_path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    child_fd = None
    details = None
    try:
        assert select.select([parent.stdout], [], [], 3)[0]
        details = json.loads(parent.stdout.readline())
        child_fd = os.pidfd_open(details['pid'])
        parent.kill()  # No Python finally/StageSignals.close can run.
        parent.wait(timeout=3)
        assert select.select([child_fd], [], [], 3)[0], 'Rust outlived the killed wrapper'
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', details['port']))
            listener.listen()
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=3)
        if child_fd is not None:
            if not select.select([child_fd], [], [], 0)[0]:
                os.kill(details['pid'], 9)
            os.close(child_fd)
        parent.stdout.close()


def test_rust_connection_capacity_is_bounded_and_recovers(storage):
    service = rust_service()
    peers = []
    try:
        for _ in range(32):
            peer = socket.create_connection(('127.0.0.1', service.port), timeout=2)
            peer.sendall(b'GET /state HTTP/1.0\r\nX-Wait: ')
            peers.append(peer)
        assert request(service, '/health')[0] == 503
        for peer in peers:
            peer.close()
        peers.clear()
        wait_for(lambda: request(service, '/health')[0] == 200)
    finally:
        for peer in peers:
            peer.close()
        service.close()


@pytest.mark.parametrize('backend', ['python', 'rust'])
def test_mouth_route_has_bounded_schema_and_never_serves_other_files(storage, tmp_path, backend):
    service = rust_service() if backend == 'rust' else StageSignals(port=0)
    mouth = tmp_path / 'mouth.json'
    path = '/out/songroom/mouth.json'
    try:
        value = {'peak': .25, 'session_count': 1, 'speaker': 'pet', 'updated_at': 123.4,
                 'source_pid': 123, 'source': 'linux-pygame-pcm-estimate', 'playback_id': 'a'*32}
        mouth.write_text(json.dumps(value))
        code, headers, received = request(service, path, origin='http://localhost:12345')
        assert code == 200 and received == value
        assert headers['Access-Control-Allow-Origin'] == 'http://localhost:12345'
        assert headers['Cache-Control'] == 'no-store'
        assert request(service, path, origin='https://evil.test')[0] == 403
        for raw in ('{invalid', json.dumps({'peak': .2, 'api_key':'never-serve'}),
                    json.dumps({'peak':float('nan')}), 'x'*16385,
                    *[json.dumps({'peak':0, 'playback_id':bad}) for bad in [None, True, 'A'*32, 'a'*31, 'a'*33]]):
            mouth.write_text(raw)
            assert request(service, path)[0] == 503
        mouth.unlink()
        private = tmp_path / 'private.json'
        private.write_text('{"peak":0.6}')
        mouth.symlink_to(private)
        assert request(service, path)[0] == 503
        assert request(service, '/out/songroom/private.json')[0] == 404
    finally:
        service.close()
