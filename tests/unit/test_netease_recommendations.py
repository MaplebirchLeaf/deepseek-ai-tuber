"""Daily member recommendations with fake HTTP and owner-private metadata only."""
import json

import pytest

from utils import netease_recommendations as daily


def song(identifier=1):
    return {'id': identifier, 'name': '推荐曲', 'ar': [{'name': '歌手'}], 'private_cookie': 'must-not-persist'}


def service(tmp_path, monkeypatch, fetch):
    monkeypatch.setattr(daily, '_member_key', lambda: 'a'*64)
    clock = [1000.0]
    value = daily.DailyRecommendations(cache=tmp_path/'private/daily.json', fetch=fetch,
                                       clock=lambda: clock[0], day=lambda:'2026-11-04')
    return value, clock


def test_one_list_per_day_rotates_and_persists_only_projected_metadata(tmp_path, monkeypatch):
    calls = []
    value, _ = service(tmp_path, monkeypatch, lambda: calls.append(True) or [song(1), song(2)])
    assert [value.next_song()['id'] for _ in range(3)] == [1, 2, 1]
    assert calls == [True]
    raw = value.cache.read_text()
    assert 'must-not-persist' not in raw
    assert value.cache.stat().st_mode & 0o777 == 0o600
    assert value.cache.parent.stat().st_mode & 0o777 == 0o700
    second, _ = service(tmp_path, monkeypatch, lambda: pytest.fail('same-day cache refetched'))
    assert second.next_song()['id'] == 2


def test_failures_back_off_with_one_fifteen_minute_probe_and_survive_restart(tmp_path, monkeypatch):
    calls = []
    def fail(): calls.append(True); raise daily.NeteaseError('网络暂不可用')
    value, clock = service(tmp_path, monkeypatch, fail)
    for wait in [0, 120, 240]:
        clock[0] += wait
        with pytest.raises(daily.NeteaseError): value.next_song()
        for _ in range(3):
            with pytest.raises(daily.NeteaseError): value.next_song()
    assert len(calls) == 3
    second, second_clock = service(tmp_path, monkeypatch, lambda: pytest.fail('backoff lost on restart'))
    second_clock[0]=clock[0]+899.1
    assert second.status()['retry_seconds']==0  # No state is loaded by read-only status.
    with pytest.raises(daily.NeteaseError): second.next_song()
    assert second.status()['retry_seconds']==1 and second.status()['blocked_today'] is False
    clock[0] += 900
    with pytest.raises(daily.NeteaseError): value.next_song()
    assert len(calls) == 4
    for _ in range(5):
        with pytest.raises(daily.NeteaseError): value.next_song()
    assert len(calls)==4
    assert value.status()['retry_seconds']==900


def test_successful_requested_playback_clears_saved_backoff_without_fetching(tmp_path, monkeypatch):
    value, _ = service(tmp_path, monkeypatch, lambda: (_ for _ in ()).throw(daily.NeteaseError('网络暂不可用')))
    with pytest.raises(daily.NeteaseError):value.next_song()
    second, _ = service(tmp_path, monkeypatch, lambda:pytest.fail('success notification must not fetch'))
    second.succeeded()
    assert second.status()['failures']==0 and second.status()['retry_seconds']==0


def test_unplayable_candidate_is_removed_without_marking_other_tracks_failed(tmp_path, monkeypatch):
    value, clock = service(tmp_path, monkeypatch, lambda:[song(1),song(2)])
    assert value.next_song()['id']==1
    value.skip_unavailable(1)
    assert value.status()=={'cached_songs':1,'failures':0,'retry_seconds':2,'blocked_today':False}
    with pytest.raises(daily.NeteaseError):value.next_song()
    clock[0]+=2
    assert value.next_song()['id']==2
    second, second_clock = service(tmp_path, monkeypatch, lambda:pytest.fail('discarded daily track was refetched'))
    second_clock[0]=clock[0]
    assert second.next_song()['id']==2


def test_exhausted_daily_list_does_not_spin_or_refetch_until_the_next_day(tmp_path, monkeypatch):
    value, clock = service(tmp_path, monkeypatch, lambda:[song(1)])
    value.next_song();value.skip_unavailable(1)
    clock[0]+=10000
    assert value.status()['blocked_today'] is True
    with pytest.raises(daily.NeteaseError,match='手动点歌'):value.next_song()
    second, _ = service(tmp_path, monkeypatch, lambda:pytest.fail('unplayable list was refetched'))
    with pytest.raises(daily.NeteaseError):second.next_song()
    second.day=lambda:'2026-11-05'
    second.fetch=lambda:[song(2)]
    assert second.next_song()['id']==2


@pytest.mark.parametrize('schema',[1,2])
def test_cache_schema_upgrade_keeps_the_real_failure_backoff(tmp_path, monkeypatch, schema):
    value, clock = service(tmp_path, monkeypatch, lambda:[song(1)])
    value.next_song();value.failed()
    saved=json.loads(value.cache.read_text());saved['schema']=schema;saved.pop('source',None)
    if schema==1:saved.pop('exhausted')
    value.cache.write_text(json.dumps(saved))
    second, _ = service(tmp_path, monkeypatch, lambda:pytest.fail('migration fetched instead of retaining backoff'))
    with pytest.raises(daily.NeteaseError):second.next_song()
    assert second.status()['failures']==1 and second.status()['retry_seconds']==120


def test_missing_credentials_are_rate_limited_without_a_loaded_state_or_network(tmp_path, monkeypatch):
    value, clock=service(tmp_path,monkeypatch,lambda:pytest.fail('credentials missing: no network'))
    calls=[]
    def missing():calls.append(True);raise daily.NeteaseError('缺少本机登录态')
    monkeypatch.setattr(daily,'_member_key',missing)
    for _ in range(10):
        with pytest.raises(daily.NeteaseError):value.next_song()
    assert calls==[True] and value.status()['retry_seconds']==120
    clock[0]+=120
    with pytest.raises(daily.NeteaseError):value.next_song()
    assert len(calls)==2 and value.status()['retry_seconds']==240
    monkeypatch.setattr(daily,'_member_key',lambda:'a'*64)
    value.succeeded()  # A real successful request may wake recommendations early.
    assert value.status()['retry_seconds']==0 and value.status()['failures']==0


def test_failed_cache_write_delays_the_next_attempt_instead_of_spinning(tmp_path, monkeypatch):
    calls=[]
    value,_=service(tmp_path,monkeypatch,lambda:calls.append(True) or [song(1)])
    def fail():raise daily.NeteaseError('推荐缓存无法保存')
    monkeypatch.setattr(value,'_save',fail)
    for _ in range(10):
        with pytest.raises(daily.NeteaseError):value.next_song()
    assert calls==[True]
    assert value.status()['failures']==1 and value.status()['retry_seconds']==120


def test_real_non_directory_cache_parent_gets_one_backoff_without_spin(tmp_path, monkeypatch):
    calls=[]
    value,_=service(tmp_path,monkeypatch,lambda:calls.append(True) or [song(1)])
    value.cache.parent.write_text('ordinary file, not a directory')
    for _ in range(10):
        with pytest.raises(daily.NeteaseError,match='退避|缓存无法保存'):value.next_song()
    assert calls==[True]
    assert value.status()['failures']==1 and value.status()['retry_seconds']==120


def test_changed_member_never_reuses_another_accounts_cached_list(tmp_path, monkeypatch):
    first, _ = service(tmp_path, monkeypatch, lambda:[song(1)])
    first.next_song()
    monkeypatch.setattr(daily, '_member_key', lambda: 'b'*64)
    second = daily.DailyRecommendations(cache=first.cache, fetch=lambda:[song(2)],
                                       clock=lambda:1000, day=lambda:'2026-11-04')
    assert second.next_song()['id'] == 2


def test_daily_wire_sends_cookie_only_to_fixed_member_endpoint(monkeypatch):
    monkeypatch.setattr(daily, '_read_music_u', lambda:'fake-member-cookie')
    monkeypatch.setattr(daily, '_weapi', lambda body: b'fixed-encrypted-body')
    calls=[]
    def post(url, headers, payload):
        calls.append((url, headers, payload))
        return {'code':200,'data':{'dailySongs':[song()]}}
    monkeypatch.setattr(daily, '_post', post)
    result = daily.fetch_daily_recommendations()
    assert result[0]['id'] == 1
    assert calls[0][0] == 'https://music.163.com/weapi/v3/discovery/recommend/songs'
    assert calls[0][1]['Cookie'].startswith('MUSIC_U=fake-member-cookie;')
    assert calls[0][2] == b'fixed-encrypted-body'


def test_popular_list_uses_only_the_fixed_official_chart_without_a_cookie(monkeypatch):
    monkeypatch.setattr(daily, '_read_music_u', lambda: pytest.fail('public chart must not read credentials'))
    calls=[]
    def get(url, headers, timeout):
        calls.append((url,headers,timeout))
        return json.dumps({'code':200,'result':{'id':3778678,'tracks':[song()]}}).encode(), 'application/json'
    monkeypatch.setattr(daily, '_http_get', get)
    assert daily.fetch_popular_recommendations()[0]['id']==1
    assert calls==[('https://music.163.com/api/playlist/detail?id=3778678',daily.HEADERS,10)]
    assert not any(key.lower()=='cookie' for key in calls[0][1])


@pytest.mark.parametrize('response',[{'code':405},{'code':200,'result':[]},
                                     {'code':200,'result':{'id':123,'tracks':[song()]}}])
def test_popular_never_uses_an_error_or_different_playlist(monkeypatch,response):
    monkeypatch.setattr(daily,'_http_get',lambda *_:(json.dumps(response).encode(),'application/json'))
    with pytest.raises(daily.NeteaseError,match='热歌榜'):daily.fetch_popular_recommendations()


def test_popular_cache_does_not_reuse_daily_tracks_even_at_an_explicit_shared_path(tmp_path, monkeypatch):
    first,_=service(tmp_path,monkeypatch,lambda:[song(1)])
    first.next_song()
    popular=daily.DailyRecommendations(cache=first.cache, source='popular', fetch=lambda:[song(2)],
                                      clock=lambda:1000, day=lambda:'2026-11-04')
    assert popular.next_song()['id']==2
    assert json.loads(popular.cache.read_text())['source']=='popular'
    restored=daily.DailyRecommendations(cache=first.cache, fetch=lambda:[song(3)],
                                       clock=lambda:1000, day=lambda:'2026-11-04')
    assert restored.next_song()['id']==3


def test_default_popular_cache_is_separate_and_old_schema_cannot_be_used_as_popular(tmp_path, monkeypatch):
    assert daily.DailyRecommendations(source='popular').cache.name=='popular-recommendations.json'
    first,_=service(tmp_path,monkeypatch,lambda:[song(1)])
    first.next_song()
    saved=json.loads(first.cache.read_text());saved['schema']=2;saved.pop('source',None)
    first.cache.write_text(json.dumps(saved))
    popular=daily.DailyRecommendations(cache=first.cache,source='popular',fetch=lambda:[song(2)],
                                      clock=lambda:1000,day=lambda:'2026-11-04')
    assert popular.next_song()['id']==2


@pytest.mark.parametrize('source',['https://untrusted.invalid/list','',True,{},['popular']])
def test_unknown_auto_music_source_is_rejected_before_network(source):
    with pytest.raises(daily.NeteaseError):daily.DailyRecommendations(source=source)


@pytest.mark.parametrize('response', [{'code':301}, {'code':405}, {'code':200,'data':[]},
                                     {'code':200,'data':{'dailySongs':[{'id':True,'name':'bad'}]}}])
def test_invalid_auth_or_metadata_has_no_fallback_or_private_error(monkeypatch, response):
    monkeypatch.setattr(daily, '_read_music_u', lambda:'fake')
    monkeypatch.setattr(daily, '_weapi', lambda body:b'fixture')
    monkeypatch.setattr(daily, '_post', lambda *args:response)
    with pytest.raises(daily.NeteaseError) as error:daily.fetch_daily_recommendations()
    assert 'fake' not in str(error.value)
