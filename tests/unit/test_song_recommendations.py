"""Recommendation scheduling, with fake media and no network or sound device."""
import threading
import time
from types import SimpleNamespace
import pytest

from fakes import FakeConfig
from utils.netease_music import NeteaseError, NeteaseTrackUnavailable
from utils.song_requests import SongRequests


class Daily:
    def __init__(self):self.calls=0;self.failures=0
    def next_song(self):self.calls+=1;return {'id':1,'name':'推荐曲'}
    def failed(self):self.failures+=1
    def succeeded(self):self.failures=0
    def status(self):return {'retry_seconds':120 if self.failures else 0,'blocked_today':False}


def setup(resolve_recommendation, *, runtime=None):
    played=[];daily=Daily();state={'available':True,'playing':False,'queued_count':0}
    def enqueue(message):played.append(message);state['queued_count']+=1
    audio=SimpleNamespace(song_status=lambda:dict(state),audio_synthesis=enqueue,
                          skip_song=lambda:None,stop_songs=lambda:None)
    if runtime is not None:audio.runtime_control=runtime
    config=FakeConfig({'choose_song':{'enable':True,'daily_recommendations':{'enabled':True},
        'queue_limit':2,'request_cooldown':0},'audio_synthesis_type':'none'})
    service=SongRequests(config,audio,resolver=lambda keyword,*_:('/tmp/request.mp3',keyword),
        recommender=daily,recommendation_resolver=resolve_recommendation)
    return service,played,daily,state


def wait(predicate):
    end=time.monotonic()+1
    while not predicate() and time.monotonic()<end:time.sleep(.005)
    assert predicate()


def test_saved_popular_source_selects_the_shared_recommender_and_reports_the_source(monkeypatch):
    from utils import song_requests
    calls=[]
    def recommender(*,source):
        calls.append(source)
        return SimpleNamespace(source=source,status=lambda:{'cached_songs':0})
    monkeypatch.setattr(song_requests,'DailyRecommendations',recommender)
    config=FakeConfig({'choose_song':{'enable':True,'daily_recommendations':{'enabled':True,'source':'popular'}}})
    service=SongRequests(config,SimpleNamespace(song_status=lambda:{}))
    assert calls==['popular'] and service.status()['recommendations_source']=='popular'
    service.close()


def test_popular_uses_its_own_public_label_without_changing_the_shared_player():
    service,played,daily,_=setup(lambda *_:('/tmp/popular.mp3','大众流行曲'))
    daily.source='popular'
    service.start()
    try:
        wait(lambda:bool(played))
        assert played[0]['username']=='热歌榜' and played[0]['song_origin']=='recommendation'
    finally:service.close()


def test_recommendations_wait_while_a_requested_song_is_decoding(monkeypatch):
    service, played, daily, state = setup(lambda *_: pytest.fail('song is already preparing'))
    state.update(preparing=True, playing=False)
    waiting = threading.Event()
    original_wait = service.wake.wait
    def idle(timeout):
        waiting.set()
        return original_wait(timeout)
    monkeypatch.setattr(service.wake, 'wait', idle)
    service.start()
    try:
        assert waiting.wait(1)
        assert not played and daily.calls == 0
    finally:
        service.close()


def test_viewer_requests_discard_inflight_recommendation_and_keep_fifo():
    entered,release=threading.Event(),threading.Event()
    def resolve(*_):entered.set();assert release.wait(1);return '/tmp/recommend.mp3','推荐曲'
    service,played,daily,_=setup(resolve)
    service.start()
    try:
        assert entered.wait(1)
        service.request('观众第一首');service.request('观众第二首')
        release.set();wait(lambda:len(played)==2)
        assert [item['song_title'] for item in played]==['观众第一首','观众第二首']
        assert all(item['song_origin']=='request' for item in played)
        assert daily.calls==1
    finally:release.set();service.close()


def test_recommendations_fill_one_idle_slot_and_resume_after_requests_finish():
    service,played,daily,state=setup(lambda *_:('/tmp/recommend.mp3','推荐曲'))
    service.start()
    try:
        wait(lambda:len(played)==1)
        assert played[0]['song_origin']=='recommendation'
        service.request('观众点歌');wait(lambda:len(played)==2)
        assert played[-1]['song_origin']=='request'
        state.update(queued_count=0,playing=True,current_source='request')
        service.wake.set();time.sleep(.02);assert daily.calls==1
        state.update(playing=False);service.wake.set()
        wait(lambda:len(played)==3)
        assert played[-1]['song_origin']=='recommendation'
    finally:service.close()


def test_estop_sound_generation_change_drops_late_download():
    entered,release=threading.Event(),threading.Event()
    status={'mode':'running','epoch':1,'sound_epoch':1,'audio_muted':False}
    runtime=SimpleNamespace(lock=threading.RLock(),status=lambda:dict(status))
    def resolve(*_):entered.set();assert release.wait(1);return '/tmp/recommend.mp3','推荐曲'
    service,played,_,_=setup(resolve,runtime=runtime)
    service.start()
    try:
        assert entered.wait(1)
        status.update(mode='estopped',epoch=2,sound_epoch=2,audio_muted=True)
        release.set();wait(lambda:service.current is None)
        assert played==[]
    finally:release.set();service.close()


def test_failed_recommendation_backs_off_and_stop_suspends_automatic_fill():
    def resolve(*_):raise NeteaseError('会员播放暂不可用')
    service,played,daily,_=setup(resolve)
    service.start()
    try:
        wait(lambda:daily.failures==1)
        service.wake.set();time.sleep(.02)
        assert daily.calls==1 and played==[]
        service.control('stop');wait(lambda:not service.running)
        assert service.status()['recommendations_paused'] is True
    finally:service.close()


@pytest.mark.parametrize('rejection', ['title', 'playback'])
def test_rejected_recommendation_backs_off_instead_of_downloading_the_next_song(rejection):
    service,played,daily,_=setup(lambda *_:('/tmp/recommend.mp3','推荐曲'))
    if rejection=='title':
        service.broadcast_guard=SimpleNamespace(filter=lambda _:None)
    else:
        service.audio.audio_synthesis=lambda _:{'code':1,'msg':'未加入播放队列'}
    service.start()
    try:
        wait(lambda:daily.failures==1)
        service.wake.set();time.sleep(.02)
        assert daily.calls==1 and played==[]
    finally:service.close()


def test_actual_playback_failure_backs_off_and_enqueue_alone_does_not_clear_it():
    service,played,daily,state=setup(lambda *_:('/tmp/recommend.mp3','推荐曲'))
    service.start()
    try:
        wait(lambda:len(played)==1)
        service.audio.song_playback_result(played[0], False)
        state.update(queued_count=0)
        service.wake.set();time.sleep(.02)
        assert daily.calls==1 and daily.failures==1
        assert '播放未完成' in service.status()['last_error']
        service.audio.song_playback_result({**played[0],'_song_cancelled':True}, True)
        assert daily.failures==1
        service.audio.song_playback_result(played[0], True)
        wait(lambda:len(played)==2)
        assert daily.failures==0
    finally:service.close()


def test_only_successful_uncancelled_requested_playback_clears_recommendation_backoff():
    service,_,daily,_=setup(lambda *_:None)
    daily.failures=3
    message={'type':'song','song_origin':'request'}
    service.audio.song_playback_result(message,False)
    assert daily.failures==3
    service.audio.song_playback_result({**message,'_song_cancelled':True},True)
    assert daily.failures==3
    service.audio.song_playback_result(message,True)
    assert daily.failures==0
    service.close()


def test_track_permission_failure_skips_only_that_recommendation_without_network_backoff():
    def resolve(*_):raise NeteaseTrackUnavailable('该曲目暂不能完整播放')
    service,played,daily,_=setup(resolve)
    skipped=[]
    daily.skip_unavailable=skipped.append
    daily.status=lambda:{'retry_seconds':2 if skipped else 0,'blocked_today':False}
    service.start()
    try:
        wait(lambda:skipped==[1])
        assert daily.calls==1 and daily.failures==0 and played==[]
        assert '该曲目暂不能完整播放' in service.status()['last_error']
    finally:service.close()


def test_enabled_recommendations_with_no_credentials_never_busy_loop(monkeypatch,tmp_path):
    from utils import netease_recommendations as module
    attempts=[]
    def missing():attempts.append(True);raise NeteaseError('缺少本机登录态')
    monkeypatch.setattr(module,'_member_key',missing)
    service,played,_,_=setup(lambda *_:pytest.fail('no authenticated download'))
    service.daily=module.DailyRecommendations(cache=tmp_path/'missing.json',fetch=lambda:pytest.fail('no network'))
    service.start()
    try:
        wait(lambda:service.daily.status()['retry_seconds']>0)
        for _ in range(5):service.wake.set();time.sleep(.005)
        assert attempts==[True] and played==[]
        assert '缺少本机登录态' in service.status()['last_error']
    finally:service.close()


def test_stop_winning_at_callback_lock_boundary_cannot_change_recommendation_state():
    from contextlib import contextmanager
    service,_,daily,_=setup(lambda *_:None)
    message={'type':'song','song_origin':'recommendation'}
    @contextmanager
    def stop_wins():
        message['_song_cancelled']=True
        yield
    service.lock=stop_wins()
    service.audio.song_playback_result(message, False)
    assert daily.failures==0 and service.last_error==''


def test_daily_music_fills_while_chat_is_paused_without_resuming_chat():
    status={'mode':'paused','epoch':0,'sound_epoch':0,'audio_muted':False}
    runtime=SimpleNamespace(lock=threading.RLock(),status=lambda:dict(status))
    service,played,daily,_=setup(lambda *_:('/tmp/recommend.mp3','推荐曲'),runtime=runtime)
    service.start()
    try:
        wait(lambda:len(played)==1)
        assert played[0]['song_origin']=='recommendation' and daily.calls==1
        assert status['mode']=='paused' and status['epoch']==0
    finally:service.close()


def test_ordinary_chat_pause_keeps_inflight_music_in_the_same_sound_generation():
    entered,release=threading.Event(),threading.Event()
    status={'mode':'running','epoch':1,'sound_epoch':0,'audio_muted':False}
    runtime=SimpleNamespace(lock=threading.RLock(),status=lambda:dict(status))
    def resolve(*_):entered.set();assert release.wait(1);return '/tmp/recommend.mp3','推荐曲'
    service,played,_,_=setup(resolve,runtime=runtime);service.start()
    try:
        assert entered.wait(1);status.update(mode='paused',epoch=2)
        release.set();wait(lambda:len(played)==1)
        assert status['mode']=='paused'
    finally:release.set();service.close()


def test_estopped_or_reset_but_still_muted_music_never_fetches_a_member_list():
    status={'mode':'estopped','epoch':0,'sound_epoch':1,'audio_muted':True}
    runtime=SimpleNamespace(lock=threading.RLock(),status=lambda:dict(status))
    service,played,daily,_=setup(lambda *_:None,runtime=runtime)
    service.start();time.sleep(.02);status['mode']='paused';service.wake.set();time.sleep(.02);service.close()
    assert daily.calls==0 and played==[] and not service.worker.is_alive()


def test_estop_cleanup_clears_music_requests_even_when_the_channel_is_already_muted():
    runtime=SimpleNamespace(audio_muted=True,status=lambda:{'mode':'estopped','epoch':2,'sound_epoch':1,'audio_muted':True})
    service,_,daily,_=setup(lambda *_:pytest.fail('no estopped download'),runtime=runtime)
    service.pending.append({'keyword':'旧点歌'})
    service.audio.stop_songs=lambda:pytest.fail('runtime already stopped and muted every channel')
    result=service.control('stop')
    assert service.pending==[] and result['recommendations_paused'] and daily.calls==0


def test_viewer_request_interrupts_only_its_blocked_recommendation_download(monkeypatch,tmp_path):
    """Actual local HTTPResponse/socketpair read, no service or audio device."""
    import http.client
    import socket
    from utils import netease_music as module
    entered=threading.Event();calls=[];played=[];stops=[]
    reader,writer=socket.socketpair()
    writer.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\nContent-Length: 200000\r\n\r\n')
    class Response(http.client.HTTPResponse):
        def read(self,*args):entered.set();return super().read(*args)
        def read1(self,*args):entered.set();return super().read1(*args)
    response=Response(reader);response.begin()
    class Opener:
        def open(self,*args,**kwargs):calls.append('recommendation');return response
    monkeypatch.setattr(module.urllib.request,'build_opener',lambda *_:Opener())
    monkeypatch.setattr(module,'_read_music_u',lambda:'SYNTHETIC_MEMBER')
    monkeypatch.setattr(module,'_account_url',lambda *_a,**_kw:'https://m1.music.126.net/test.mp3')
    audio=SimpleNamespace(song_status=lambda:{'available':True,'playing':False,'queued_count':len(played)},
        audio_synthesis=played.append,skip_song=lambda:stops.append('skip'),stop_songs=lambda:stops.append('stop'))
    config=FakeConfig({'choose_song':{'enable':True,'daily_recommendations':{'enabled':True},
        'song_path':str(tmp_path),'request_cooldown':0,'queue_limit':2},'audio_synthesis_type':'none'})
    def requested(keyword,*_):
        assert response.closed, 'old owned response must close before the next download'
        calls.append(keyword);return '/tmp/viewer.mp3',keyword
    service=SongRequests(config,audio,resolver=requested,recommender=Daily())
    service.start()
    try:
        assert entered.wait(1)
        began=time.monotonic();service.request('let me go','观众')
        assert time.monotonic()-began<.1, 'control must not wait for a blocked network read'
        deadline=time.monotonic()+.5
        while not played and time.monotonic()<deadline:time.sleep(.005)
        assert [item['song_title'] for item in played]==['let me go']
        assert calls==['recommendation','let me go'] and not stops
        assert not list(tmp_path.iterdir()) and service.daily.failures==0
    finally:
        writer.close();reader.close();service.close()
    assert not service.worker.is_alive()


def test_cancel_before_recommendation_open_does_not_start_a_network_attempt(monkeypatch):
    from utils import netease_music as module
    cancel=module.RecommendationDownload();cancel.cancel()
    monkeypatch.setattr(module.urllib.request,'build_opener',lambda *_:pytest.fail('no cancelled network attempt'))
    with pytest.raises(module.NeteaseError,match='^推荐曲下载已取消。$'):
        module._http_get('https://m1.music.126.net/test.mp3',{},cancel=cancel)


def test_recommendation_cancel_during_cache_write_removes_only_its_unfinished_file(monkeypatch,tmp_path):
    from utils import netease_music as module
    cancel=module.RecommendationDownload();attempts=[]
    monkeypatch.setattr(module,'_read_music_u',lambda:'SYNTHETIC_MEMBER')
    monkeypatch.setattr(module,'_account_url',lambda *_a,**_kw:'https://m1.music.126.net/test.mp3')
    def downloaded(*_a,**_kw):
        attempts.append(True);return b'ID3'+b'x'*module.MIN_AUDIO_BYTES
    monkeypatch.setattr(module,'_download_audio',downloaded)
    create=module.tempfile.mkstemp
    def cancelled_file(*args,**kwargs):
        result=create(*args,**kwargs);cancel.cancel();return result
    monkeypatch.setattr(module.tempfile,'mkstemp',cancelled_file)
    keep=tmp_path/'other-request.mp3';keep.write_bytes(b'preserve other song')
    with pytest.raises(module.NeteaseError,match='^推荐曲下载已取消。$'):
        module._download_candidate({'id':1,'name':'推荐曲','artists':[]},tmp_path,cancel=cancel)
    assert attempts==[True] and list(tmp_path.iterdir())==[keep]
    assert keep.read_bytes()==b'preserve other song'
