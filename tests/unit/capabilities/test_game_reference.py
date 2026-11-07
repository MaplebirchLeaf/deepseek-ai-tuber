"""One fake-only Wiki worker; no providers, game input, or real network."""
import os
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from capabilities.executor import CapabilityRejected
from capabilities.game_reference import GameReference, ReferenceScope


SCOPE = ReferenceScope('boot-A', 3, 7, 'game-session-A')


class FakeWiki:
    def __init__(self):
        self.calls = []
        self.started, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.error = None
        self.result = {'ok': True, 'title': '交易规则', 'revision': 42,
                       'source_url': 'https://wiki.biligame.com/probablystolen/example',
                       'excerpt': '玩家参考，不能替代当前画面。'}

    def execute(self, name, args):
        self.calls.append((name, args))
        self.started.set()
        assert self.release.wait(3), 'test must release fake HTTP'
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def reference():
    wiki, clock = FakeWiki(), [10.0]
    value = GameReference(wiki=wiki, clock=lambda: clock[0])
    value.reset(SCOPE)
    try:
        yield value, wiki, clock
    finally:
        wiki.release.set()
        value.close()
        value._worker.join(1)
        assert not value._worker.is_alive()


def ready(value, scope=SCOPE):
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        result = value.snapshot(scope)
        if result['status'] == 'ready':
            return result
        time.sleep(.001)
    pytest.fail('fake reference did not finish')


def test_import_does_not_start_threads_network_or_runtime_imports():
    script = """
import threading, sys
before = {t.ident for t in threading.enumerate()}
import capabilities.game_reference
assert {t.ident for t in threading.enumerate()} == before
for name in ('capabilities.live', 'capabilities.stdio', 'utils.audio', 'utils.game_agent', 'openai'):
    assert name not in sys.modules, name
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[3] / 'src'))
    result = subprocess.run([sys.executable, '-c', script], env=env,
                            capture_output=True, text=True, timeout=3)
    assert result.returncode == 0, result.stderr


def test_submit_and_busy_return_without_waiting_for_the_only_daemon(reference):
    value, wiki, _ = reference
    wiki.release.clear()
    started = time.monotonic()
    first = value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    assert first['status'] == 'queued' and time.monotonic() - started < .25
    assert wiki.started.wait(1)
    worker = value._worker
    for _ in range(20):
        assert value.request(SCOPE, 'game_wiki_search', {'query': '顾客'})['status'] == 'busy'
        assert value._worker is worker
    assert worker.daemon and len(wiki.calls) == 1
    assert value.snapshot(SCOPE)['status'] == 'pending'
    wiki.release.set()
    result = ready(value)
    assert result['request_id'] == first['request_id']
    assert result['result']['revision'] == 42
    assert result['result']['source_url'] == wiki.result['source_url']
    for item in (first, result, result['result']):
        assert item['untrusted'] and item['reference_only'] and item['not_for_broadcast']


def test_result_is_copied_and_next_request_drops_previous_snapshot(reference):
    value, wiki, _ = reference
    args = {'title': '交易规则'}
    value.request(SCOPE, 'game_wiki_read', args)
    args['title'] = 'caller mutation'
    result = ready(value)
    assert wiki.calls == [('game_wiki_read', {'title': '交易规则'})]
    result['result']['excerpt'] = 'caller mutation'
    assert value.snapshot(SCOPE)['result']['excerpt'] != 'caller mutation'
    wiki.release.clear()
    assert value.request(SCOPE, 'game_wiki_search', {'query': '顾客'})['status'] == 'queued'
    assert value.snapshot(SCOPE)['status'] == 'pending'
    assert 'result' not in value.snapshot(SCOPE)


@pytest.mark.parametrize('field,value', [('boot_id', 'boot-B'), ('runtime_epoch', 4),
                                        ('game_generation', 8), ('session_id', 'game-session-B')])
def test_each_scope_component_fences_snapshots_and_admission(reference, field, value):
    service, _, _ = reference
    other = ReferenceScope(**{**SCOPE.__dict__, field: value})
    service.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    ready(service)
    assert service.snapshot(other)['status'] == 'stale_context'
    assert service.request(other, 'game_wiki_read', {'title': '交易规则'})['status'] == 'stale_context'
    assert service.snapshot(SCOPE)['status'] == 'ready'


def test_ttl_starts_at_submission_and_old_http_result_is_discarded(reference):
    value, wiki, clock = reference
    wiki.release.clear()
    value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    assert wiki.started.wait(1)
    clock[0] += GameReference.TTL_SECONDS
    assert value.snapshot(SCOPE)['status'] == 'empty'
    assert value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})['status'] == 'busy'
    wiki.release.set()
    deadline = time.monotonic() + 1
    while value._job is not None and time.monotonic() < deadline:
        time.sleep(.001)
    assert value.snapshot(SCOPE)['status'] == 'empty'
    assert value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})['status'] == 'queued'
    ready(value)
    clock[0] += GameReference.TTL_SECONDS
    assert value.snapshot(SCOPE)['status'] == 'empty'


@pytest.mark.parametrize('new_scope', [None, SCOPE,
                                      ReferenceScope('boot-A', 4, 8, 'game-session-B')])
def test_reset_revokes_late_results_without_replacing_busy_worker(reference, new_scope):
    value, wiki, _ = reference
    wiki.release.clear()
    value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    assert wiki.started.wait(1)
    worker = value._worker
    value.reset(new_scope)
    assert value.snapshot(new_scope or SCOPE)['status'] in ('empty', 'stale_context')
    if new_scope:
        assert value.request(new_scope, 'game_wiki_read', {'title': '交易规则'})['status'] == 'busy'
    wiki.release.set()
    deadline = time.monotonic() + 1
    while value._job is not None and time.monotonic() < deadline:
        time.sleep(.001)
    assert value.snapshot(new_scope or SCOPE)['status'] in ('empty', 'stale_context')
    assert value._worker is worker and len(wiki.calls) == 1


def test_close_is_nonblocking_and_never_publishes_or_restarts(reference):
    value, wiki, _ = reference
    wiki.release.clear()
    value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    assert wiki.started.wait(1)
    started = time.monotonic()
    value.close()
    assert time.monotonic() - started < .25 and value._worker.is_alive()
    assert value.snapshot(SCOPE)['status'] == 'closed'
    value.reset(SCOPE)
    assert value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})['status'] == 'closed'
    wiki.release.set()
    value._worker.join(1)
    assert value.snapshot(SCOPE)['status'] == 'closed' and len(wiki.calls) == 1


@pytest.mark.parametrize('name,args', [
    ('game_wiki_read', {'title': 'https://example.com'}),
    ('game_wiki_search', {'query': 'Special:UserLogin'}),
    ('game_wiki_read', {'title': '..'}),
    ('game_wiki_read', {'title': '交易\n规则'}),
    ('game_wiki_read', {'title': 'a' * 81}),
    ('game_wiki_read', {'title': '交易规则', 'url': 'https://example.com'}),
    ('game_wiki_search', {'title': '交易规则'}),
    ('game_observe', {}),
])
def test_only_existing_query_title_whitelist_is_accepted(reference, name, args):
    value, wiki, _ = reference
    with pytest.raises(CapabilityRejected, match='invalid_reference_request'):
        value.request(SCOPE, name, args)
    assert wiki.calls == [] and value.snapshot(SCOPE)['status'] == 'empty'


@pytest.mark.parametrize('field,invalid', [('boot_id', ''), ('runtime_epoch', True),
                                          ('game_generation', 0), ('session_id', 'bad/session')])
def test_scope_is_validated_without_rebinding(field, invalid):
    with pytest.raises(CapabilityRejected, match='invalid_reference_scope'):
        ReferenceScope(**{**SCOPE.__dict__, field: invalid})


def test_unexpected_wiki_failure_is_bounded_and_next_request_still_works(reference):
    value, wiki, _ = reference
    wiki.error = RuntimeError('private transport data')
    value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    failed = ready(value)
    assert failed['result']['status'] == 'unavailable'
    assert 'private transport' not in str(failed)
    wiki.error = None
    value.request(SCOPE, 'game_wiki_search', {'query': '顾客'})
    assert ready(value)['result']['ok'] and len(wiki.calls) == 2


def test_reset_retains_same_wiki_budget_and_cache_object(reference):
    value, wiki, _ = reference
    value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    ready(value)
    value.reset(None)
    value.reset(SCOPE)
    assert value._wiki is wiki
    value.request(SCOPE, 'game_wiki_search', {'query': '顾客'})
    ready(value)
    assert len(wiki.calls) == 2


def test_reset_before_worker_takes_queue_never_starts_cancelled_lookup(reference):
    value, wiki, _ = reference
    with value._condition:
        value.request(SCOPE, 'game_wiki_read', {'title': '旧请求'})
        value.reset(None)
        value.reset(SCOPE)
        assert value.request(SCOPE, 'game_wiki_search', {'query': '新请求'})['status'] == 'queued'
    ready(value)
    assert wiki.calls == [('game_wiki_search', {'query': '新请求'})]


def test_concurrent_callers_share_one_slot_and_worker(reference):
    value, wiki, _ = reference
    wiki.release.clear()
    barrier, results = threading.Barrier(13), []
    def submit():
        barrier.wait(timeout=1)
        results.append(value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})['status'])
    callers = [threading.Thread(target=submit) for _ in range(12)]
    try:
        for caller in callers:
            caller.start()
        barrier.wait(timeout=1)
        for caller in callers:
            caller.join(1)
        assert not any(caller.is_alive() for caller in callers)
        assert results.count('queued') == 1 and results.count('busy') == 11
        assert wiki.started.wait(1) and len(wiki.calls) == 1
    finally:
        wiki.release.set()
        for caller in callers:
            caller.join(1)


def test_new_scope_can_use_same_worker_after_old_http_finishes(reference):
    value, wiki, _ = reference
    wiki.release.clear()
    first = value.request(SCOPE, 'game_wiki_read', {'title': '旧请求'})
    assert wiki.started.wait(1)
    new_scope = ReferenceScope('boot-B', 10, 11, 'game-session-B')
    value.reset(new_scope)
    wiki.release.set()
    deadline = time.monotonic() + 1
    while value._job is not None and time.monotonic() < deadline:
        time.sleep(.001)
    assert value.snapshot(new_scope)['status'] == 'empty'
    next_request = value.request(new_scope, 'game_wiki_search', {'query': '顾客'})
    assert next_request['status'] == 'queued' and next_request['request_id'] > first['request_id']
    assert ready(value, new_scope)['arguments'] == {'query': '顾客'}
    assert value.snapshot(SCOPE)['status'] == 'stale_context'


def test_non_dict_result_cannot_kill_worker_or_become_untrusted_state(reference):
    value, wiki, _ = reference
    wiki.result = ['unexpected response']
    value.request(SCOPE, 'game_wiki_read', {'title': '交易规则'})
    result = ready(value)
    assert result['result']['status'] == 'invalid_response'
    assert value._worker.is_alive()


LOCAL_VERSION = 'probably-stolen-100-rev12:d9abc029'


def local_guide(tmp_path, **changes):
    data = {'schema_version': 1, 'game_version': LOCAL_VERSION, 'sections': [
        {'title': '本地交易方向', 'keywords': ['交易', '买卖'],
         'text': '顾客买货时玩家卖出，供货时先读对话；以当前画面核验。'},
        {'title': '本地外观检查', 'keywords': ['外观检查', '质检'], 'text': '检验步骤。' * 400},
        {'title': '本地交易报价', 'keywords': ['交易'], 'text': '读本轮真实报价。'},
        {'title': '本地交易复核', 'keywords': ['交易'], 'text': '下一轮观察现金和所有权。'}]}
    data.update(changes)
    path = tmp_path / 'reference.json'
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


@pytest.fixture
def local_reference(tmp_path):
    wiki, clock = FakeWiki(), [10.0]
    value = GameReference(wiki=wiki, clock=lambda: clock[0], reference_path=local_guide(tmp_path))
    value.reset(SCOPE)
    try:
        yield value, wiki, clock
    finally:
        wiki.release.set()
        value.close()
        value._worker.join(1)
        assert not value._worker.is_alive()


def test_failed_online_search_returns_explicit_local_titles_then_exact_read_without_retry(local_reference):
    value, wiki, _ = local_reference
    wiki.result = {'ok': False, 'status': 'unavailable'}
    value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
    result = ready(value)['result']
    assert result['ok'] and result['source_kind'] == 'verified_local_guide'
    assert result['source_version'] == LOCAL_VERSION and result['online_status'] == 'unavailable'
    assert len(result['results']) == 3
    assert all(item['title'].startswith('本地') for item in result['results'])
    title = result['results'][0]['title']
    value.request(SCOPE, 'game_wiki_read', {'title': title})
    read = ready(value)['result']
    assert read['title'] == title and read['excerpt'] and read['excerpt_only']
    assert len(wiki.calls) == 1
    for item in [result, read]:
        assert item['untrusted'] and item['reference_only'] and item['not_for_broadcast']
        assert 'source_url' not in item and str(Path('/tmp')) not in str(item)


def test_exact_local_title_never_uses_network_and_excerpt_is_bounded(local_reference):
    value, wiki, _ = local_reference
    value.request(SCOPE, 'game_wiki_read', {'title': '本地外观检查'})
    result = ready(value)['result']
    assert result['ok'] and len(result['excerpt']) == 1200
    assert result['online_status'] == 'not_attempted' and wiki.calls == []


def test_successful_online_reference_does_not_switch_to_local_or_renew_wiki(local_reference):
    value, wiki, _ = local_reference
    value.request(SCOPE, 'game_wiki_read', {'title': '在线交易规则'})
    assert ready(value)['result']['source_url'] == wiki.result['source_url']
    value.request(SCOPE, 'game_wiki_search', {'query': '顾客'})
    assert ready(value)['result']['ok'] and len(wiki.calls) == 2
    assert value._online_status is None


def test_successful_but_empty_online_search_uses_local_guide_without_further_http(local_reference):
    value, wiki, _ = local_reference
    wiki.result = {'ok': True, 'results': []}
    value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
    result = ready(value)['result']
    assert result['ok'] and result['results']
    assert result['source_kind'] == 'verified_local_guide'
    assert result['source_version'] == LOCAL_VERSION and result['online_status'] == 'not_found'
    title = result['results'][0]['title']
    value.request(SCOPE, 'game_wiki_read', {'title': title})
    article = ready(value)['result']
    assert article['ok'] and article['title'] == title and article['excerpt']
    value.request(SCOPE, 'game_wiki_search', {'query': '外观检查'})
    assert ready(value)['result']['source_kind'] == 'verified_local_guide'
    assert len(wiki.calls) == 1


def test_empty_online_search_without_configured_local_guide_keeps_original_response(reference):
    value, wiki, _ = reference
    wiki.result = {'ok': True, 'results': []}
    value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
    result = ready(value)['result']
    assert result['ok'] and result['results'] == []
    assert 'source_kind' not in result and value._online_status is None


def test_nonempty_online_search_is_retained_with_local_guide_configured(local_reference):
    value, wiki, _ = local_reference
    wiki.result = {'ok': True, 'results': [{'title': '在线交易规则', 'snippet': '在线摘录'}]}
    value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
    result = ready(value)['result']
    assert result['results'] == wiki.result['results']
    assert 'source_kind' not in result and value._online_status is None


@pytest.mark.parametrize('status', ['unavailable', 'blocked', 'request_limit', 'rate_limited',
                                    'not_found', 'invalid_response', 'private failure', None, []])
def test_first_online_failure_is_a_fixed_status_and_stops_all_later_network(local_reference, status):
    value, wiki, _ = local_reference
    wiki.result = {'ok': False, 'status': status, 'error': 'private transport detail'}
    for _ in range(2):
        value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
        result = ready(value)['result']
        assert result['ok'] and result['source_kind'] == 'verified_local_guide'
        expected = status if isinstance(status, str) and status in {
            'unavailable', 'blocked', 'request_limit', 'rate_limited',
            'not_found', 'invalid_response'} else 'unavailable'
        assert result['online_status'] == expected
        assert 'private' not in str(result)
    assert len(wiki.calls) == 1


def test_offline_unknown_titles_and_topics_do_not_invent_answers_or_retry_after_reset(local_reference):
    value, wiki, _ = local_reference
    wiki.error = RuntimeError('private transport detail')
    value.request(SCOPE, 'game_wiki_search', {'query': '外观检查'})
    assert ready(value)['result']['ok']
    worker = value._worker
    value.reset(None)
    value.reset(SCOPE)
    for name, args in [('game_wiki_read', {'title': '未知本地标题'}),
                       ('game_wiki_search', {'query': '不存在的主题'})]:
        value.request(SCOPE, name, args)
        result = ready(value)['result']
        assert not result['ok'] and result['status'] == 'not_found'
        assert 'excerpt' not in result and 'private transport' not in str(result)
    assert value._wiki is wiki and value._worker is worker and len(wiki.calls) == 1


def test_local_fallback_keeps_original_scope_ttl_and_single_busy_worker(local_reference):
    value, wiki, clock = local_reference
    wiki.result = {'ok': False, 'status': 'blocked'}
    wiki.release.clear()
    value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
    assert wiki.started.wait(1)
    assert value.request(SCOPE, 'game_wiki_read', {'title': '本地交易方向'})['status'] == 'busy'
    value.reset(SCOPE)
    wiki.release.set()
    deadline = time.monotonic() + 1
    while value._job is not None and time.monotonic() < deadline:
        time.sleep(.001)
    assert value.snapshot(SCOPE)['status'] == 'empty'
    value.request(SCOPE, 'game_wiki_read', {'title': '本地交易方向'})
    assert ready(value)['result']['online_status'] == 'blocked'
    clock[0] += GameReference.TTL_SECONDS
    assert value.snapshot(SCOPE)['status'] == 'empty'
    other = ReferenceScope('boot-B', 4, 8, 'game-session-B')
    assert value.snapshot(other)['status'] == 'stale_context'
    assert len(wiki.calls) == 1


@pytest.mark.parametrize('change', [
    {'schema_version': True}, {'schema_version': 2}, {'game_version': 'other-version'},
    {'extra': 'field'}, {'sections': []},
    {'sections': [{'title': '本地交易方向', 'keywords': ['交易'], 'text': ''}]},
    {'sections': [{'title': '../secret', 'keywords': ['交易'], 'text': 'bad'}]},
    {'sections': [{'title': '本地交易方向', 'keywords': '交易', 'text': 'bad'}]},
])
def test_invalid_or_foreign_local_files_never_become_answers_or_expose_paths(tmp_path, change):
    path = local_guide(tmp_path, **change)
    wiki = FakeWiki()
    wiki.result = {'ok': False, 'status': 'unavailable'}
    value = GameReference(wiki=wiki, reference_path=path)
    value.reset(SCOPE)
    try:
        for _ in range(2):
            value.request(SCOPE, 'game_wiki_search', {'query': '交易'})
            result = ready(value)['result']
            assert not result['ok'] and 'results' not in result and 'excerpt' not in result
            assert str(path) not in str(result) and 'verified_local_guide' not in str(result)
        assert len(wiki.calls) == 1
    finally:
        value.close()
        value._worker.join(1)


@pytest.mark.parametrize('kind', ['symlink', 'directory', 'fifo', 'oversize', 'invalid_json'])
def test_only_bounded_regular_nofollow_local_files_are_loaded(tmp_path, kind):
    target = local_guide(tmp_path)
    path = tmp_path / 'input'
    if kind == 'symlink':
        path.symlink_to(target)
    elif kind == 'directory':
        path.mkdir()
    elif kind == 'fifo':
        os.mkfifo(path)
    elif kind == 'oversize':
        path.write_bytes(b' ' * (32768 + 1))
    else:
        path.write_text('{', encoding='utf-8')
    wiki = FakeWiki()
    wiki.result = {'ok': False, 'status': 'unavailable'}
    value = GameReference(wiki=wiki, reference_path=path)
    value.reset(SCOPE)
    try:
        value.request(SCOPE, 'game_wiki_read', {'title': '本地交易方向'})
        result = ready(value)['result']
        assert not result['ok'] and 'excerpt' not in result and str(path) not in str(result)
    finally:
        value.close()
        value._worker.join(1)


@pytest.mark.parametrize('kind', ['duplicate_field', 'duplicate_title', 'non_string_keyword',
                                    'unknown_section_field', 'missing', 'bad_utf8'])
def test_ambiguous_or_missing_local_documents_do_not_partially_load(tmp_path, kind):
    path = local_guide(tmp_path)
    data = json.loads(path.read_text(encoding='utf-8'))
    if kind == 'duplicate_field':
        path.write_text('{"schema_version":1,' + path.read_text(encoding='utf-8')[1:], encoding='utf-8')
    elif kind == 'missing':
        path.unlink()
    elif kind == 'bad_utf8':
        path.write_bytes(b'\xff')
    else:
        if kind == 'duplicate_title':
            data['sections'].append(data['sections'][0])
        elif kind == 'non_string_keyword':
            data['sections'][0]['keywords'] = [None]
        else:
            data['sections'][0]['path'] = '/private/file'
        path.write_text(json.dumps(data), encoding='utf-8')
    wiki = FakeWiki()
    wiki.result = {'ok': False, 'status': 'unavailable'}
    value = GameReference(wiki=wiki, reference_path=path)
    value.reset(SCOPE)
    try:
        value.request(SCOPE, 'game_wiki_read', {'title': '本地交易方向'})
        result = ready(value)['result']
        assert not result['ok'] and 'excerpt' not in result and 'source_kind' not in result
    finally:
        value.close()
        value._worker.join(1)
