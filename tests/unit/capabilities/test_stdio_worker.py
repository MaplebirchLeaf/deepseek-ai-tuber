"""Real JSONL pipes and raw-client doubles only; never remote API or host audio."""
import asyncio
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from capabilities import CommandEnvelope
from capabilities.live import MediaPorts
from capabilities.provider import RawProvider
from capabilities.stdio import Worker, decode

ROOT = Path(__file__).resolve().parents[3]


class Pipe:
    def __init__(self, *arguments):
        env = dict(os.environ, PYTHONPATH=str(ROOT/'src'))
        self.child = subprocess.Popen([sys.executable, '-m', 'capabilities', '--mode', 'mock', *arguments],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    def send(self, rpc, op, **fields):
        self.child.stdin.write(json.dumps(dict(protocol=1, rpc_id=rpc, op=op, **fields)).encode()+b'\n')
        self.child.stdin.flush()
    def read(self):
        with selectors.DefaultSelector() as selected:
            selected.register(self.child.stdout, selectors.EVENT_READ)
            assert selected.select(3), 'worker did not reply'
        return json.loads(self.child.stdout.readline())
    def boot(self):
        self.send('r1', 'owner.register', boot_id='test-boot', epoch=0); assert self.read()['ok']
        self.send('r2', 'control', boot_id='test-boot', epoch=1, action='resume'); assert self.read()['ok']
    def close(self):
        self.child.stdin.close()
        assert self.child.wait(3) == 0
        self.child.stdout.close(); self.child.stderr.close()


def command(sequence, **extra):
    return dict(boot_id='test-boot', epoch=1, command_id=f'cmd-{sequence}', actor='main', **extra)


def test_true_stdio_has_only_protocol_stdout_and_eof_exits_without_services():
    pipe = Pipe(); pipe.boot()
    try:
        pipe.send('r3', 'hello'); assert pipe.read()['result']['mode'] == 'mock'
        pipe.send('r4', 'speech.enqueue', **command(4, text='本地测试'))
        assert pipe.read()['result'] == {'accepted': True, 'state': 'dispatched'}
        pipe.send('r5', 'provider.complete', **command(5, body={'messages': [], 'max_tokens': 64}))
        result = pipe.read()
        assert result['rpc_id'] == 'r5' and result['result']['completion']['choices'][0]['finish_reason'] == 'stop'
        pipe.send('r6', 'music.volume', **command(6, percent=25))
        assert pipe.read()['result']['percent'] == 25
    finally: pipe.close()


def test_provider_is_single_inflight_and_control_cancels_it_without_blocking():
    pipe = Pipe('--mock-provider-delay-ms', '1000'); pipe.boot()
    try:
        pipe.send('r3', 'provider.complete', **command(3, body={'messages': [], 'max_tokens': 64}))
        pipe.send('r4', 'provider.complete', **command(4, body={'messages': [], 'max_tokens': 64}))
        assert pipe.read()['error'] == 'provider_busy'
        start = time.monotonic()
        pipe.send('r5', 'control', boot_id='test-boot', epoch=2, action='pause')
        answers = [pipe.read(), pipe.read()]
        assert time.monotonic()-start < .8
        assert {answer['rpc_id'] for answer in answers} == {'r3', 'r5'}
        assert next(answer for answer in answers if answer['rpc_id'] == 'r3')['error'] == 'cancelled'
        assert next(answer for answer in answers if answer['rpc_id'] == 'r5')['result']['mode'] == 'paused'
    finally: pipe.close()


def test_eof_cancels_a_pending_provider_instead_of_waiting_for_network_timeout():
    pipe = Pipe('--mock-provider-delay-ms', '60000'); pipe.boot()
    pipe.send('r3', 'provider.complete', **command(3, body={'messages': [], 'max_tokens': 64}))
    start = time.monotonic(); pipe.close()
    assert time.monotonic()-start < 1


def test_monotonic_worker_ledger_stays_bounded_past_1024_and_never_resets_same_boot():
    ports = MediaPorts(mock=True); owner = ports.executor
    owner.register_boot('test-boot'); owner.control('test-boot', 1, 'resume')
    for sequence in range(1100):
        owner.enqueue_speech(CommandEnvelope('test-boot', 1, f'cmd-{sequence}', 'main'), '短句')
    assert owner.status()['commands_seen'] == 1100 and not owner._seen
    lease = owner.claim(CommandEnvelope('test-boot', 1, 'cmd-1100', 'main'))
    owner.control('test-boot', 2, 'pause'); owner.control('test-boot', 3, 'resume')
    assert not lease.is_current()
    with pytest.raises(ValueError, match='duplicate_command'):
        owner.enqueue_speech(CommandEnvelope('test-boot', 3, 'cmd-1', 'main'), '不能复活旧命令')
    ports.close()


def test_rpc_rejects_extra_fields_game_pet_and_invalid_music_without_provider_echo():
    async def run():
        replies = []; ports = MediaPorts(mock=True)
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        owner = ports.executor; owner.register_boot('test-boot'); owner.control('test-boot', 1, 'resume')
        cases = [dict(op='music.play', **command(1, query='song'), shell='PRIVATE-KEY'),
                 dict(op='music.play', **command(2, query='x'*121)),
                 dict(op='music.volume', **command(3, percent=True)),
                 dict(op='game.click', **dict(command(4, x=1, y=1, game_generation=1), actor='pet'))]
        for index, case in enumerate(cases):
            await worker.handle(dict(protocol=1, rpc_id=f'r{index}', **case))
        assert all(not response['ok'] for response in replies)
        assert 'PRIVATE-KEY' not in json.dumps(replies)
        await worker.close()
    asyncio.run(run())


def test_assets_are_owner_registered_out_files_and_replay_has_no_path_input(tmp_path):
    async def run():
        (tmp_path/'out').mkdir(); audio = tmp_path/'out/test.wav'; audio.write_bytes(b'synthetic cached fixture')
        replies = []; ports = MediaPorts(mock=True, root=tmp_path)
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot'); ports.executor.control('test-boot', 1, 'resume')
        await worker.handle(dict(protocol=1, rpc_id='r1', op='speech.register_asset', **command(1, file_path=str(audio))))
        asset = replies[-1]['result']['asset_id']
        await worker.handle(dict(protocol=1, rpc_id='r2', op='speech.replay', **command(2, asset_id=asset, content='缓存测试')))
        assert replies[-1]['result']['state'] == 'dispatched'
        assert ports.audio.messages[-1]['tts_type'] == 'none'
        audio.write_bytes(b'changed')
        await worker.handle(dict(protocol=1, rpc_id='r3', op='speech.replay', **command(3, asset_id=asset, content='缓存测试')))
        assert replies[-1]['error'] == 'asset_changed'
        await worker.close()
    asyncio.run(run())


def test_raw_provider_uses_one_private_configured_model_without_history_or_retry(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False); monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    class Config:
        def get(self, section, key):
            return {'openai': {'api': 'https://example.test/v1', 'api_key': 'PRIVATE-KEY'},
                    'chatgpt': {'model': 'unchanged-model'}}[section][key]
    calls = []; options = []; closed = []
    async def create(**request):
        calls.append(request)
        return SimpleNamespace(model_dump=lambda **_: {'choices': []})
    async def close(): closed.append(True)
    def factory(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    body = {'messages': [{'role': 'user', 'content': 'hi'}], 'max_tokens': 64,
            'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'}
    provider = RawProvider(Config(), factory)
    assert asyncio.run(provider.complete(body, 'main')) == {'choices': []}
    assert len(calls) == 1 and calls[0]['model'] == 'unchanged-model'
    assert calls[0]['messages'] == body['messages'] and calls[0]['extra_body']['reasoning_effort'] == 'high'
    assert options[0]['max_retries'] == 0 and options[0]['timeout'] <= 60 and closed == [True]
    with pytest.raises(ValueError, match='invalid_provider_request'):
        asyncio.run(provider.complete(dict(body, model='override'), 'main'))
    assert len(calls) == 1


def test_header_duplicate_fields_and_unknown_protocol_are_not_accepted():
    for raw in [b'{"protocol":1,"protocol":1,"rpc_id":"r1","op":"hello"}',
                b'{"protocol":true,"rpc_id":"r1","op":"hello"}', b'not json']:
        with pytest.raises(ValueError): decode(raw)


def test_late_provider_that_suppresses_cancellation_cannot_publish_or_overlap_new_request():
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        class Provider:
            async def complete(self, body, actor):
                started.set()
                try: await release.wait()
                except asyncio.CancelledError: await release.wait()
                return {'choices': [{'message': {'content': 'PRIVATE-LATE-ANSWER'}}]}
        replies = []; ports = MediaPorts(mock=True, provider=Provider())
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot'); ports.executor.control('test-boot', 1, 'resume')
        await worker.handle(dict(protocol=1, rpc_id='r1', op='provider.complete', **command(1, body={})))
        await started.wait()
        await worker.handle(dict(protocol=1, rpc_id='r2', op='control', boot_id='test-boot', epoch=2, action='pause'))
        await asyncio.sleep(0)
        await worker.handle(dict(protocol=1, rpc_id='r3', op='provider.complete', **dict(command(3, body={}), epoch=2)))
        assert replies[-1]['error'] == 'provider_busy'
        release.set(); await worker.provider_task
        assert replies[-1] == {'protocol': 1, 'rpc_id': 'r1', 'ok': False, 'error': 'cancelled'}
        assert 'PRIVATE-LATE-ANSWER' not in json.dumps(replies)
        await worker.close()
    asyncio.run(run())


def test_invalid_frame_closes_stdio_without_a_fallback_listener_or_remote_request():
    env = dict(os.environ, PYTHONPATH=str(ROOT/'src'))
    child = subprocess.run([sys.executable, '-m', 'capabilities', '--mode', 'mock'], cwd=ROOT, env=env,
        input=b'{"protocol":true,"rpc_id":"r1","op":"hello"}\n', capture_output=True, timeout=3)
    assert child.returncode == 0 and child.stdout == b''


def test_estopped_owner_can_still_stop_game_and_music_without_reenabling_output():
    async def run():
        game_stops, replies = [], []
        ports = MediaPorts(mock=True)
        ports.game = SimpleNamespace(estop=lambda: game_stops.append(True))
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot'); ports.executor.control('test-boot', 1, 'resume')
        await worker.handle(dict(protocol=1, rpc_id='r1', op='control', boot_id='test-boot', epoch=2, action='estop'))
        await worker.handle(dict(protocol=1, rpc_id='r2', op='game.control', **dict(command(2, action='estop', game_generation=1), epoch=2)))
        assert replies[-1]['ok'] and game_stops == [True]
        await worker.handle(dict(protocol=1, rpc_id='r3', op='music.stop', **dict(command(3), epoch=2)))
        assert replies[-1]['ok']
        await worker.handle(dict(protocol=1, rpc_id='r4', op='game.control', **dict(command(4, action='resume', game_generation=2), epoch=2)))
        assert replies[-1]['error'] == 'not_running'
        await worker.handle(dict(protocol=1, rpc_id='r5', op='speech.enqueue', **dict(command(5, text='不能发声'), epoch=2)))
        assert replies[-1]['error'] == 'not_running'
        assert ports.runtime.status()['mode'] == 'estopped' and ports.game_mode == 'manual'
        await worker.close()
    asyncio.run(run())
