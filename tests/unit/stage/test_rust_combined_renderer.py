"""Real two-port Rust process, temporary assets/config/database, no paid services."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request

import pytest

from tools.stage_signal_backend import RUST_BINARY


@contextmanager
def combined(tmp_path):
    if not RUST_BINARY.exists():
        pytest.skip('Build the optional Rust stage binary before this integration test')
    root = tmp_path / 'project'
    assets = root / 'Live2D'
    assets.mkdir(parents=True)
    (assets / 'index.html').write_text('<html>鲸鱼</html>')
    (assets / 'app.js').write_text('window.whale = true;')
    config = tmp_path / 'profile.json'
    database = tmp_path / 'events.db'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE runtime_records (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, '
                   'created_at REAL NOT NULL, message TEXT NOT NULL, data TEXT NOT NULL)')
    settings = {'runtime_storage': {'enabled': True}, 'database': {'path': str(database)},
                'openai': {'api_key': ['private-test-sentinel-never-serve']},
                'stage': {'cast': 'both', 'announcement': '本机测试', 'reactions': True}}
    config.write_text(json.dumps(settings, ensure_ascii=False))
    config.chmod(0o600)
    database.chmod(0o600)
    manifest = tmp_path / 'profiles.json'
    profile_url = '/Live2D/live2d-model/DSWhale/DSWhale.model3.json'
    manifest.write_text(json.dumps({profile_url: {'LocalControls': {'expressions': [], 'motions': []}}}))
    output = tmp_path / 'output'
    output.mkdir()
    (output / 'mouth.json').write_text('{"peak":0.25,"speaker":"pet"}')
    command = [str(RUST_BINARY), '--port', '0', '--out', str(output), '--renderer-port', '0',
               '--root', str(root), '--profiles', str(manifest), '--config', str(config)]
    # The short Python bootstrap must exec without replacing the supervisor identity.
    child = subprocess.Popen([os.sys.executable, '-c', 'import os,sys; os.execv(sys.argv[1],sys.argv[1:])',
                              *command], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ports = {}
    deadline = time.monotonic() + 8
    pending = b''
    try:
        while len(ports) < 2 and time.monotonic() < deadline:
            if child.poll() is not None:
                raise AssertionError('combined Rust process exited: ' + child.stderr.read().decode())
            if not select.select([child.stdout], [], [], .1)[0]:
                continue
            pending += os.read(child.stdout.fileno(), 65536)
            while b'\n' in pending:
                raw, pending = pending.split(b'\n', 1)
                event = json.loads(raw)
                if event.get('event') in ('RENDERER_READY', 'CAPTION_PRINTER_READY'):
                    ports[event['event']] = event['port']
        assert len(ports) == 2, 'both Rust listeners must become ready'
        assert Path(f'/proc/{child.pid}/exe').resolve() == RUST_BINARY.resolve()
        yield {'renderer': f"http://127.0.0.1:{ports['RENDERER_READY']}",
               'signals': f"http://127.0.0.1:{ports['CAPTION_PRINTER_READY']}",
               'root': root, 'config': config, 'database': database, 'settings': settings,
               'profile_url': profile_url, 'pid': child.pid}
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
        child.stdout.close()
        child.stderr.close()


def request(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.headers, response.read()


def test_rust_serves_both_ports_and_public_settings_without_a_python_parent(tmp_path):
    with combined(tmp_path) as stage:
        header, html = request(stage['renderer'] + '/Live2D/index.html')
        assert html.decode() == '<html>鲸鱼</html>'
        assert header['Cache-Control'] == 'no-store'
        assert 'text/html' in header['Content-Type']
        _, body = request(stage['renderer'] + '/Live2D/stage-settings.json')
        assert json.loads(body) == {'cast': 'both', 'announcement': '本机测试', 'reactions': True}
        assert b'private-test-sentinel' not in body
        stage['settings']['stage'].update(cast='pet', announcement='保存后更新', reactions=False)
        stage['config'].write_text(json.dumps(stage['settings'], ensure_ascii=False))
        _, body = request(stage['renderer'] + '/Live2D/stage-settings.json')
        assert json.loads(body)['announcement'] == '保存后更新'
        _, profile = request(stage['renderer'] + stage['profile_url'])
        assert 'LocalControls' in json.loads(profile)
        _, original_loader_profile = request(stage['renderer'] + stage['profile_url'].replace('/DSWhale/', '/DSWhale//'))
        assert original_loader_profile == profile
        _, mouth = request(stage['renderer'] + '/out/songroom/mouth.json')
        assert json.loads(mouth)['peak'] == .25
        _, health = request(stage['signals'] + '/health')
        assert json.loads(health)['code'] == 200


def test_rust_keeps_asset_boundary_and_persists_events_in_existing_database(tmp_path):
    with combined(tmp_path) as stage:
        outside = stage['root'].parent / 'secret.txt'
        outside.write_text('do not serve')
        (stage['root'] / 'Live2D/escape.txt').symlink_to(outside)
        for path in ('/profile.json', '/Live2D/../profile.json', '/Live2D/%2e%2e/profile.json',
                     '/Live2D/escape.txt', '/Live2D/'):
            with pytest.raises(urllib.error.HTTPError) as error:
                request(stage['renderer'] + path)
            assert error.value.code in (400, 403, 404)
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(urllib.request.Request(stage['renderer'] + '/Live2D/index.html',
                                                          method='HEAD'), timeout=5)
        assert error.value.code == 405
        request(stage['signals'] + '/send_message?content=%E9%B1%BC&speaker=pet')
        with sqlite3.connect(stage['database']) as db:
            records = db.execute('SELECT kind,message,data FROM runtime_records').fetchall()
        captions = [(kind, json.loads(message), data) for kind, message, data in records
                    if json.loads(message).get('event') == 'CAPTION_RECEIVED']
        assert len(captions) == 1
        assert captions[0][0] == 'log' and captions[0][2] == 'null'
        assert captions[0][1]['text'] == '鱼' and captions[0][1]['speaker'] == 'pet'
