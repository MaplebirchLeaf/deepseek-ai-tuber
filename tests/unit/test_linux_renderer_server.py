from functools import partial
from http.server import ThreadingHTTPServer
import threading
from urllib.error import HTTPError
from urllib.request import urlopen
from urllib.parse import quote
import json

import pytest

from tools import serve_linux_live2d as renderer


def test_renderer_does_not_serve_config_or_directory(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(renderer, 'get_store', lambda: None)
    (tmp_path / "Live2D").mkdir()
    (tmp_path / "Live2D/index.html").write_text("test renderer")
    (tmp_path / "config.json").write_text("private config")
    (tmp_path / "Live2D/config-link.json").symlink_to(tmp_path / "config.json")
    monkeypatch.setattr(renderer, "ROOT", tmp_path)
    mouth = tmp_path / 'out/songroom/mouth.json'
    mouth.parent.mkdir(parents=True)
    mouth.write_text('{"peak":0}')
    profile = {'LocalControls': {'expressions': [], 'motions': []}}
    monkeypatch.setattr(renderer, 'model_profile', lambda: profile)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(renderer.RendererHandler, directory=str(tmp_path)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base + '/out/songroom/mouth.json?t=1') as response:
            assert json.load(response) == {'peak': 0}
        assert '/out/songroom/mouth.json' not in capsys.readouterr().err
        mouth.unlink()
        with pytest.raises(HTTPError):
            urlopen(base + '/out/songroom/mouth.json')
        assert '404' in capsys.readouterr().err
        with urlopen(base + "/Live2D/index.html?model=Hiyori") as response:
            assert response.read() == b"test renderer"
        # The original Cubism loader inserts a second slash before model3.json.
        for path in (renderer.MODEL_URL, renderer.MODEL_URL.replace('/大肥鱼', '//大肥鱼')):
            with urlopen(base + quote(path)) as response:
                assert json.load(response) == profile
        for path in ("/config.json", "/Live2D/", "/Live2D/%2e%2e/config.json", "/Live2D/config-link.json"):
            with pytest.raises(HTTPError) as error:
                urlopen(base + path)
            assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
