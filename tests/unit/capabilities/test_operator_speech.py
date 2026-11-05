"""Explicit operator speech routes with zero-cost injected synthesis spies."""
import asyncio
import json
import threading
from pathlib import Path

from capabilities.live import MediaPorts
from capabilities.stdio import Worker


def envelope(sequence, *, epoch=0, actor='main', **fields):
    return dict(protocol=1, rpc_id=f'r{sequence}', boot_id='operator-boot', epoch=epoch,
                command_id=f'cmd-{sequence}', actor=actor, **fields)


def test_priority_is_a_dedicated_fixed_audio_type_and_never_accepts_a_caller_message_type():
    async def run():
        replies = []; ports = MediaPorts(mock=True)
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('operator-boot'); ports.executor.control('operator-boot', 1, 'resume')
        await worker.handle(envelope(1, epoch=1, op='speech.enqueue', text='普通回复'))
        await worker.handle(envelope(2, epoch=1, op='speech.priority', text='人工优先'))
        normal, high = ports.audio.messages
        assert normal['type'] == 'reread' and high['type'] == 'reread_top_priority'
        assert normal['runtime_epoch'] == high['runtime_epoch'] == ports.runtime.epoch
        await worker.handle(envelope(3, epoch=1, op='speech.priority', text='拒绝路径', file_path='/PRIVATE'))
        assert replies[-1]['error'] == 'invalid_request' and len(ports.audio.messages) == 2
        await worker.handle(envelope(4, epoch=0, op='speech.priority', text='过期'))
        assert replies[-1]['error'] == 'stale_generation' and len(ports.audio.messages) == 2
        await worker.close()
    asyncio.run(run())

def test_background_speech_is_a_fixed_owned_game_type_and_cannot_change_its_origin():
    async def run():
        replies=[]; ports=MediaPorts(mock=True); worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        ports.executor.register_boot('operator-boot'); ports.executor.control('operator-boot',1,'resume')
        await worker.handle(envelope(1,epoch=1,op='speech.background',text='游戏旁白'))
        assert replies[-1]['ok']
        assert ports.audio.messages[-1]['type']=='idle_time_task'
        assert ports.audio.messages[-1]['content_type']=='reread'
        assert ports.audio.messages[-1]['_speech_background'] is True
        await worker.handle(envelope(2,epoch=1,op='speech.background',text='伪造',priority='high'))
        assert replies[-1]['error']=='invalid_request'
        await worker.handle(envelope(3,epoch=1,op='speech.background',text='错误角色',actor='pet'))
        assert replies[-1]['error']=='invalid_actor'
        await worker.close()
    asyncio.run(run())


def test_synthesis_while_paused_uses_role_voice_but_never_enqueues_or_echoes_private_fields(tmp_path):
    async def run():
        (tmp_path/'out').mkdir(); audio = tmp_path/'out/operator.wav'; audio.write_bytes(b'fixture, not TTS')
        seen, replies = [], []; ports = MediaPorts(mock=True, root=tmp_path)
        ports._build_speech = lambda actor, text: {'type': 'reread', 'content': text,
            'tts_type': 'fish_audio' if actor == 'main' else 'edge-tts',
            'data': {'voice': actor, 'api_key': 'PRIVATE-KEY'}, 'username': actor}
        async def render(message):
            seen.append(message)
            return dict(message, result={'code': 200, 'msg': 'PRIVATE-KEY', 'audio_path': str(audio)})
        ports.audio.tts_handle = render
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('operator-boot')
        await worker.handle(envelope(1, op='speech.synthesize', text='小鲸鱼试听', actor='pet'))
        await worker.synthesis_task
        assert replies == [{'protocol': 1, 'rpc_id': 'r1', 'ok': True,
            'result': {'code': 200, 'msg': '合成成功', 'audio_path': 'out/operator.wav'}}]
        assert seen[0]['tts_type'] == 'edge-tts' and seen[0]['data']['voice'] == 'pet'
        assert seen[0]['speaker'] == 'pet' and not ports.audio.messages
        assert ports.runtime.status()['mode'] == 'paused' and 'PRIVATE' not in json.dumps(replies)
        await worker.close()
    asyncio.run(run())


def test_synthesis_errors_and_outside_audio_paths_are_fixed_and_estop_denies_call(tmp_path):
    async def run():
        replies = []; ports = MediaPorts(mock=True, root=tmp_path); calls = []
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('operator-boot')
        for sequence, response in [(1, {'result': {'code': -1, 'msg': 'PRIVATE-KEY', 'audio_path': None}}),
                                    (2, {'result': {'code': 200, 'audio_path': '/PRIVATE/secret.wav'}})]:
            async def render(message): calls.append(message); return response
            ports.audio.tts_handle = render
            await worker.handle(envelope(sequence, op='speech.synthesize', text='测试'))
            await worker.synthesis_task
            assert replies[-1]['error'] == 'synthesis_failed'
        ports.executor.control('operator-boot', 1, 'estop')
        await worker.handle(envelope(3, epoch=1, op='speech.synthesize', text='禁止急停试听'))
        assert replies[-1]['error'] == 'not_running' and len(calls) == 2
        assert not ports.audio.messages and 'PRIVATE' not in json.dumps(replies)
        await worker.close()
    asyncio.run(run())


def test_pause_cancels_synthesis_response_without_releasing_physical_inflight_or_playing(tmp_path):
    async def run():
        replies = []; ports = MediaPorts(mock=True, root=tmp_path)
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        async def render(message):
            started.set(); release.wait(2); finished.set()
            return {'result': {'code': 200, 'audio_path': '/PRIVATE/late.wav'}}
        ports.audio.tts_handle = render
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('operator-boot'); ports.executor.control('operator-boot', 1, 'resume')
        await worker.handle(envelope(1, epoch=1, op='speech.synthesize', text='合成中'))
        for _ in range(100):
            if started.is_set(): break
            await asyncio.sleep(.005)
        assert started.is_set()
        await worker.handle(dict(protocol=1, rpc_id='r2', op='control', boot_id='operator-boot', epoch=2, action='pause'))
        await worker.synthesis_task
        assert next(reply for reply in replies if reply['rpc_id'] == 'r1')['error'] == 'cancelled'
        await worker.handle(envelope(3, epoch=2, op='speech.synthesize', text='不能并发第二次'))
        await worker.synthesis_task
        assert replies[-1]['error'] == 'synthesis_busy'
        release.set()
        for _ in range(100):
            if finished.is_set(): break
            await asyncio.sleep(.005)
        assert finished.is_set() and not ports.audio.messages
        assert 'PRIVATE' not in json.dumps(replies)
        await worker.close()
    asyncio.run(run())
