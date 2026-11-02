from types import SimpleNamespace

import pytest

from utils.gpt_model.chatgpt import Chatgpt


def test_env_key_and_single_request_limit_without_logging_secret(monkeypatch):
    from utils.gpt_model import chatgpt as module
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'private-unit-test-value')
    seen, logs = [], []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['api_key'] == 'private-unit-test-value'
            assert kwargs['max_retries'] == 0
            self.chat = SimpleNamespace(completions=self)

        def create(self, **kwargs):
            seen.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='本地替身回复'))])

        def close(self):
            pass

    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    monkeypatch.setattr(module.logger, 'debug', lambda message: logs.append(str(message)))
    monkeypatch.setattr(module.logger, 'warning', lambda message: logs.append(str(message)))
    adapter = Chatgpt({'api': 'http://127.0.0.1:9999/v1', 'api_key': []},
        {'preset': '', 'model': 'mock', 'request_limit': 1, 'minimal_request': True,
         'max_tokens': 96, 'temperature': .7})
    assert adapter.chat_with_gpt([{'role': 'user', 'content': '你好'}]) == '本地替身回复'
    assert adapter.chat_with_gpt([{'role': 'user', 'content': '再来'}]) is None
    assert len(seen) == 1 and 'temperature' not in seen[0]
    assert 'private-unit-test-value' not in '\n'.join(logs)


def test_secret_field_does_not_appear_in_unsaved_changes_list():
    from webui_app.fields import value_text
    field = SimpleNamespace(value='private-unit-test-value', is_secret=True)
    assert field.value not in value_text(field)


def test_current_sdk_keeps_provider_credentials_out_of_global_state(monkeypatch):
    from utils.gpt_model import chatgpt as module
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr(module.openai, 'api_base', 'unrelated-provider', raising=False)
    monkeypatch.setattr(module.openai, 'api_key', 'unrelated-key', raising=False)
    seen = []
    class Client:
        def __init__(self, **kwargs):
            seen.append((kwargs['base_url'], kwargs['api_key']))
            self.chat = SimpleNamespace(completions=self)
        def create(self, **kwargs):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='Mock'))])
        def close(self):
            pass
    monkeypatch.setattr(module.openai, 'OpenAI', Client)
    for name in ['main', 'pet']:
        model = Chatgpt({'api': f'https://{name}.test/v1', 'api_key': [name+'-key']},
                        {'preset': name, 'model': 'mock', 'request_limit': 1})
        assert model.chat_with_gpt([]) == 'Mock'
    assert seen == [('https://main.test/v1', 'main-key'), ('https://pet.test/v1', 'pet-key')]
    assert module.openai.api_base == 'unrelated-provider'
    assert module.openai.api_key == 'unrelated-key'


def test_rejected_sampling_parameters_are_scoped_to_each_adapter_instance(monkeypatch):
    import httpx
    from utils.gpt_model import chatgpt as module

    # Keep the regression independent of earlier tests and the legacy class cache.
    monkeypatch.setattr(Chatgpt, 'unsupported_sampling', set(), raising=False)
    calls_a, calls_b = [], []

    def create_a(**request):
        calls_a.append(request)
        if len(calls_a) == 1:
            response = httpx.Response(400, request=httpx.Request(
                'POST', 'https://provider-a.test/v1/chat/completions'))
            raise module.openai.BadRequestError(
                'Unsupported parameter: temperature', response=response,
                body={'error': {'param': 'temperature'}})
        return 'provider A'

    def create_b(**request):
        calls_b.append(request)
        return 'provider B'

    def client(create):
        return SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=create)))

    settings = {'preset': '', 'model': 'mock', 'max_tokens': 96,
                'temperature': .7, 'retry_unsupported_params': True,
                'request_limit': 3}
    adapter_a = Chatgpt({}, settings)
    adapter_b = Chatgpt({}, settings)
    assert adapter_a.create_completion(client(create_a), messages=[]) == 'provider A'
    assert calls_a[0]['temperature'] == .7
    assert 'temperature' not in calls_a[1]

    assert adapter_b.create_completion(client(create_b), messages=[]) == 'provider B'
    assert calls_b[0]['temperature'] == .7

    assert adapter_a.create_completion(client(create_a), messages=[]) == 'provider A'
    assert 'temperature' not in calls_a[2]
    fresh_adapter = Chatgpt({}, settings)
    assert fresh_adapter.get_sampling_params()['temperature'] == .7
