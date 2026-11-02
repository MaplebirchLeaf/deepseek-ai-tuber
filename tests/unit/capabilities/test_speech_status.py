"""Cheap queue-state queries, without a real Audio instance or media I/O."""
import asyncio
import json
import threading
from types import SimpleNamespace

from capabilities.live import MediaPorts
from capabilities.stdio import Worker


def test_mock_status_is_owner_bound_and_does_not_consume_command_ledger():
    async def run():
        replies = []; ports = MediaPorts(mock=True)
        worker = Worker(ports, lambda line: replies.append(json.loads(line)))
        ports.executor.register_boot('status-boot')
        for index, actor in enumerate(('main', 'pet')):
            await worker.handle(dict(protocol=1, rpc_id=f'r{index}', op='speech.status',
                boot_id='status-boot', epoch=0, actor=actor))
            assert replies[-1]['result'] == {'speech_active': False, 'queued_speech': 0, 'queued_synthesis': 0}
        assert ports.executor.status()['commands_seen'] == 0
        await worker.handle(dict(protocol=1, rpc_id='r3', op='speech.status',
            boot_id='old-boot', epoch=0, actor='main'))
        assert replies[-1]['error'] == 'stale_generation'
        assert ports.executor.status()['commands_seen'] == 0
        await worker.close()
    asyncio.run(run())


def test_real_port_snapshot_counts_locked_queues_and_keeps_inflight_tts_busy():
    ports = MediaPorts.__new__(MediaPorts); ports.mock = False
    audio = SimpleNamespace(message_queue_lock=threading.RLock(), voice_tmp_path_queue_lock=threading.RLock(),
        message_queue=[{'content': 'PRIVATE'}], voice_tmp_path_queue=[{}, {}],
        _speech_synthesis_inflight=0, speech_active=lambda: True)
    ports.audio = audio
    assert ports.speech_status() == {'speech_active': True, 'queued_speech': 2, 'queued_synthesis': 1}
    audio.message_queue.clear(); audio.voice_tmp_path_queue.clear(); audio.speech_active = lambda: False
    audio._speech_synthesis_inflight = 1
    assert ports.speech_status() == {'speech_active': True, 'queued_speech': 0, 'queued_synthesis': 0}
    audio._speech_synthesis_inflight = 0
    assert ports.speech_status() == {'speech_active': False, 'queued_speech': 0, 'queued_synthesis': 0}
    assert 'PRIVATE' not in json.dumps(ports.speech_status())
