"""JSON-output request contract using a fake SDK; never calls a remote provider."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from capabilities.provider import RawProvider


class Config:
    def get(self, section, key):
        return {'openai': {'api': 'https://provider.invalid/v1', 'api_key': 'SYNTHETIC_KEY'},
                'chatgpt': {'model': 'synthetic-deepseek'}}[section][key]


def body(response_format):
    return {'messages': [{'role': 'system', 'content': 'Return one JSON object: {"action":{"kind":"observe"}}'}],
            'max_tokens': 8192, 'stream': False, 'n': 1, 'response_format': response_format}


def test_json_object_reaches_sdk_once_without_retry_or_request_mutation(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    calls, options, closed = [], [], []

    async def create(**request):
        calls.append(request)
        return SimpleNamespace(model_dump=lambda **_: {'choices': [{'finish_reason': 'stop',
            'message': {'role': 'assistant', 'content': '{"commentary":"先观察一下。","action":{"kind":"observe"}}'}}]})

    async def close():
        closed.append(True)

    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)

    request = body({'type': 'json_object'})
    request['thinking'] = {'type': 'enabled'}
    original = deepcopy(request)
    result = asyncio.run(RawProvider(Config(), factory).complete(request, 'main'))
    assert len(calls) == 1 and calls[0]['response_format'] == {'type': 'json_object'}
    assert calls[0]['extra_body'] == {'thinking': {'type': 'enabled'}}
    assert options[0]['max_retries'] == 0 and closed == [True]
    assert result['choices'][0]['message']['content'].startswith('{')
    assert request == original


@pytest.mark.parametrize('response_format', [None, 'json_object', [], {}, {'type': 'text'},
    {'type': 'json_schema', 'json_schema': {}}, {'type': 'json_object', 'schema': {}},
    {'type': True}, {'type': ['json_object']}, {'type': 'JSON_OBJECT'},
    {'type': 'json_object', 'model': 'override'}, {'type': 'json_object', 'strict': True}])
def test_other_formats_fail_before_reading_private_config_or_creating_client(response_format):
    class NoRead:
        def get(self, *_):
            pytest.fail('invalid output format must be rejected before private configuration is read')

    def no_client(**_):
        pytest.fail('invalid output format must not create an SDK client')

    with pytest.raises(ValueError, match='^invalid_provider_request$'):
        asyncio.run(RawProvider(NoRead(), no_client).complete(body(response_format), 'main'))
