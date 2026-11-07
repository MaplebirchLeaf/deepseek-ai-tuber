# SPDX-License-Identifier: GPL-3.0-only
"""A single asynchronous game-reference slot, separate from input and speech.

The trusted adapter owns one instance and calls reset on lifecycle changes.
Cancellation revokes publication; an HTTP request already in progress keeps the
only worker occupied until it returns. Reset never renews Wiki budgets or cache.
Importing this module starts no threads or network requests.
"""
from copy import deepcopy
from dataclasses import dataclass, field
import json
import os
import re
import stat
import threading
import time

from capabilities.executor import CapabilityRejected
from utils.game_wiki import GameWiki


LOCAL_GAME_VERSION = 'probably-stolen-100-rev12:d9abc029'
_ONLINE_FAILURES = {'blocked', 'unavailable', 'request_limit', 'rate_limited',
                    'not_found', 'invalid_response'}


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_reference_field')
        result[key] = value
    return result


def _local_sections(path):
    """Only the trusted constructor supplies this path; never return it as data."""
    if path is None:
        return {}
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 32768:
                return {}
            raw = stream.read(32769)
        if len(raw) > 32768:
            return {}
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields)
        if (type(data) is not dict or set(data) != {'schema_version', 'game_version', 'sections'}
                or type(data['schema_version']) is not int or data['schema_version'] != 1
                or data['game_version'] != LOCAL_GAME_VERSION
                or type(data['sections']) is not list or not 1 <= len(data['sections']) <= 32):
            return {}
        sections = {}
        for item in data['sections']:
            if (type(item) is not dict or set(item) != {'title', 'keywords', 'text'}
                    or GameWiki._term(item['title']) != item['title']
                    or item['title'] in sections or type(item['keywords']) is not list
                    or not 1 <= len(item['keywords']) <= 16
                    or any(GameWiki._term(word) != word or len(word) > 40
                           for word in item['keywords'])
                    or not isinstance(item['text'], str) or not item['text'].strip()
                    or any(ord(ch) < 32 and ch not in '\n\r\t' for ch in item['text'])):
                return {}
            sections[item['title']] = (tuple(item['keywords']), item['text'].strip())
        return sections
    except (OSError, ValueError, TypeError, UnicodeError):
        return {}


@dataclass(frozen=True)
class ReferenceScope:
    boot_id: str = field(repr=False)
    runtime_epoch: int
    game_generation: int
    session_id: str = field(repr=False)

    def __post_init__(self):
        identifiers = (self.boot_id, self.session_id)
        if (any(not isinstance(value, str)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value)
                for value in identifiers)
                or type(self.runtime_epoch) is not int or not 0 <= self.runtime_epoch < 2**64
                or type(self.game_generation) is not int or not 0 < self.game_generation < 2**64):
            raise CapabilityRejected('invalid_reference_scope')


@dataclass(frozen=True)
class _Request:
    scope: ReferenceScope
    revision: int
    request_id: int
    name: str
    args: dict = field(repr=False)
    expires: float


class GameReference:
    """Nonblocking request/snapshot API; results are untrusted reference text.

    request accepts only GameWiki's exact search/query and read/title contracts.
    snapshot never consumes results and only exposes the current scope for 60s
    after submission. close is terminal and does not wait for slow HTTP cleanup.
    """
    TTL_SECONDS = 60.0

    def __init__(self, *, wiki=None, clock=time.monotonic, reference_path=None):
        self._wiki = wiki if wiki is not None else GameWiki()
        self._local_enabled = reference_path is not None
        self._sections = _local_sections(reference_path)
        self._online_status = None
        self._clock = clock
        self._condition = threading.Condition()
        self._scope = None
        self._revision = 0
        self._sequence = 0
        self._closed = False
        self._pending = self._job = self._result = None
        self._worker = threading.Thread(target=self._run, name='game-reference', daemon=True)
        self._worker.start()

    @staticmethod
    def _scope_check(scope):
        if type(scope) is not ReferenceScope:
            raise CapabilityRejected('invalid_reference_scope')

    @staticmethod
    def _response(status, **fields):
        return {'ok': status not in ('busy', 'stale_context', 'closed'), 'status': status,
                **fields, 'untrusted': True, 'reference_only': True, 'not_for_broadcast': True}

    def reset(self, scope=None):
        """Trusted lifecycle invalidation, including a reset to the same scope."""
        if scope is not None:
            self._scope_check(scope)
        with self._condition:
            if self._closed:
                return
            self._revision += 1
            self._scope, self._result = scope, None
            if self._pending is not None:
                self._pending = self._job = None

    def close(self):
        with self._condition:
            self._closed = True
            self._revision += 1
            self._scope = self._result = None
            if self._pending is not None:
                self._pending = self._job = None
            self._condition.notify()

    def request(self, scope, name, args):
        self._scope_check(scope)
        try:
            key = GameWiki.NAMES.get(name)
            if key is None or type(args) is not dict or set(args) != {key}:
                raise ValueError('invalid_request')
            term = GameWiki._term(args[key])
        except (ValueError, TypeError):
            raise CapabilityRejected('invalid_reference_request') from None
        with self._condition:
            if self._closed:
                return self._response('closed')
            if scope != self._scope:
                return self._response('stale_context')
            if self._job is not None:
                return self._response('busy')
            self._sequence += 1
            job = _Request(scope, self._revision, self._sequence, name, {key: term},
                           self._clock() + self.TTL_SECONDS)
            self._result = None
            self._pending = self._job = job
            self._condition.notify()
            return self._response('queued', request_id=job.request_id)

    def _current(self, job):
        return (not self._closed and self._scope == job.scope and self._revision == job.revision
                and self._clock() < job.expires)

    def snapshot(self, scope):
        self._scope_check(scope)
        with self._condition:
            if self._closed:
                return self._response('closed')
            if scope != self._scope:
                return self._response('stale_context')
            if self._result is not None:
                job, result = self._result
                if self._current(job):
                    return self._response('ready', request_id=job.request_id,
                                          operation=job.name, arguments=deepcopy(job.args),
                                          result=deepcopy(result))
                self._result = None
            if self._job is not None and self._current(self._job):
                return self._response('pending', request_id=self._job.request_id)
            return self._response('empty')

    def _local_result(self, name, args):
        online_status = self._online_status or 'not_attempted'
        if not self._sections:
            return {**GameWiki._failure(self._online_status or 'unavailable'),
                    'online_status': online_status}
        source = {'source_kind': 'verified_local_guide', 'source_version': LOCAL_GAME_VERSION,
                  'online_status': online_status,
                  'warning': '本地同版手册参考，不是在线Wiki结果或当前状态；以新画面核验，不直接朗读。'}
        if name == 'game_wiki_search':
            term = args['query'].casefold()
            matches = [dict(title=title, snippet=text[:180])
                       for title, (keywords, text) in self._sections.items()
                       if term in title.casefold() or any(term in word.casefold()
                           or word.casefold() in term for word in keywords)][:3]
            return {**source, 'ok': bool(matches), 'status': 'ok' if matches else 'not_found',
                    'results': matches}
        section = self._sections.get(args['title'])
        if section is None:
            return {**source, 'ok': False, 'status': 'not_found'}
        return {**source, 'ok': True, 'status': 'ok', 'title': args['title'],
                'excerpt': section[1][:1200], 'excerpt_only': True}

    def _execute(self, job):
        if (self._online_status is not None
                or job.name == 'game_wiki_read' and job.args['title'] in self._sections):
            return self._local_result(job.name, job.args)
        try:
            result = self._wiki.execute(job.name, job.args)
            if type(result) is not dict:
                result = GameWiki._failure('invalid_response')
        except Exception:
            result = GameWiki._failure('unavailable')
        if (self._sections and job.name == 'game_wiki_search'
                and result.get('ok') is True and result.get('results') == []):
            result = GameWiki._failure('not_found')
        if self._local_enabled and result.get('ok') is not True:
            status = result.get('status')
            self._online_status = (status if isinstance(status, str) and status in _ONLINE_FAILURES
                                   else 'unavailable')
            return self._local_result(job.name, job.args)
        return result

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending is not None or self._closed)
                if self._closed:
                    return
                job, self._pending = self._pending, None
                if not self._current(job):
                    self._job = None
                    continue
            try:
                result = self._execute(job)
                result = {**deepcopy(result), 'untrusted': True, 'reference_only': True,
                          'not_for_broadcast': True}
            except Exception:
                result = {**GameWiki._failure('unavailable'), 'untrusted': True}
            with self._condition:
                self._job = None
                if self._current(job):
                    self._result = (job, result)
