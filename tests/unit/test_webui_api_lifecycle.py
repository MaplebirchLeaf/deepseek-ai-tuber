"""Page rebuilds must not keep registering process-wide HTTP endpoints."""
import gc
import weakref
from collections import Counter
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from webui_app import api


def test_api_registration_does_not_retain_each_pages_services(monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(api, "app", app)
    api.register_api(SimpleNamespace(), SimpleNamespace(), SimpleNamespace())
    routes_before = list(app.routes)

    class Service:
        pass

    services = [Service(), Service(), Service()]
    references = [weakref.ref(service) for service in services]
    api.register_api(*services)
    del services
    gc.collect()

    assert app.routes == routes_before
    assert all(reference() is None for reference in references)
    paths = Counter(route.path for route in app.routes)
    assert all(paths[path] == 1 for path in (
        "/set_config", "/sys_cmd", "/send", "/callback", "/tts", "/llm", "/get_sys_info",
    ))


def test_health_is_independent_of_core_and_registration_is_per_app(monkeypatch):
    for _ in range(2):
        app = FastAPI()
        monkeypatch.setattr(api, "app", app)
        # No service methods available: liveness must not use any of them.
        api.register_api(object(), object(), object())
        before = list(app.routes)
        with TestClient(app) as client:
            for _ in range(10):
                response = client.get('/health')
                assert response.status_code == 200
                assert response.json() == {'status': 'ok', 'service': 'dafeiyu-webui'}
        assert app.routes == before
