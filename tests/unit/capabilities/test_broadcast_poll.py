"""Owned event polling using synthetic sources only; no companion/network/audio."""
import asyncio
import json
import threading

from capabilities.live import MediaPorts
from capabilities.stdio import Worker


def owner(rpc, op, epoch=0, **fields):
    return dict(protocol=1, rpc_id=rpc, op=op, boot_id='feed-test', epoch=epoch,
                **({} if op in ('owner.register', 'control') else {'actor': 'main'}), **fields)


def test_poll_and_ack_are_owned_queries_available_while_paused_not_model_tools():
    async def run():
        ports, replies = MediaPorts(mock=True), []
        class Source:
            def poll(self):
                return {'connection':'waiting_live','source_instance':'synthetic','room_key':None,
                        'heartbeat_at':0,'degraded':False,'batch_id':'','events':[]}
            def ack(self, batch_id):
                return {'acknowledged':batch_id=='known'}
            def close(self): pass
        ports.broadcast = Source()
        worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        await worker.handle(owner('r1','owner.register'))
        await worker.handle(owner('r2','broadcast.poll'))
        await worker.broadcast_task
        assert replies[-1]['ok'] and replies[-1]['result']['connection']=='waiting_live'
        await worker.handle(owner('r3','broadcast.ack',batch_id='known'))
        await worker.broadcast_task
        assert replies[-1]['result']=={'acknowledged':True}
        await worker.handle(dict(owner('r4','broadcast.poll'),source='forged'))
        assert replies[-1]['error']=='invalid_request'
        await worker.handle(owner('r5','broadcast.poll',epoch=1))
        assert replies[-1]['error']=='stale_generation'
        await worker.close()
    asyncio.run(run())


def test_blocked_poll_does_not_block_pause_or_publish_a_late_old_owner_result():
    async def run():
        ports, replies = MediaPorts(mock=True), []
        entered, release = threading.Event(), threading.Event()
        class Source:
            def poll(self):
                entered.set(); release.wait(2)
                return {'private':'LATE_SOURCE_MUST_NOT_ESCAPE'}
            def close(self): release.set()
        ports.broadcast=Source()
        worker=Worker(ports,lambda line:replies.append(json.loads(line)))
        await worker.handle(owner('r1','owner.register'))
        await worker.handle(owner('r2','control',epoch=1,action='resume'))
        await worker.handle(owner('r3','broadcast.poll',epoch=1))
        for _ in range(100):
            if entered.is_set(): break
            await asyncio.sleep(.002)
        assert entered.is_set()
        task=worker.broadcast_task
        await asyncio.wait_for(worker.handle(owner('r4','control',epoch=2,action='pause')),.2)
        release.set(); await task
        late=next(reply for reply in replies if reply['rpc_id']=='r3')
        assert not late['ok'] and late['error']=='cancelled'
        assert 'LATE_SOURCE_MUST_NOT_ESCAPE' not in json.dumps(replies)
        await worker.close()
    asyncio.run(run())
