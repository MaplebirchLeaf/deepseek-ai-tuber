"""Local runtime requests never rotate keys or retry compatibility failures."""
from types import SimpleNamespace

import httpx
import pytest

from utils.gpt_model import chatgpt as module
from utils.runtime_control import RuntimeControl


@pytest.mark.parametrize('runtime_bound', [True, False])
@pytest.mark.parametrize('kind', ['rate_limit', 'key_denied'])
def test_local_runtime_disables_key_rotation_but_legacy_keeps_it(monkeypatch, runtime_bound, kind):
    sent, clients = [], []
    class Client:
        def __init__(self, **kwargs):
            clients.append(kwargs)
            self.chat = SimpleNamespace(completions=self)
        def create(self, **kwargs):
            sent.append(kwargs)
            if len(sent) == 1:
                status = 429 if kind == 'rate_limit' else 403
                error = module.openai.RateLimitError if kind == 'rate_limit' else module.openai.PermissionDeniedError
                message = ('Rate limit reached for default-gpt-3.5-turbo' if kind == 'rate_limit'
                           else 'Your access was terminated due to violation of our policies')
                raise error(message, response=httpx.Response(status,
                    request=httpx.Request('POST', 'https://mock.invalid/v1/chat/completions')), body={})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='正常回复'))])
        def close(self):
            pass
    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    model = module.Chatgpt({'api': 'https://mock.invalid/v1'}, {'preset': '公开人设', 'model': 'mock'})
    model.current_key_index = 0
    model.get_api_keys = lambda: ['fake-first-key', 'fake-second-key']
    if runtime_bound:
        model.runtime_control = RuntimeControl({})
    result = model.chat_with_gpt([{'role': 'user', 'content': '你好'}])
    assert result == (None if runtime_bound else '正常回复')
    assert len(sent) == (1 if runtime_bound else 2)
    assert model.current_key_index == (0 if runtime_bound else 1)
    if runtime_bound:
        assert clients[0]['max_retries'] == 0 and model.request_count == 1


@pytest.mark.parametrize('runtime_bound', [True, False])
def test_local_runtime_never_retries_rejected_sampling_parameter(runtime_bound):
    calls = []
    model = module.Chatgpt({}, {'preset': '公开人设', 'temperature': .7, 'retry_unsupported_params': True})
    if runtime_bound:
        model.runtime_control = RuntimeControl({})
    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise module.openai.BadRequestError('Unsupported parameter: temperature',
                response=httpx.Response(400, request=httpx.Request('POST', 'https://mock.invalid/v1')), body={})
        return '正常回复'
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    if runtime_bound:
        with pytest.raises(module.openai.BadRequestError):
            model.create_completion(client, messages=[])
        assert len(calls) == 1 and not model.unsupported_sampling
    else:
        assert model.create_completion(client, messages=[]) == '正常回复'
        assert len(calls) == 2 and 'temperature' not in calls[1]


def test_local_runtime_context_overflow_returns_once_without_erasing_prior_memory():
    model = module.Chatgpt({}, {'preset': '公开人设'})
    model.runtime_control = RuntimeControl({})
    session = model.get_chat_session('观众')
    previous = [{'role': 'user', 'content': '旧问题'}, {'role': 'assistant', 'content': '旧回复'}]
    session['msg'].extend(previous)
    calls = []
    def reply(*_):
        calls.append(1)
        return "This model's maximum context length is 409 tokens is exceeded"
    model.chat_with_gpt = reply
    assert model.get_gpt_resp('观众', '新问题') is None
    assert calls == [1] and model.get_chat_session('观众')['msg'][2:] == previous
