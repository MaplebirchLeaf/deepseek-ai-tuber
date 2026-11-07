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


def test_only_typed_429_carries_bounded_retry_metadata_over_stdio():
    from capabilities.provider import ProviderRateLimited
    class Limited:
        async def complete(self, *_): raise ProviderRateLimited(17)
    async def run():
        replies = []
        ports = MediaPorts(mock=True, provider=Limited())
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        try:
            await worker.handle(dict(protocol=1,rpc_id='r1',op='owner.register',boot_id='test-boot',epoch=0))
            await worker.handle(dict(protocol=1,rpc_id='r2',op='control',boot_id='test-boot',epoch=1,action='resume'))
            await worker.handle(dict(protocol=1,rpc_id='r3',op='provider.complete',
                **command(3,body={'messages':[],'max_tokens':64})))
            await worker.provider_task
            assert replies[-1] == {'protocol':1,'rpc_id':'r3','ok':False,
                                   'error':'provider_rate_limited','retry_after_seconds':17}
        finally: await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('error,seconds', [('provider_failed',10), ('provider_rate_limited',None),
    ('provider_rate_limited',0), ('provider_rate_limited',301), ('provider_rate_limited',True),
    ('provider_rate_limited','20'), (None,20)])
def test_retry_metadata_cannot_extend_other_errors_or_carry_invalid_numbers(error,seconds):
    async def run():
        replies=[];worker=Worker(MediaPorts(mock=True),lambda line:replies.append(json.loads(line)))
        try:
            await worker.reply('r1',error=error,retry_after_seconds=seconds)
            assert replies == [{'protocol':1,'rpc_id':'r1','ok':False,'error':'invalid_response'}]
        finally: await worker.close()
    asyncio.run(run())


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
    async def run():
        try:
            return await provider.complete(body, 'main')
        finally:
            await provider.aclose()
    assert asyncio.run(run()) == {'choices': []}
    assert len(calls) == 1 and calls[0]['model'] == 'unchanged-model'
    assert calls[0]['messages'] == body['messages'] and calls[0]['extra_body']['reasoning_effort'] == 'high'
    assert options[0]['max_retries'] == 0 and options[0]['timeout'] <= 60 and closed == [True]
    with pytest.raises(ValueError, match='invalid_provider_request'):
        asyncio.run(provider.complete(dict(body, model='override'), 'main'))
    assert len(calls) == 1


@pytest.mark.parametrize('close_fails', [False, True])
def test_worker_closes_provider_pool_once_without_skipping_media_cleanup(close_fails, caplog):
    async def run():
        events = []
        class Provider:
            async def aclose(self):
                events.append('provider')
                if close_fails: raise RuntimeError('PRIVATE_CLOSE_DETAILS')
        ports = MediaPorts(mock=True, provider=Provider())
        close_media = ports.close
        def cleanup():
            events.append('media'); close_media()
        ports.close = cleanup
        worker = Worker(ports, lambda _: None)
        await worker.close(); await worker.close()
        assert events == ['provider', 'media']
    asyncio.run(run())
    assert 'PRIVATE_CLOSE_DETAILS' not in caplog.text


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


def test_game_plan_preemption_is_exact_and_late_success_cannot_publish_or_overlap_pet():
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        pet_started, pet_release = asyncio.Event(), asyncio.Event()
        class Provider:
            async def complete(self, body, actor):
                if actor == 'main':
                    started.set()
                    try: await release.wait()
                    except asyncio.CancelledError: await release.wait()
                else:
                    pet_started.set();await pet_release.wait()
                return {'choices':[{'message':{'content':'LATE_PLAN_MUST_NOT_ESCAPE'}}]}
        replies=[];ports=MediaPorts(mock=True,provider=Provider())
        worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume')
        ports.game_control('resume',1)
        async def send(n,op,**fields):
            envelope=command(n);envelope.update(fields)
            await worker.handle(dict(protocol=1,rpc_id=f'r{n}',op=op,**envelope))
        await send(1,'provider.complete',body={'response_format':{'type':'json_object'}},planning_id='plan-1',game_generation=1)
        await started.wait()
        await send(2,'provider.cancel_plan',planning_id='old-plan',game_generation=1)
        assert replies[-1]['result']=={'requested':False} and not worker.provider_task.done()
        await send(3,'provider.cancel_plan',planning_id='plan-1',game_generation=1)
        assert replies[-1]['result']=={'requested':True}
        await asyncio.sleep(0)
        await send(4,'provider.complete',body={},actor='pet')
        assert replies[-1]['error']=='provider_busy'
        release.set();await worker.provider_task
        assert next(r for r in replies if r['rpc_id']=='r1')['error']=='provider_preempted'
        assert 'LATE_PLAN_MUST_NOT_ESCAPE' not in json.dumps(replies)
        assert ports.game_mode=='auto' and ports.game_generation==1
        await send(5,'provider.complete',body={},actor='pet');await pet_started.wait()
        await send(6,'provider.cancel_plan',planning_id='plan-1',game_generation=1)
        assert replies[-1]['result']=={'requested':False} and not worker.provider_task.done()
        pet_release.set();await worker.provider_task
        assert replies[-1]['rpc_id']=='r5' and replies[-1]['ok']
        await send(7,'provider.cancel_plan',planning_id='plan-1',game_generation=1,actor='pet')
        assert replies[-1]['error']=='invalid_actor'
        await worker.close()
    asyncio.run(run())


def test_game_plan_cancel_before_provider_task_started_still_completes_original_rpc():
    async def run():
        class Provider:
            async def complete(self,*_): pytest.fail('pre-cancelled plan must never send a model request')
        ports=MediaPorts(mock=True,provider=Provider());replies=[]
        worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume');ports.game_control('resume',1)
        await worker.handle(dict(protocol=1,rpc_id='r1',op='provider.complete',**command(1,body={'response_format':{'type':'json_object'}},planning_id='p1',game_generation=1)))
        await worker.handle(dict(protocol=1,rpc_id='r2',op='provider.cancel_plan',**command(2,planning_id='p1',game_generation=1)))
        await worker.provider_task
        assert next(r for r in replies if r['rpc_id']=='r1')['error']=='provider_preempted'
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


def test_paused_music_play_and_skip_remain_independent_from_speech_and_estop():
    async def run():
        replies = []; ports = MediaPorts(mock=True)
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot')
        async def request(op, sequence, epoch=0, **fields):
            await worker.handle(dict(protocol=1, rpc_id=f'r{sequence}', op=op,
                **dict(command(sequence), epoch=epoch, **fields)))
            return replies[-1]
        for actor in ('main', 'pet'):
            assert (await request('music.play', len(replies)+1, query='已知歌曲', actor=actor))['result']['status'] == 'queued'
            assert (await request('music.skip', len(replies)+1, actor=actor))['result']['status'] == 'skipped'
        assert (await request('speech.enqueue', 5, text='暂停不说话'))['error'] == 'not_running'
        assert (await request('provider.complete', 6, body={'messages': []}))['error'] == 'not_running'
        assert ports.runtime.status()['mode'] == 'paused' and not ports.audio.messages
        ports.executor.control('test-boot', 1, 'estop')
        for sequence, op in enumerate(('music.play', 'music.skip'), 7):
            fields = {'query': '不得恢复声音'} if op == 'music.play' else {}
            assert (await request(op, sequence, 1, **fields))['error'] == 'not_running'
        assert (await request('music.stop', 9, 1))['ok']
        assert (await request('music.volume', 10, 1, percent=25))['ok']
        ports.executor.control('test-boot', 2, 'reset')
        assert (await request('music.play', 11, 2, query='仍然静音'))['error'] == 'not_running'
        assert (await request('music.skip', 12, 2))['error'] == 'not_running'
        assert ports.runtime.status()['audio_muted'] and not ports.audio.messages
        await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('request_class',['welcome','gift'])
def test_social_class_is_envelope_only_and_legacy_provider_needs_no_new_keyword(request_class):
    async def run():
        calls=[]
        class Legacy:
            async def complete(self,body,actor):
                calls.append(('legacy',body,actor));return {'choices':[]}
        class Welcome:
            async def complete(self,body,actor,*,request_class):
                calls.append((request_class,body,actor));return {'choices':[]}
        replies=[];ports=MediaPorts(mock=True,provider=Legacy());worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume')
        try:
            body={'messages':[{'role':'user','content':json.dumps({'request_class':request_class})}],'max_tokens':64}
            await worker.handle(dict(protocol=1,rpc_id='r1',op='provider.complete',**command(1,body=body)))
            await worker.provider_task
            assert replies[-1]['ok'] and calls[-1]==('legacy',body,'main')
            ports.provider=Welcome()
            await worker.handle(dict(protocol=1,rpc_id='r2',op='provider.complete',**dict(command(2,body=body),actor='pet',request_class=request_class)))
            if worker.provider_task is not None:await worker.provider_task
            assert replies[-1]['ok'] and calls[-1]==(request_class,body,'pet')
        finally:await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('extra',[
    {'request_class':None},{'request_class':True},{'request_class':'normal'}, {'request_class':'WELCOME'},
    {'request_class':'welcome','planning_id':'p','game_generation':0},
    {'request_class':'welcome','planning_id':'p'}, {'request_class':'welcome','game_generation':0},
    {'request_class':'gift','planning_id':'p','game_generation':0},
    {'request_class':'gift','planning_id':'p'}, {'request_class':'gift','game_generation':0},
])
def test_welcome_rejects_unknown_or_mixed_envelopes_without_provider_call(extra):
    class Never:
        async def complete(self,*_,**__):pytest.fail('invalid classification must not call provider')
    async def run():
        replies=[];ports=MediaPorts(mock=True,provider=Never());worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume')
        try:
            await worker.handle(dict(protocol=1,rpc_id='r1',op='provider.complete',**command(1,body={},**extra)))
            assert replies==[{'protocol':1,'rpc_id':'r1','ok':False,'error':'invalid_request'}]
            assert worker.provider_task is None
        finally:await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('extra,expected',[({'actor':'system'},'invalid_actor'),({'epoch':2},'stale_generation'),({'boot_id':'other-boot'},'stale_generation')])
def test_welcome_keeps_existing_owner_and_actor_authority(extra,expected):
    class Never:
        async def complete(self,*_,**__):pytest.fail('invalid owner must not call provider')
    async def run():
        replies=[];ports=MediaPorts(mock=True,provider=Never());worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume')
        try:
            data=command(1,body={},request_class='welcome');data.update(extra)
            await worker.handle(dict(protocol=1,rpc_id='r1',op='provider.complete',**data))
            assert replies==[{'protocol':1,'rpc_id':'r1','ok':False,'error':expected}]
        finally:await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('outcome',['completion','timeout','unavailable','cooling'])
@pytest.mark.parametrize('request_class',['welcome','gift'])
def test_late_social_after_pause_cannot_return_completion_or_retry(outcome,request_class):
    from capabilities.executor import CapabilityRejected
    async def run():
        started,release=asyncio.Event(),asyncio.Event();calls=[]
        class Provider:
            async def complete(self,body,actor,*,request_class):
                calls.append(request_class);started.set()
                try:await release.wait()
                except asyncio.CancelledError:await release.wait()
                if outcome=='timeout':raise CapabilityRejected('welcome_timeout')
                if outcome=='unavailable':raise CapabilityRejected('provider_unavailable')
                if outcome=='cooling':raise CapabilityRejected('provider_cooling_down')
                return {'choices':[{'message':{'content':'PRIVATE_LATE_WELCOME'}}]}
        replies=[];ports=MediaPorts(mock=True,provider=Provider());worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume')
        try:
            await worker.handle(dict(protocol=1,rpc_id='r1',op='provider.complete',**command(1,body={},request_class=request_class)))
            assert worker.provider_task is not None
            await started.wait()
            await worker.handle(dict(protocol=1,rpc_id='r2',op='control',boot_id='test-boot',epoch=2,action='pause'))
            await asyncio.sleep(0)
            release.set();await worker.provider_task
            assert calls==[request_class]
            assert next(r for r in replies if r['rpc_id']=='r1')=={'protocol':1,'rpc_id':'r1','ok':False,'error':'cancelled'}
            assert 'PRIVATE_LATE_WELCOME' not in json.dumps(replies)
        finally:release.set();await worker.close()
    asyncio.run(run())


@pytest.mark.parametrize('code',['welcome_timeout','provider_unavailable','provider_cooling_down'])
def test_social_unavailability_code_is_forwarded_without_retry_metadata(code):
    from capabilities.executor import CapabilityRejected
    class TimedOut:
        async def complete(self,body,actor,*,request_class):raise CapabilityRejected(code)
    async def run():
        replies=[];ports=MediaPorts(mock=True,provider=TimedOut());worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('test-boot');ports.executor.control('test-boot',1,'resume')
        try:
            await worker.handle(dict(protocol=1,rpc_id='r1',op='provider.complete',**command(1,body={},request_class='welcome')))
            assert worker.provider_task is not None
            await worker.provider_task
            assert replies==[{'protocol':1,'rpc_id':'r1','ok':False,'error':code}]
        finally:await worker.close()
    asyncio.run(run())
