import threading
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.song_requests import SongRequests


def wait_idle(service):
    service.worker.join(2)
    assert not service.worker.is_alive()


def setup_service(resolver):
    played = []
    audio = SimpleNamespace(song_status=lambda: {'available': True, 'playing': False, 'queued_count': len(played)},
        audio_synthesis=played.append, skip_song=lambda: {}, stop_songs=lambda: {})
    config = FakeConfig({'choose_song': {'enable': True, 'queue_limit': 2, 'request_cooldown': 0},
                         'audio_synthesis_type': 'none'})
    return SongRequests(config, audio, resolver=resolver), played


def test_download_does_not_block_chat_and_stop_discards_inflight_song():
    entered, release = threading.Event(), threading.Event()
    def resolve(*args):
        entered.set()
        assert release.wait(2)
        return '/tmp/one.mp3', '测试曲'
    service, played = setup_service(resolve)
    service.request('测试曲', '观众')
    assert entered.wait(1)
    service.control('stop')
    release.set()
    wait_idle(service)
    assert played == []


def test_requests_keep_order_and_bound_pending_queue():
    entered, release = threading.Event(), threading.Event()
    def resolve(keyword, *args):
        entered.set()
        assert release.wait(2)
        return '/tmp/test.mp3', keyword
    service, played = setup_service(resolve)
    service.request('第一首', '观众')
    assert entered.wait(1)
    service.request('第二首', '观众')
    with pytest.raises(ValueError, match='队列'):
        service.request('第三首', '观众')
    release.set()
    wait_idle(service)
    assert [item['content'] for item in played] == ['/tmp/test.mp3', '/tmp/test.mp3']
    assert [item['song_title'] for item in played] == ['第一首', '第二首']
    assert all(item['type'] == 'song' for item in played)


def test_viewer_song_command_is_consumed_without_model_or_tts():
    service, _ = setup_service(lambda *args: ('/tmp/test.mp3', '测试曲'))
    assert service.comment({'username': '观众', 'content': '点歌 测试曲'}) is True
    wait_idle(service)
    assert service.comment({'username': '观众', 'content': '今天怎么样'}) is False
    assert service.comment({'username': '观众', 'content': '下一首'}) is True
    assert '面板' in service.status()['last_error']


def test_cancelled_download_releases_queue_capacity():
    entered, release = threading.Event(), threading.Event()
    def resolve(keyword, *args):
        entered.set()
        assert release.wait(2)
        return '/tmp/test.mp3', keyword
    service, played = setup_service(resolve)
    service.config.config['choose_song']['queue_limit'] = 1
    service.request('第一首')
    assert entered.wait(1)
    service.control('stop')
    assert service.status()['resolving'] == ''
    service.request('第二首')
    release.set()
    wait_idle(service)
    assert [item['song_title'] for item in played] == ['第二首']


def test_enabled_music_brain_receives_natural_skip_command():
    service, _ = setup_service(lambda *args: pytest.fail('no direct music request'))
    service.config.config.update(chat_type='chatgpt', music_agent={'enable': True})
    assert service.comment({'content': '下一首'}) is False
