"""Song cards and resolver failures expose only approved public text."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.broadcast_guard import BroadcastGuard
from utils.netease_music import NeteaseError
from utils.song_requests import SongRequests


PRIVATE = 'FAKE_SONG_PRIVATE_SENTINEL'


def service(resolver, *, audio_guard=True):
    played = []
    state = {'available': True, 'playing': False, 'queued_count': 0,
             'current_title': '', 'queued_titles': []}
    audio = SimpleNamespace(song_status=lambda: state, audio_synthesis=played.append,
                            stop_songs=lambda: {}, skip_song=lambda: {})
    config = FakeConfig({'choose_song': {'enable': True, 'queue_limit': 5, 'request_cooldown': 0},
                         'audio_synthesis_type': 'none', 'content_safety': {'private_terms': [PRIVATE]}})
    if audio_guard:
        audio.broadcast_guard = BroadcastGuard({'private_terms': [PRIVATE]})
        # The active audio guard must win over an older configuration snapshot.
        config.config['content_safety'] = {}
    return SongRequests(config, audio, resolver=resolver), played, state


def idle(requests):
    requests.worker.join(2)
    assert not requests.worker.is_alive()


@pytest.mark.parametrize('audio_guard', [True, False])
@pytest.mark.parametrize('field', ['keyword', 'username'])
def test_private_request_never_starts_resolver_or_changes_queue(field, audio_guard):
    requests, played, _ = service(lambda *_: pytest.fail('private text must stay local'), audio_guard=audio_guard)
    with pytest.raises(ValueError) as error:
        requests.request(PRIVATE if field == 'keyword' else '普通歌曲',
                         PRIVATE if field == 'username' else '观众')
    assert PRIVATE not in str(error.value)
    assert requests.pending == [] and requests.current is None and requests.worker is None
    assert not played


def test_resolved_private_title_never_reaches_audio_or_public_error():
    requests, played, _ = service(lambda *_: ('/tmp/fake-song.mp3', PRIVATE))
    requests.request('普通歌曲', '观众')
    idle(requests)
    assert not played
    assert requests.last_error and PRIVATE not in requests.last_error
    assert PRIVATE not in str(requests.status())


@pytest.mark.parametrize('message', [PRIVATE, '/tmp/private-cache/fake.mp3',
    'Cookie=fake-cookie-data', 'api_key=FAKE_KEY_NOT_REAL', '普通网络暂时不可用'])
def test_resolver_error_is_safe_in_public_state(message):
    def resolver(*_):
        raise NeteaseError(message)
    requests, _, _ = service(resolver)
    requests.request('普通歌曲')
    idle(requests)
    error = requests.status()['last_error']
    assert error
    if message == '普通网络暂时不可用':
        assert error == message
    else:
        assert message not in error and message not in requests.last_error


def test_audio_rejection_error_is_sanitized_before_publication():
    requests, _, _ = service(lambda *_: ('/tmp/fake-song.mp3', '普通曲名'))
    requests.audio.audio_synthesis = lambda *_: {'code': 1, 'msg': PRIVATE}
    requests.request('普通歌曲')
    idle(requests)
    assert requests.last_error and PRIVATE not in requests.last_error


def test_status_filters_copies_without_editing_resolver_items_or_audio_state():
    requests, _, state = service(lambda *_: pytest.fail('status is read only'))
    state.update(current_title=PRIVATE, queued_titles=['普通曲名', PRIVATE])
    requests.current = {'keyword': PRIVATE, 'username': '观众', 'cancelled': False}
    requests.pending = [{'keyword': PRIVATE, 'username': '观众', 'cancelled': False},
                        {'keyword': '下一首普通歌曲', 'username': '观众', 'cancelled': False}]
    requests.last_error = f'读取失败 /home/fake-user/{PRIVATE}/config.json'
    before = deepcopy((state, requests.current, requests.pending, requests.last_error))
    public = requests.status()
    assert PRIVATE not in str(public) and '/home/fake-user/' not in str(public)
    assert public['queued_titles'][0] == '普通曲名'
    assert public['pending_requests'][1] == '下一首普通歌曲'
    assert len(public['queued_titles']) == 2 and len(public['pending_requests']) == 2
    assert (state, requests.current, requests.pending, requests.last_error) == before


def test_safe_request_retains_title_and_normal_status_shape():
    requests, played, state = service(lambda *_: ('/tmp/fake-song.mp3', '普通曲名 - 歌手'))
    requests.request('普通歌曲', '大鲸鱼')
    idle(requests)
    assert played[0]['song_title'] == '普通曲名 - 歌手'
    assert played[0]['username'] == '大鲸鱼'
    assert requests.status() == {**state, 'enabled': True, 'resolving': '',
                               'cancelling': False, 'pending_requests': [], 'last_error': '',
                               'recommendations_enabled':False, 'recommendations_paused':False,
                               'recommendations_source':'daily',
                               'recommendations':{'cached_songs':0,'failures':0,'retry_seconds':0,'blocked_today':False}}


@pytest.mark.parametrize('keyword', ['347230', 'https://music.163.com/#/song?id=347230'])
def test_official_song_id_and_link_reach_only_the_mock_resolver_unchanged(keyword):
    received = []
    def resolver(value, _):
        received.append(value)
        return '/tmp/fake-song.mp3', '普通曲名'
    requests, played, _ = service(resolver)
    requests.request(keyword)
    idle(requests)
    assert received == [keyword]
    assert played[0]['song_title'] == '普通曲名'
