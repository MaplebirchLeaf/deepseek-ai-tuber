"""History-free provider I/O; Rust owns prompts, the model turn and cancellation."""
import json
import asyncio
import hashlib
import logging
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit
from .executor import CapabilityRejected

CHAT_DEADLINE_SECONDS = 20
GAME_DEADLINE_SECONDS = 60
WELCOME_DEADLINE_SECONDS = 3
GIFT_DEADLINE_SECONDS = 3
PRIMARY_COOLDOWN_SECONDS = 30
MAX_CONFIG_BYTES = 4 * 1024 * 1024


class ProviderRateLimited(CapabilityRejected):
    """HTTP 429 scheduling hint, without guessing rate, concurrency, or quota cause."""
    def __init__(self, retry_after_seconds):
        super().__init__('provider_rate_limited')
        self.retry_after_seconds = retry_after_seconds


def _retry_after(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,3}', value):
        seconds = int(value)
        if 1 <= seconds <= 300:
            return seconds
    return 30


class RawProvider:
    def __init__(self, config, client_factory=None, *, config_path=None):
        self._config, self._factory = config, client_factory
        self._config_path = Path(config_path) if config_path is not None else None
        self._client = None
        self._client_fingerprint = None
        self._backup_client = None
        self._backup_fingerprint = None
        self._route_bindings = {}
        self._route_blocked_until = {}
        self._closed = False

    def prepare_sdk(self):
        """Load live dependencies before READY, without credentials or network."""
        if self._factory is None:
            import importlib
            importlib.import_module('openai')
            importlib.import_module('httpx2')

    async def _close_client(self, backup=False):
        client_name = '_backup_client' if backup else '_client'
        fingerprint_name = '_backup_fingerprint' if backup else '_client_fingerprint'
        client = getattr(self, client_name)
        setattr(self, client_name, None)
        setattr(self, fingerprint_name, None)
        if client is not None:
            try:
                async with asyncio.timeout(5):
                    await client.close()
            except Exception:
                raise CapabilityRejected('provider_close_failed') from None

    async def aclose(self):
        """The worker calls this after cancelling/joining its only provider task."""
        self._closed = True
        failed = False
        for backup in (False, True):
            try: await self._close_client(backup)
            except CapabilityRejected: failed = True
        if failed: raise CapabilityRejected('provider_close_failed')

    async def _new_client(self, key, base, timeout):
        options = dict(api_key=key, base_url=base, timeout=timeout, max_retries=0)
        if self._factory is not None:
            return self._factory(**options)
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient
        from httpx2 import Limits
        # Rust owns one model turn with bounded attempts. Keep one connection over
        # a spoken reply instead of the SDK's five-second default idle window.
        transport = DefaultAsyncHttpxClient(limits=Limits(
            max_connections=2, max_keepalive_connections=1, keepalive_expiry=60), follow_redirects=False)
        try:
            return AsyncOpenAI(**options, http_client=transport)
        except BaseException:
            await transport.aclose()
            raise

    def _settings(self):
        # Only MediaPorts supplies this existing private profile path; RPC/body
        # cannot select a file. Atomic panel saves affect the next model turn.
        if self._config_path is None:
            cfg = self._config
            cached = getattr(cfg, 'config', {})
            fallback = cached.get('llm_failover', {}) if type(cached) is dict else {}
            return {'api': cfg.get('openai', 'api'), 'api_key': cfg.get('openai', 'api_key'),
                    'model': cfg.get('chatgpt', 'model')}, fallback
        try:
            if not self._config_path.is_absolute(): raise ValueError
            descriptor = os.open(self._config_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077 or not 0 < info.st_size <= MAX_CONFIG_BYTES): raise ValueError
                raw = stream.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES: raise ValueError
            def unique(items):
                value = {}
                for key, item in items:
                    if key in value: raise ValueError
                    value[key] = item
                return value
            values = json.loads(raw, object_pairs_hook=unique)
            if type(values) is not dict: raise ValueError
            api, brain = values.get('openai', {}), values.get('chatgpt', {})
            if type(api) is not dict or type(brain) is not dict: raise ValueError
            return {'api': api.get('api'), 'api_key': api.get('api_key'), 'model': brain.get('model')}, values.get('llm_failover', {})
        except (OSError, ValueError, TypeError, UnicodeError):
            raise CapabilityRejected('provider_unconfigured') from None

    @staticmethod
    def _endpoint(api, key, model):
        if (not all(type(value) is str and value.strip() for value in (api, key, model))
                or len(api) > 2048 or len(key) > 8192 or len(model) > 160
                or any(ord(char) < 32 or ord(char) == 127 for char in key + model)):
            return None
        try:
            url = urlsplit(api)
            if (api != api.strip() or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in api)
                    or url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password
                    or url.query or url.fragment
                    or url.scheme == 'http' and url.hostname not in ('127.0.0.1', 'localhost', '::1')): return None
            _ = url.port
        except ValueError: return None
        return api, key.strip(), model

    @staticmethod
    def _fingerprint(endpoint):
        return hashlib.sha256((endpoint[0] + '\0' + endpoint[1]).encode()).hexdigest() if endpoint else None

    @staticmethod
    def _cancelled():
        task = asyncio.current_task()
        if task is not None and task.cancelling(): raise asyncio.CancelledError

    @staticmethod
    def _failure(error):
        from openai import APIConnectionError, APIStatusError, APITimeoutError
        if isinstance(error, (APITimeoutError, TimeoutError)): return 'timeout', None
        if isinstance(error, APIConnectionError): return 'connection', None
        if isinstance(error, APIStatusError):
            status = error.status_code
            return 'http', status if type(status) is int and 100 <= status <= 599 else None
        return 'unknown', None

    @classmethod
    def _can_failover(cls, error):
        body = getattr(error, 'body', None)
        if type(body) is dict:
            details = body.get('error', body)
            if type(details) is dict and any(details.get(key) in (
                    'content_filter', 'content_policy_violation', 'policy_violation', 'safety', 'refusal')
                    for key in ('code', 'type')): return False
        kind, status = cls._failure(error)
        return kind in ('connection', 'timeout') or status in (408, 429) or status is not None and 500 <= status <= 599

    @classmethod
    def _log_failure(cls, error, actor, started):
        kind, status = cls._failure(error)
        logging.getLogger(__name__).warning('PROVIDER_FAILURE %s', json.dumps({
            'kind': kind, 'http_status': status,
            'elapsed_ms': max(0, round((time.monotonic() - started) * 1000)),
            'actor': actor if actor in ('main', 'pet') else 'unknown'}, separators=(',', ':')))

    def _cool_down(self, route, error):
        if route is None or not self._can_failover(error): return
        seconds = PRIMARY_COOLDOWN_SECONDS
        if self._failure(error)[1] == 429:
            seconds = max(seconds, _retry_after(error.response.headers.get('Retry-After')))
        self._route_blocked_until[route] = time.monotonic() + seconds

    async def _attempt(self, route, endpoint, timeout, request, extra, reason):
        self._cancelled()
        backup = route == 'backup'
        name = '_backup_client' if backup else '_client'
        fingerprint = '_backup_fingerprint' if backup else '_client_fingerprint'
        if getattr(self, name) is None:
            setattr(self, name, await self._new_client(endpoint[1], endpoint[0], timeout))
            setattr(self, fingerprint, self._fingerprint(endpoint))
        self._cancelled()
        logging.getLogger(__name__).warning('PROVIDER_ROUTE %s', json.dumps(
            {'route': route, 'reason': reason}, separators=(',', ':')))
        result = await getattr(self, name).chat.completions.create(model=endpoint[2], timeout=timeout,
            **request, **({'extra_body': extra} if extra else {}))
        self._cancelled()
        return result

    async def complete(self, body, actor, *, request_class=None):
        allowed = {'messages', 'max_tokens', 'stream', 'n', 'tools', 'tool_choice', 'parallel_tool_calls',
                   'thinking', 'reasoning_effort', 'temperature', 'top_p', 'presence_penalty', 'frequency_penalty', 'response_format'}
        if ((request_class is not None and (type(request_class) is not str or request_class not in ('welcome','gift')))
                or type(body) is not dict or body.keys()-allowed or not isinstance(body.get('messages'), list)
                or body.get('stream', False) is not False or type(body.get('n', 1)) is not int or body.get('n', 1) != 1
                or type(body.get('max_tokens')) is not int or not 1 <= body['max_tokens'] <= 65536
                or ('response_format' in body and (type(body['response_format']) is not dict
                    or body['response_format'] != {'type': 'json_object'}))):
            raise CapabilityRejected('invalid_provider_request')
        if self._closed:
            raise CapabilityRejected('provider_closed')
        # OPENAI_LOG=debug inherited from a parent must not persist prompts or
        # provider reasoning to stderr. Only fixed worker errors are reported.
        for name in ('openai', 'httpx', 'httpcore', 'httpx2', 'httpcore2'):
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)
        request = dict(body)
        # The existing game planner explicitly requests a JSON object. Ordinary
        # audience replies must release the single model lane much sooner.
        timeout = GAME_DEADLINE_SECONDS if request.get('response_format') == {'type': 'json_object'} else CHAT_DEADLINE_SECONDS
        if request_class == 'welcome':
            timeout = WELCOME_DEADLINE_SECONDS
        elif request_class == 'gift':
            timeout = GIFT_DEADLINE_SECONDS
        extra = {key: request.pop(key) for key in ('thinking', 'reasoning_effort') if key in request}
        started = time.monotonic()
        active_route = None
        try:
            async with asyncio.timeout(timeout):
                main, fallback = self._settings()
                if (type(fallback) is not dict or fallback.keys() - {'mode', 'api', 'api_key', 'model'}
                        or fallback.get('mode', 'off') not in ('off', 'auto', 'backup')):
                    raise CapabilityRejected('provider_unconfigured')
                mode = fallback.get('mode', 'off')
                key = os.environ.get('DEEPSEEK_API_KEY') or os.environ.get('OPENAI_API_KEY') or main['api_key']
                if isinstance(key, list): key = next((value for value in key if isinstance(value, str) and value.strip()), '')
                primary = self._endpoint(main['api'], key, main['model'])
                backup = self._endpoint(fallback.get('api', 'https://api.deepseek.com'),
                    os.environ.get('DEEPSEEK_FALLBACK_API_KEY') or fallback.get('api_key', ''),
                    fallback.get('model', 'deepseek-flash')) if mode != 'off' else None
                if (mode == 'backup' and backup is None) or (mode != 'backup' and primary is None):
                    raise CapabilityRejected('provider_unconfigured')
                for route, endpoint in (('primary', primary), ('backup', backup)):
                    is_backup = route == 'backup'
                    binding = self._fingerprint(endpoint), endpoint[2] if endpoint else None
                    if binding != self._route_bindings.get(route):
                        self._route_bindings[route] = binding
                        self._route_blocked_until[route] = 0
                    old = self._backup_fingerprint if is_backup else self._client_fingerprint
                    if old is not None and old != self._fingerprint(endpoint): await self._close_client(is_backup)
                routes = [('backup', backup)] if mode == 'backup' else [('primary', primary)]
                if mode == 'auto' and backup: routes.append(('backup', backup))
                now = time.monotonic()
                available = [(route, endpoint) for route, endpoint in routes
                    if self._route_blocked_until.get(route, 0) <= now]
                if not available:
                    # A previous attempt proved these sources unavailable. Do
                    # not make the other actor wait on the same dead route.
                    logging.getLogger(__name__).warning('PROVIDER_COOLDOWN')
                    raise CapabilityRejected('provider_cooling_down')
                remaining = lambda: max(.001, timeout - (time.monotonic() - started))
                for index, (active_route, endpoint) in enumerate(available):
                    has_backup = index + 1 < len(available)
                    reason = ('manual_backup' if mode == 'backup' else
                        'primary_transient' if index else 'primary_cooldown' if active_route == 'backup'
                        else 'configured_primary')
                    try:
                        if has_backup:
                            # Reserve time for the one eligible second source.
                            async with asyncio.timeout(remaining() / 2):
                                result = await self._attempt(active_route, endpoint, remaining() / 2, request, extra, reason)
                        else:
                            result = await self._attempt(active_route, endpoint,
                                remaining() if index else timeout, request, extra, reason)
                        self._route_blocked_until[active_route] = 0
                        break
                    except Exception as error:
                        self._cancelled()
                        if not has_backup or not self._can_failover(error): raise
                        self._cool_down(active_route, error)
                        if not (request_class == 'welcome' and self._failure(error)[0] == 'timeout'):
                            self._log_failure(error, actor, started)
            completion = result.model_dump(mode='json')
            logging.getLogger(__name__).warning('PROVIDER_SUCCESS %s', json.dumps({
                'route': active_route, 'actor': actor if actor in ('main', 'pet') else 'unknown',
                'elapsed_ms': max(0, round((time.monotonic() - started) * 1000))}, separators=(',', ':')))
            return completion
        except Exception as error:
            if isinstance(error, CapabilityRejected) and error.code in (
                    'provider_unconfigured', 'provider_unavailable', 'provider_cooling_down'): raise
            self._cool_down(active_route, error)
            kind, status = self._failure(error)
            if request_class == 'welcome' and kind == 'timeout':
                raise CapabilityRejected('welcome_timeout') from None
            # No exception text, traceback, request/response or endpoint is logged.
            self._log_failure(error, actor, started)
            if status == 429:
                raise ProviderRateLimited(_retry_after(error.response.headers.get('Retry-After'))) from None
            if self._can_failover(error):
                raise CapabilityRejected('provider_unavailable') from None
            raise
