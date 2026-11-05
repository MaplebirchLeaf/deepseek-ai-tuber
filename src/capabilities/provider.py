"""History-free provider I/O; Rust owns prompts, one request, and cancellation."""
import json
import asyncio
import hashlib
import logging
import os
import time
from .executor import CapabilityRejected

CHAT_DEADLINE_SECONDS = 20
GAME_DEADLINE_SECONDS = 60


class RawProvider:
    def __init__(self, config, client_factory=None):
        self._config, self._factory = config, client_factory
        self._client = None
        self._client_fingerprint = None
        self._closed = False

    async def _close_client(self):
        client, self._client = self._client, None
        self._client_fingerprint = None
        if client is not None:
            try:
                async with asyncio.timeout(5):
                    await client.close()
            except Exception:
                raise CapabilityRejected('provider_close_failed') from None

    async def aclose(self):
        """The worker calls this after cancelling/joining its only provider task."""
        self._closed = True
        await self._close_client()

    async def _new_client(self, key, base, timeout):
        options = dict(api_key=key, base_url=base, timeout=timeout, max_retries=0)
        if self._factory is not None:
            return self._factory(**options)
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient
        from httpx2 import Limits
        # One physical model request is owned by Rust. Keep one connection over
        # a spoken reply instead of the SDK's five-second default idle window.
        transport = DefaultAsyncHttpxClient(limits=Limits(
            max_connections=2, max_keepalive_connections=1, keepalive_expiry=60))
        try:
            return AsyncOpenAI(**options, http_client=transport)
        except BaseException:
            await transport.aclose()
            raise

    async def complete(self, body, actor):
        allowed = {'messages', 'max_tokens', 'stream', 'n', 'tools', 'tool_choice', 'parallel_tool_calls',
                   'thinking', 'reasoning_effort', 'temperature', 'top_p', 'presence_penalty', 'frequency_penalty', 'response_format'}
        if (type(body) is not dict or body.keys()-allowed or not isinstance(body.get('messages'), list)
                or body.get('stream', False) is not False or type(body.get('n', 1)) is not int or body.get('n', 1) != 1
                or type(body.get('max_tokens')) is not int or not 1 <= body['max_tokens'] <= 65536
                or ('response_format' in body and (type(body['response_format']) is not dict
                    or body['response_format'] != {'type': 'json_object'}))):
            raise CapabilityRejected('invalid_provider_request')
        if self._closed:
            raise CapabilityRejected('provider_closed')
        cfg = self._config
        key = os.environ.get('DEEPSEEK_API_KEY') or os.environ.get('OPENAI_API_KEY') or cfg.get('openai', 'api_key')
        if isinstance(key, list):
            key = next((value for value in key if isinstance(value, str) and value.strip()), '')
        model, base = cfg.get('chatgpt', 'model'), cfg.get('openai', 'api')
        if not all(isinstance(value, str) and value.strip() for value in (key, model, base)):
            raise CapabilityRejected('provider_unconfigured')
        # OPENAI_LOG=debug inherited from a parent must not persist prompts or
        # provider reasoning to stderr. Only fixed worker errors are reported.
        for name in ('openai', 'httpx', 'httpcore', 'httpx2', 'httpcore2'):
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)
        request = dict(body)
        # The existing game planner explicitly requests a JSON object. Ordinary
        # audience replies must release the single model lane much sooner.
        timeout = GAME_DEADLINE_SECONDS if request.get('response_format') == {'type': 'json_object'} else CHAT_DEADLINE_SECONDS
        extra = {key: request.pop(key) for key in ('thinking', 'reasoning_effort') if key in request}
        started = time.monotonic()
        try:
            # Keep the worker's TCP/TLS pool, never a conversation or response.
            # Model selection is request-local; endpoint/credential changes revoke
            # the old client. Only an opaque digest is retained as its identity.
            async with asyncio.timeout(timeout):
                fingerprint = hashlib.sha256((base + '\0' + key.strip()).encode()).hexdigest()
                if self._client is None or self._client_fingerprint != fingerprint:
                    await self._close_client()
                    self._client = await self._new_client(key.strip(), base, timeout)
                    self._client_fingerprint = fingerprint
                result = await self._client.chat.completions.create(model=model, timeout=timeout,
                    **request, **({'extra_body': extra} if extra else {}))
            return result.model_dump(mode='json')
        except Exception as error:
            from openai import APIConnectionError, APIStatusError, APITimeoutError
            kind, status = 'unknown', None
            if isinstance(error, (APITimeoutError, TimeoutError)):
                kind = 'timeout'
            elif isinstance(error, APIConnectionError):
                kind = 'connection'
            elif isinstance(error, APIStatusError):
                kind = 'http'
                if type(error.status_code) is int and 100 <= error.status_code <= 599:
                    status = error.status_code
            # No exception text, traceback, request/response or endpoint is logged.
            logging.getLogger(__name__).warning('PROVIDER_FAILURE %s', json.dumps({
                'kind': kind, 'http_status': status,
                'elapsed_ms': max(0, round((time.monotonic() - started) * 1000)),
                'actor': actor if actor in ('main', 'pet') else 'unknown'}, separators=(',', ':')))
            raise
