import asyncio
from pathlib import Path
import json
import sys
from types import SimpleNamespace

from utils.audio_handle.my_tts import MY_TTS


def test_edge_instances_do_not_overwrite_each_others_audio(tmp_path, monkeypatch):
    class Communicate:
        def __init__(self, **kwargs):
            pass

        async def save(self, path):
            Path(path).write_bytes(b'test audio')

    monkeypatch.setitem(sys.modules, 'edge_tts', SimpleNamespace(Communicate=Communicate))
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'play_audio': {'out_path': str(tmp_path)}}))
    data = {'content': '测试', 'edge-tts': {'voice': 'zh-CN-XiaoyiNeural', 'rate': '+0%', 'volume': '+0%', 'proxy': ''}}

    async def run():
        return await asyncio.gather(*(MY_TTS(str(config)).edge_tts_api(data.copy()) for _ in range(2)))

    paths = asyncio.run(run())
    assert None not in paths
    assert paths[0] != paths[1]
    assert all(Path(path).read_bytes() == b'test audio' for path in paths)
