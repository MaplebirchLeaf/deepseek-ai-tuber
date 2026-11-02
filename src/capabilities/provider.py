"""Stateless provider I/O; Rust supplies the complete already authorized prompt."""
import logging
import os
from .executor import CapabilityRejected


class RawProvider:
    def __init__(self, config, client_factory=None):
        self._config, self._factory = config, client_factory

    async def complete(self, body, actor):
        allowed = {'messages', 'max_tokens', 'stream', 'n', 'tools', 'tool_choice', 'parallel_tool_calls',
                   'thinking', 'reasoning_effort', 'temperature', 'top_p', 'presence_penalty', 'frequency_penalty', 'response_format'}
        if (type(body) is not dict or body.keys()-allowed or not isinstance(body.get('messages'), list)
                or body.get('stream', False) is not False or type(body.get('n', 1)) is not int or body.get('n', 1) != 1
                or type(body.get('max_tokens')) is not int or not 1 <= body['max_tokens'] <= 65536
                or ('response_format' in body and (type(body['response_format']) is not dict
                    or body['response_format'] != {'type': 'json_object'}))):
            raise CapabilityRejected('invalid_provider_request')
        cfg = self._config
        key = os.environ.get('DEEPSEEK_API_KEY') or os.environ.get('OPENAI_API_KEY') or cfg.get('openai', 'api_key')
        if isinstance(key, list):
            key = next((value for value in key if isinstance(value, str) and value.strip()), '')
        model, base = cfg.get('chatgpt', 'model'), cfg.get('openai', 'api')
        if not all(isinstance(value, str) and value.strip() for value in (key, model, base)):
            raise CapabilityRejected('provider_unconfigured')
        factory = self._factory
        if factory is None:
            from openai import AsyncOpenAI
            factory = AsyncOpenAI
        # OPENAI_LOG=debug inherited from a parent must not persist prompts or
        # provider reasoning to stderr. Only fixed worker errors are reported.
        for name in ('openai', 'httpx', 'httpcore'):
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)
        client = factory(api_key=key.strip(), base_url=base, timeout=60, max_retries=0)
        request = dict(body)
        extra = {key: request.pop(key) for key in ('thinking', 'reasoning_effort') if key in request}
        try:
            result = await client.chat.completions.create(model=model, **request, **({'extra_body': extra} if extra else {}))
            return result.model_dump(mode='json')
        finally:
            await client.close()
