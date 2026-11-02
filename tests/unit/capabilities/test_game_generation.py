"""Host game generations fence delayed plans independently of chat epochs."""
import asyncio
import json
import threading

from capabilities.live import MediaPorts
from capabilities.stdio import Worker


def command(sequence, op, *, generation=1, epoch=1, boot='game-boot', actor='main', **fields):
    return dict(protocol=1, rpc_id=f'r{sequence}', op=op, boot_id=boot, epoch=epoch,
                command_id=f'cmd-{sequence}', actor=actor, game_generation=generation, **fields)


async def setup():
    replies = []; ports = MediaPorts(mock=True)
    worker = Worker(ports, lambda line: replies.append(json.loads(line)))
    await worker.handle(dict(protocol=1, rpc_id='r0', op='owner.register', boot_id='game-boot', epoch=0))
    await worker.handle(dict(protocol=1, rpc_id='r1', op='control', boot_id='game-boot', epoch=1, action='resume'))
    return ports, worker, replies


def test_game_controls_require_positive_u64_strict_increase_and_only_current_owner_resets():
    async def run():
        ports, worker, replies = await setup()
        for sequence, invalid in enumerate((0, -1, True, '1', 2**64), start=2):
            await worker.handle(command(sequence, 'game.control', generation=invalid, action='resume'))
            assert replies[-1]['error'] == 'invalid_game_generation'
        await worker.handle(command(8, 'game.control', generation=7, action='resume'))
        assert replies[-1]['result']['game_generation'] == 7
        for sequence, action in ((9, 'pause'), (10, 'resume')):
            await worker.handle(command(sequence, 'game.control', generation=7, action=action))
            assert replies[-1]['error'] == 'stale_game_generation'
        await worker.handle(dict(protocol=1, rpc_id='r11', op='owner.register', boot_id='game-boot', epoch=1))
        assert ports.game_generation == 7  # Idempotent owner registration cannot revive an old plan.
        await worker.handle(command(12, 'game.control', generation=1, epoch=0, boot='old-boot', action='resume'))
        assert replies[-1]['error'] == 'stale_generation'
        await worker.handle(command(13, 'game.control', generation=8, actor='pet', action='resume'))
        assert replies[-1]['error'] == 'invalid_actor'
        await worker.handle(dict(protocol=1, rpc_id='r14', op='owner.register', boot_id='new-boot', epoch=0))
        assert ports.game_generation == 0 and ports.game_mode == 'manual'
        await worker.close()
    asyncio.run(run())


def test_stale_plan_cannot_execute_after_game_takeover_resume_in_same_chat_epoch():
    async def run():
        ports, worker, replies = await setup()
        await worker.handle(command(2, 'game.control', generation=10, action='resume'))
        await worker.handle(command(3, 'game.control', generation=11, action='takeover'))
        await worker.handle(command(4, 'game.control', generation=12, action='resume'))
        for sequence, op, fields in [(5, 'game.observe', {}), (6, 'game.move', {'x':1,'y':2}),
                                     (7, 'game.click', {'x':1,'y':2}),
                                     (8, 'game.drag', {'fromX':1,'fromY':2,'toX':3,'toY':4})]:
            await worker.handle(command(sequence, op, generation=10, **fields))
            assert replies[-1]['error'] == 'stale_game_generation'
        await worker.handle(command(9, 'game.click', generation=12, x=1, y=2))
        await worker.game_task
        assert replies[-1]['ok'] and replies[-1]['result']['simulated'] is True
        assert ports.executor.status()['epoch'] == 1  # Chat never needed a pause.
        await worker.close()
    asyncio.run(run())


def test_game_generation_is_checked_again_inside_the_physical_backend_before_input_and_reply():
    async def run():
        ports, worker, replies = await setup()
        started, release, completed = threading.Event(), threading.Event(), threading.Event()
        inputs = []
        class Backend:
            latest_image = {'type':'image_url','image_url':{'url':'fixture only','detail':'original'}}
            def execute(self, operation, parameters, is_current):
                started.set(); release.wait(2)
                if is_current(): inputs.append(operation)
                completed.set()
                return {'width':100,'height':100}
        ports.mock = False; ports.game = Backend()
        await worker.handle(command(2, 'game.control', generation=1, action='resume'))
        await worker.handle(command(3, 'game.click', generation=1, x=1, y=2))
        for _ in range(100):
            if started.is_set(): break
            await asyncio.sleep(.005)
        assert started.is_set()
        await worker.handle(command(4, 'game.control', generation=2, action='takeover'))
        await worker.handle(command(5, 'game.control', generation=3, action='resume'))
        release.set(); await worker.game_task
        assert completed.is_set() and not inputs
        assert next(reply for reply in replies if reply['rpc_id']=='r3')['error'] == 'cancelled'
        await worker.close()
    asyncio.run(run())
