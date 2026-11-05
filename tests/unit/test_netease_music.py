"""Account-only playback and private credentials; all HTTP and cookies are fake."""
import json
import http.client
from pathlib import Path
from types import SimpleNamespace
import urllib.request

import pytest

from utils import netease_music as music


@pytest.fixture(autouse=True)
def private_files(monkeypatch, tmp_path):
    monkeypatch.setattr(music, 'CREDENTIAL_FILE', tmp_path / 'private' / 'netease.json', raising=False)
    monkeypatch.setattr(music, 'COOKIE_FILE', str(tmp_path / 'legacy.txt'))
    monkeypatch.setattr(music, '_search_blocked_until', 0)


def test_saved_cookie_stays_private_and_status_never_returns_it():
    token = 'fake-session-token'
    result = music.save_music_u(f'other=ignored; MUSIC_U={token}; os=pc')
    path = Path(music.CREDENTIAL_FILE)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert json.loads(path.read_text()) == {'music_u': token}
    assert result == {'configured': True, 'source': 'protected'}
    assert token not in str(music.credential_status())


def test_legacy_cookie_is_compatible_but_protected_value_wins():
    Path(music.COOKIE_FILE).write_text('.music.163.com\tTRUE\t/\tFALSE\t0\tMUSIC_U\told-token')
    assert music.credential_status() == {'configured': True, 'source': 'legacy'}
    music.save_music_u('new-token')
    assert music._read_music_u() == 'new-token'


def test_logged_in_playback_uses_account_first_and_no_cookie_on_cdn(monkeypatch):
    music.save_music_u('fake-session')
    calls = []
    def get(url, headers, timeout=15):
        calls.append((url, headers))
        if '/api/song/enhance/player/url' in url:
            return json.dumps({'code': 200, 'data': [{'id': 1, 'url': 'https://m7.music.126.net/song.mp3'}]}).encode(), 'application/json'
        return b'ID3' + b'0' * music.MIN_AUDIO_BYTES, 'audio/mpeg'
    monkeypatch.setattr(music, '_http_get', get)
    assert music._fetch_audio_bytes(1, {'User-Agent': 'test'}).startswith(b'ID3')
    assert '/api/song/enhance/player/url' in calls[0][0]
    assert calls[0][1]['Cookie'].startswith('MUSIC_U=fake-session;')
    assert 'Cookie' not in calls[1][1]


def test_trial_is_not_replaced_by_anonymous_download(monkeypatch):
    music.save_music_u('fake-session')
    calls = []
    def get(url, headers, timeout=15):
        calls.append(url)
        return json.dumps({'code': 200, 'data': [{'url': 'https://m7.music.126.net/trial.mp3', 'freeTrialInfo': {'start': 1, 'end': 2}}]}).encode(), 'application/json'
    monkeypatch.setattr(music, '_http_get', get)
    assert music._fetch_audio_bytes(1, {}) is None
    assert len(calls) == 1
    with pytest.raises(music.NeteaseError, match='试听'):
        music._account_audio(1, {})


@pytest.mark.parametrize('url', ['http://music.163.com/api/test', 'https://evil.test/audio.mp3', 'https://music.163.com@evil.test/a'])
def test_http_rejects_insecure_or_foreign_hosts_before_open(monkeypatch, url):
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *args: pytest.fail('must reject before request'))
    with pytest.raises(music.NeteaseError):
        music._http_get(url, {})


def test_authenticated_redirect_cannot_send_cookie_to_cdn():
    request = urllib.request.Request('https://music.163.com/api/test', headers={'Cookie': 'MUSIC_U=fake'})
    with pytest.raises(music.NeteaseError):
        music._NeteaseRedirect().redirect_request(request, None, 302, 'redirect', {}, 'https://m7.music.126.net/a.mp3')


def test_http_read_is_bounded(monkeypatch):
    class Response:
        headers = {'Content-Type': 'audio/mpeg'}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size):
            assert size == 101
            return b'x' * 101
    monkeypatch.setattr(music, 'MAX_RESPONSE_BYTES', 100, raising=False)
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=lambda *a, **kw: Response()))
    with pytest.raises(music.NeteaseError, match='大小'):
        music._http_get('https://m7.music.126.net/a.mp3', {})


def test_request_requires_login_and_does_not_silently_substitute_song(monkeypatch, tmp_path):
    with pytest.raises(music.NeteaseError, match='登录'):
        music.request_netease_song('歌名', str(tmp_path))
    music.save_music_u('fake-session')
    songs = [{'id': 1, 'name': '同名', 'artists': [{'name': '歌手甲'}]}, {'id': 2, 'name': '同名', 'artists': [{'name': '歌手乙'}]}]
    monkeypatch.setattr(music, '_search_songs', lambda *a, **kw: songs)
    seen = []
    def download(song, directory):
        seen.append(song['id'])
        raise music.NeteaseError('账号没有完整播放权限。')
    monkeypatch.setattr(music, '_download_candidate', download)
    with pytest.raises(music.NeteaseError, match='权限'):
        music.request_netease_song('同名 歌手甲', str(tmp_path))
    assert seen == [1]


def test_changed_search_protocol_is_an_error_not_empty_results(monkeypatch):
    monkeypatch.setattr(music, '_http_get', lambda *a: (b'{"code":200,"result":"changed protocol"}', 'application/json'))
    with pytest.raises(music.NeteaseError, match='格式'):
        music._search_songs('歌名')


@pytest.mark.parametrize('query', ['123', 'https://music.163.com/song?id=123', 'https://music.163.com/#/song?id=123'])
def test_direct_song_id_uses_official_metadata_not_search(monkeypatch, tmp_path, query):
    music.save_music_u('fake-session')
    calls = []
    def get(url, headers, timeout=15):
        calls.append(url)
        return json.dumps({'code': 200, 'songs': [{'id': 123, 'name': '歌曲', 'artists': [{'name': '歌手'}]}]}).encode(), 'application/json'
    monkeypatch.setattr(music, '_http_get', get)
    monkeypatch.setattr(music, '_download_candidate', lambda song, folder: ('/fake/audio.mp3', f"{song['name']} - {song['artists'][0]['name']}"))
    assert music.request_netease_song(query, str(tmp_path)) == ('/fake/audio.mp3', '歌曲 - 歌手')
    assert '/api/song/detail/' in calls[0]


def test_direct_id_never_uses_unrelated_song_metadata(monkeypatch, tmp_path):
    music.save_music_u('fake-session')
    monkeypatch.setattr(music, '_http_get', lambda *a: (b'{"code":200,"songs":[{"id":456,"name":"wrong"}]}', 'application/json'))
    seen = []
    def download(song, folder):
        seen.append(song)
        return '/fake/audio.mp3', song['name']
    monkeypatch.setattr(music, '_download_candidate', download)
    assert music.request_netease_song('123', str(tmp_path)) == ('/fake/audio.mp3', '网易云 #123')
    assert seen[0]['id'] == 123


def test_cache_names_do_not_mix_same_title_with_different_ids(monkeypatch, tmp_path):
    monkeypatch.setattr(music, '_fetch_audio_bytes', lambda *args: b'ID3' + b'0' * music.MIN_AUDIO_BYTES)
    paths = [music._download_candidate({'id': identifier, 'name': '同名'}, str(tmp_path))[0] for identifier in (1, 2)]
    assert Path(paths[0]).name == '1_同名.mp3'
    assert Path(paths[1]).name == '2_同名.mp3'
    assert all(Path(path).stat().st_mode & 0o777 == 0o600 for path in paths)


def test_account_cannot_use_cache_to_hide_trial_or_revoked_permission(monkeypatch, tmp_path):
    music.save_music_u('fake-session')
    (tmp_path / '1_歌名.mp3').write_bytes(b'ID3' + b'0' * music.MIN_AUDIO_BYTES)
    def denied(*args):
        raise music.NeteaseError('账号只能试听。')
    monkeypatch.setattr(music, '_account_url', denied)
    with pytest.raises(music.NeteaseError, match='试听'):
        music._download_candidate({'id': 1, 'name': '歌名'}, str(tmp_path))


def test_foreign_song_link_never_reaches_network(monkeypatch, tmp_path):
    music.save_music_u('fake-session')
    monkeypatch.setattr(music, '_http_get', lambda *a: pytest.fail('must reject foreign link'))
    with pytest.raises(music.NeteaseError):
        music.request_netease_song('https://evil.test/song?id=1', str(tmp_path))


def test_official_http_cdn_is_upgraded_without_changing_signed_target(monkeypatch):
    music.save_music_u('fake-session')
    calls = []
    source = 'http://m7.music.126.net/private/path.mp3?token=fake-signature&v=2'
    def get(url, headers, timeout=15):
        calls.append((url, headers))
        if '/api/song/enhance/player/url' in url:
            return json.dumps({'code': 200, 'data': [{'id': 1, 'url': source}]}).encode(), 'application/json'
        return b'ID3' + b'0' * music.MIN_AUDIO_BYTES, 'audio/mpeg'
    monkeypatch.setattr(music, '_http_get', get)
    assert music._account_audio(1, {}).startswith(b'ID3')
    assert calls[1][0] == source.replace('http://', 'https://', 1)
    assert 'Cookie' not in calls[1][1]


def test_http_foreign_player_target_is_rejected_without_download(monkeypatch):
    music.save_music_u('fake-session')
    calls = []
    def get(url, headers, timeout=15):
        calls.append(url)
        return b'{"code":200,"data":[{"url":"http://evil.test/secret?token=private"}]}', 'application/json'
    monkeypatch.setattr(music, '_http_get', get)
    with pytest.raises(music.NeteaseError) as error:
        music._account_audio(1, {})
    assert len(calls) == 1
    assert 'private' not in str(error.value)


def test_protocol_exception_does_not_expose_signed_url(monkeypatch):
    def fail(*args, **kwargs):
        raise http.client.InvalidURL('secret-signed-url')
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=fail))
    with pytest.raises(music.NeteaseError) as error:
        music._http_get('https://m7.music.126.net/a?token=private', {})
    assert 'private' not in str(error.value)
    assert 'secret' not in str(error.value)


def test_legacy_bad_encoding_is_a_safe_configuration_error():
    Path(music.COOKIE_FILE).write_bytes(b'MUSIC_U=\xffprivate')
    with pytest.raises(music.NeteaseError) as error:
        music.credential_status()
    assert 'private' not in str(error.value)


@pytest.mark.parametrize('response,track_only', [
    ({'code':200,'data':[{'id':1,'code':404}]},True),
    ({'code':200,'data':[{'id':1,'freeTrialInfo':{'start':0},'url':'https://m7.music.126.net/song.mp3'}]},True),
    ({'code':200,'data':[{'id':1,'url':None}]},True),
    ({'code':301,'data':[]},False),
])
def test_track_restriction_is_distinct_from_account_or_service_failure(monkeypatch,response,track_only):
    music.save_music_u('fake-session')
    monkeypatch.setattr(music,'_http_get',lambda *_a,**_kw:(json.dumps(response).encode(),'application/json'))
    with pytest.raises(music.NeteaseError) as error:music._account_url(1,{})
    assert isinstance(error.value,music.NeteaseTrackUnavailable) is track_only
