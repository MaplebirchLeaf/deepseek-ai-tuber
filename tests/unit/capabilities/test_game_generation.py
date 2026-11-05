"""Host game generations fence delayed plans independently of chat epochs."""
import asyncio
import json
import threading

from capabilities.live import MediaPorts
from capabilities.stdio import Worker


def test_readonly_state_requires_main_owner_no_caller_pid_and_does_not_block_pause():
    async def run():
        ports, worker, replies = await setup()
        started, release = threading.Event(), threading.Event()
        def read_state():
            started.set(); release.wait(2)
            return {'status': 'ok', 'source': 'live_process', 'store': {'cash': 550}}
        ports.game_state = read_state
        def request(sequence, **extra):
            return dict(protocol=1, rpc_id=f'r{sequence}', op='game.state',
                boot_id='game-boot', epoch=1, actor='main', **extra)
        try:
            invalid = request(2); invalid['actor'] = 'pet'
            await worker.handle(invalid)
            assert replies[-1]['error'] == 'invalid_actor'
            await worker.handle(request(3, pid=42))
            assert replies[-1]['error'] == 'invalid_request'
            await worker.handle(request(4))
            for _ in range(100):
                if started.is_set(): break
                await asyncio.sleep(.005)
            assert started.is_set()
            await worker.handle(request(5))
            assert replies[-1]['error'] == 'game_state_busy'
            await worker.handle(dict(protocol=1, rpc_id='r6', op='control',
                boot_id='game-boot', epoch=2, action='pause'))
            assert replies[-1]['result']['mode'] == 'paused'
            await worker.state_task
            assert next(r for r in replies if r['rpc_id']=='r4')['error'] == 'cancelled'
            fresh = request(7); fresh['epoch'] = 2
            await worker.handle(fresh)
            assert replies[-1]['error'] == 'game_state_busy'  # Cancel did not duplicate the live read.
        finally:
            release.set()
            if worker.state_thread: worker.state_thread.join(2)
            await worker.close()
    asyncio.run(run())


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


def test_right_click_uses_the_same_actor_generation_and_coordinate_fences():
    async def run():
        ports, worker, replies = await setup()
        await worker.handle(command(2, 'game.control', generation=2, action='resume'))
        await worker.handle(command(3, 'game.right_click', generation=1, x=1, y=2))
        assert replies[-1]['error'] == 'stale_game_generation'
        await worker.handle(command(4, 'game.right_click', generation=2, actor='pet', x=1, y=2))
        assert replies[-1]['error'] == 'invalid_actor'
        await worker.handle(command(5, 'game.right_click', generation=2, x=True, y=2))
        assert replies[-1]['error'] == 'invalid_coordinates'
        await worker.handle(command(6, 'game.right_click', generation=2, x=1, y=2))
        await worker.game_task
        assert replies[-1]['ok'] and replies[-1]['result']['operation'] == 'right_click'
        await worker.close()
    asyncio.run(run())


def test_game_generation_is_checked_again_inside_the_physical_backend_before_input_and_reply():
    async def run():
        ports, worker, replies = await setup()
        started, release, completed = threading.Event(), threading.Event(), threading.Event()
        inputs = []
        class Backend:
            frame_sha256, frame_sequence = None, 0
            frame_session_id = None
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


def test_owned_input_receipt_projects_only_versioned_action_metadata_and_preserves_observe_shape():
    from capabilities.executor import CommandEnvelope
    ports = MediaPorts(mock=True)
    class Backend:
        frame_sha256, frame_sequence = 'a'*64, 1
        frame_session_id = 'c'*64
        latest_image = {'type':'image_url','image_url':{'url':'fixture only','detail':'original'}}
        def execute(self, operation, parameters, is_current):
            assert is_current()
            self.frame_sha256, self.frame_sequence = 'b'*64, self.frame_sequence+1
            return {'width':100,'height':100,'parameters':dict(parameters),
                    'delivery':{'synchronized':True,'transport':'gamescope_eis','PRIVATE':'not retained'}}
    ports.mock=False; ports.game=Backend()
    ports.executor.register_boot('test-boot'); ports.executor.control('test-boot',1,'resume')
    ports.game_control('resume',1)
    lease=ports.executor.claim(CommandEnvelope('test-boot',1,'cmd-1','main'))
    parameters={'x':4,'y':5}
    result=ports.game_execute('click',parameters,1,lease)
    assert parameters=={'x':4,'y':5}
    assert result['diagnostic']=={'schema_version':1,'operation':'click','parameters':{'x':4,'y':5},'session_id':'c'*64,
        'before_sha256':'a'*64,'after_sha256':'b'*64,'before_sequence':1,'after_sequence':2,
        'delivery_synchronized':True,'transport':'gamescope_eis'}
    assert 'PRIVATE' not in json.dumps(result)
    observed=ports.game_execute('observe',{},1,lease)
    assert set(observed)=={'simulated','width','height','image','game_result'}
    ports.mock=True; ports.close()
