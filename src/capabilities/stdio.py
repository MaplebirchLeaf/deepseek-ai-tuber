"""Bounded JSONL capability RPC. Control input stays responsive during provider I/O."""
import asyncio
from dataclasses import asdict
import json
import logging
from pathlib import Path
import re
import secrets
import threading
from .executor import CapabilityRejected, CommandEnvelope, gift_gesture
from .provider import ProviderRateLimited

MAX_FRAME = 2*1024*1024
BASE = {'protocol', 'rpc_id', 'op'}
OWNER = {'boot_id', 'epoch', 'actor'}
ENVELOPE = OWNER | {'command_id'}
GAME_GENERATION = {'game_generation'}
PARAMETERS = {
    'hello': set(), 'owner.register': {'boot_id', 'epoch'}, 'control': {'boot_id', 'epoch', 'action'},
    'provider.complete': ENVELOPE | {'body'}, 'speech.enqueue': ENVELOPE | {'text'},
    'provider.cancel_plan': ENVELOPE | GAME_GENERATION | {'planning_id'},
    'speech.gift': ENVELOPE | {'text', 'gesture'},
    'speech.priority': ENVELOPE | {'text'}, 'speech.background': ENVELOPE | {'text'}, 'speech.synthesize': ENVELOPE | {'text'},
    'speech.cancel': ENVELOPE, 'speech.register_asset': ENVELOPE | {'file_path'},
    'stage.perform': ENVELOPE | {'name'}, 'stage.react': ENVELOPE | {'gesture'},
    'speech.replay': ENVELOPE | {'asset_id', 'content'},
    'music.play': ENVELOPE | {'query'}, 'music.skip': ENVELOPE, 'music.stop': ENVELOPE,
    'music.volume': ENVELOPE | {'percent'}, 'music.status': OWNER, 'game.status': OWNER,
    'game.state': OWNER,
    'speech.status': OWNER,
    'broadcast.poll': OWNER, 'broadcast.ack': OWNER | {'batch_id'},
    'game.control': ENVELOPE | GAME_GENERATION | {'action'}, 'game.observe': ENVELOPE | GAME_GENERATION,
    'game.move': ENVELOPE | GAME_GENERATION | {'x', 'y'}, 'game.click': ENVELOPE | GAME_GENERATION | {'x', 'y'},
    'game.right_click': ENVELOPE | GAME_GENERATION | {'x', 'y'},
    'game.drag': ENVELOPE | GAME_GENERATION | {'fromX', 'fromY', 'toX', 'toY'},
    'game.reference.search': ENVELOPE | GAME_GENERATION | {'query'},
    'game.reference.read': ENVELOPE | GAME_GENERATION | {'title'},
    'game.reference.status': ENVELOPE | GAME_GENERATION,
}


def decode(line):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value: raise ValueError('duplicate_field')
            value[key] = item
        return value
    value = json.loads(line, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid_number')))
    if (type(value) is not dict or type(value.get('protocol')) is not int or value['protocol'] != 1
            or type(value.get('rpc_id')) is not str or not re.fullmatch(r'r[0-9]{1,20}', value['rpc_id'])
            or int(value['rpc_id'][1:]) >= 2**64):
        raise ValueError('invalid_header')
    return value


class Worker:
    def __init__(self, ports, write):
        self.ports, self.write = ports, write
        self._output = asyncio.Lock()
        self.provider_task = self.game_task = self.synthesis_task = None
        self.broadcast_task = None
        self.state_task = None
        self.stage_task = None
        self.state_thread = None
        self.assets = {}
        self.closed = False
        self._registered_boot = None
        self._thinking = None
        self.provider_plan = None

    def begin_thinking(self, lease, actor):
        if not lease.is_current(): raise CapabilityRejected('cancelled')
        token = object()
        self._thinking = (token, actor, lease)
        self.notify_thinking(True, actor)
        return token

    def end_thinking(self, token=None):
        current = self._thinking
        if current is None or (token is not None and token is not current[0]): return
        self._thinking = None
        self.notify_thinking(False, current[1])

    def notify_thinking(self, on, actor):
        # Presentation failure must never change a provider result or expose it.
        try: self.ports.notify_thinking(on, actor)
        except Exception: pass

    async def reply(self, rpc_id, *, result=None, error=None, retry_after_seconds=None):
        if self.closed: return
        value = {'protocol': 1, 'rpc_id': rpc_id, 'ok': error is None}
        value.update({'result': result} if error is None else {'error': error})
        if error == 'provider_rate_limited':
            if type(retry_after_seconds) is int and 1 <= retry_after_seconds <= 300:
                value['retry_after_seconds'] = retry_after_seconds
            else:
                value = {'protocol': 1, 'rpc_id': rpc_id, 'ok': False, 'error': 'invalid_response'}
        elif retry_after_seconds is not None:
            value = {'protocol': 1, 'rpc_id': rpc_id, 'ok': False, 'error': 'invalid_response'}
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()+b'\n'
            if len(encoded)>MAX_FRAME: raise ValueError('oversized_response')
        except (ValueError, TypeError, UnicodeError):
            encoded = json.dumps({'protocol': 1, 'rpc_id': rpc_id, 'ok': False, 'error': 'invalid_response'}).encode()+b'\n'
        async with self._output:
            self.write(encoded)

    def envelope(self, data):
        return CommandEnvelope(data['boot_id'], data['epoch'], data['command_id'], data['actor'])

    async def background(self, rpc_id, lease, operation, *args, plan=None, request_class=None):
        if plan is not None:
            plan['started'] = True
        try:
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            if plan is not None and plan['preempted']:
                raise CapabilityRejected('provider_preempted')
            if operation == 'provider':
                token = self.begin_thinking(lease, args[1])
                try:
                    if not lease.is_current(): raise CapabilityRejected('cancelled')
                    completion = (self.ports.provider.complete(*args, request_class=request_class)
                                  if request_class is not None else self.ports.provider.complete(*args))
                    value = {'completion': await completion}
                finally:
                    self.end_thinking(token)
            else:
                # A bounded, daemon executor avoids asyncio.run waiting for an
                # uninterruptible Unix RPC after stdin EOF. No game is killed.
                loop = asyncio.get_running_loop(); future = loop.create_future()
                def execute():
                    try:
                        execute_port = getattr(self.ports, {'game':'game_execute', 'synthesis':'synthesize',
                                                          'stage':'stage'}[operation])
                        outcome, error = execute_port(*args, lease), None
                    except Exception as caught: outcome, error = None, caught
                    def finish():
                        if future.done(): return
                        if error is None: future.set_result(outcome)
                        else: future.set_exception(error)
                    try: loop.call_soon_threadsafe(finish)
                    except RuntimeError: pass
                threading.Thread(target=execute, name=f'bounded-{operation}-command', daemon=True).start()
                value = await future
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            if plan is not None and plan['preempted']:
                raise CapabilityRejected('provider_preempted')
            await self.reply(rpc_id, result=value)
        except asyncio.CancelledError:
            await self.reply(rpc_id, error='provider_preempted' if plan is not None and plan['preempted'] and lease.is_current() else 'cancelled')
        except ProviderRateLimited as error:
            await self.reply(rpc_id, error=error.code, retry_after_seconds=error.retry_after_seconds)
        except CapabilityRejected as error:
            code = ('cancelled' if error.code in ('welcome_timeout', 'provider_unavailable', 'provider_cooling_down')
                    and not lease.is_current() else error.code)
            await self.reply(rpc_id, error=code)
        except Exception:
            error = ('provider_preempted' if plan is not None and plan['preempted'] and lease.is_current()
                     else {'provider':'provider_failed','game':'game_failed','synthesis':'synthesis_failed',
                           'stage':'stage_unavailable'}[operation])
            await self.reply(rpc_id, error=error)
        finally:
            if plan is not None and self.provider_plan is plan:
                self.provider_plan = None

    def revoke_background(self):
        self.end_thinking()
        self.provider_plan = None
        for task in (self.provider_task, self.game_task, self.synthesis_task, self.broadcast_task, self.state_task, self.stage_task):
            if task is not None and not task.done(): task.cancel()
        self.ports.cancel_stage()
        self.ports.game_mode = 'manual'
        self.ports.game_epoch += 1
        self.ports.reset_game_reference()

    async def game_state_query(self, rpc, data):
        # This read may need bounded cold discovery. Keep control/estop on the
        # event loop responsive and discard a late sample after owner changes.
        try:
            loop = asyncio.get_running_loop(); future = loop.create_future()
            def execute():
                try: value, error = self.ports.game_state(), None
                except Exception as caught: value, error = None, caught
                def finish():
                    if future.done(): return
                    if error is None: future.set_result(value)
                    else: future.set_exception(error)
                try: loop.call_soon_threadsafe(finish)
                except RuntimeError: pass
            self.state_thread = threading.Thread(target=execute, name='bounded-game-state', daemon=True)
            self.state_thread.start()
            value = await future
            self.ports.executor.check_owner(data['boot_id'], data['epoch'], data['actor'])
            await self.reply(rpc, result=value)
        except asyncio.CancelledError:
            await self.reply(rpc, error='cancelled')
        except Exception:
            await self.reply(rpc, error='game_state_unavailable')

    async def broadcast_query(self, rpc, data):
        try:
            loop=asyncio.get_running_loop(); future=loop.create_future()
            def execute():
                try:
                    value = self.ports.broadcast.poll() if data['op']=='broadcast.poll' else self.ports.broadcast.ack(data['batch_id'])
                    error = None
                except Exception as caught: value, error = None, caught
                def finish():
                    if future.done(): return
                    if error is None: future.set_result(value)
                    else: future.set_exception(error)
                try: loop.call_soon_threadsafe(finish)
                except RuntimeError: pass
            threading.Thread(target=execute,name='bounded-broadcast-query',daemon=True).start()
            result=await future
            self.ports.executor.check_owner(data['boot_id'],data['epoch'],data['actor'])
            await self.reply(rpc,result=result)
        except asyncio.CancelledError:
            await self.reply(rpc,error='cancelled')
        except CapabilityRejected as error:
            await self.reply(rpc,error=error.code)
        except Exception:
            await self.reply(rpc,error='broadcast_source_unavailable')

    def register_asset(self, file_path):
        if type(file_path) is not str or len(self.assets)>=64: raise CapabilityRejected('invalid_asset')
        path = Path(file_path)
        if not path.is_absolute() or path.is_symlink(): raise CapabilityRejected('invalid_asset')
        path = path.resolve()
        if (not path.is_relative_to((self.ports.root/'out').resolve()) or not path.is_file()
                or path.suffix.lower() not in ('.mp3', '.wav', '.ogg', '.flac')):
            raise CapabilityRejected('invalid_asset')
        info = path.stat()
        asset = secrets.token_hex(16)
        self.assets[asset] = (path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
        return {'asset_id': asset}

    async def handle(self, data):
        rpc, op = data['rpc_id'], data.get('op')
        try:
            plan_fields = op == 'provider.complete' and set(data) == BASE | PARAMETERS['provider.complete'] | {'planning_id','game_generation'}
            social_fields = op == 'provider.complete' and set(data) == BASE | PARAMETERS['provider.complete'] | {'request_class'}
            if type(op) is not str or op not in PARAMETERS or (set(data) != BASE | PARAMETERS[op] and not plan_fields and not social_fields):
                raise CapabilityRejected('invalid_request')
            if social_fields and (type(data['request_class']) is not str or data['request_class'] not in ('welcome','gift')):
                raise CapabilityRejected('invalid_request')
            executor = self.ports.executor
            if op == 'hello':
                result = {'ready': True, 'mode': 'mock' if self.ports.mock else 'live',
                          'music_actions': ['play', 'skip', 'stop', 'volume'], 'music_query_max_chars': 120}
            elif op == 'owner.register':
                result = executor.register_boot(data['boot_id'], data['epoch'])
                if self._registered_boot != data['boot_id']:
                    self.revoke_background()
                    self.ports.game_generation = 0
                self._registered_boot = data['boot_id']
            elif op == 'control':
                result = executor.control(data['boot_id'], data['epoch'], data['action'])
                if data['action'] != 'resume': self.revoke_background()
                else:
                    self.ports.reset_game_reference()
                    self.ports.cancel_stage()
                    if self._thinking is not None and not self._thinking[2].is_current(): self.end_thinking()
                if data['action'] == 'estop' and self.ports.songs is not None: self.ports.songs.control('stop')
            elif op in ('music.status', 'game.status', 'speech.status'):
                executor.check_owner(data['boot_id'], data['epoch'], data['actor'])
                if op == 'speech.status': result = self.ports.speech_status()
                else: result = self.ports.music('status', {}) if op == 'music.status' else self.ports.game_status()
            elif op == 'game.state':
                executor.check_owner(data['boot_id'], data['epoch'], data['actor'])
                if data['actor'] != 'main': raise CapabilityRejected('invalid_actor')
                if ((self.state_task is not None and not self.state_task.done())
                        or (self.state_thread is not None and self.state_thread.is_alive())):
                    raise CapabilityRejected('game_state_busy')
                self.state_task = asyncio.create_task(self.game_state_query(rpc, data))
                return
            elif op in ('broadcast.poll','broadcast.ack'):
                executor.check_owner(data['boot_id'],data['epoch'],data['actor'])
                if data['actor']!='main': raise CapabilityRejected('invalid_actor')
                if self.broadcast_task is not None and not self.broadcast_task.done(): raise CapabilityRejected('broadcast_busy')
                if op=='broadcast.ack' and (type(data['batch_id']) is not str or not 1<=len(data['batch_id'])<=96 or any(ord(c)<32 or ord(c)==127 for c in data['batch_id'])):
                    raise CapabilityRejected('invalid_broadcast_batch')
                self.broadcast_task=asyncio.create_task(self.broadcast_query(rpc,data))
                return
            elif op in ('speech.enqueue', 'speech.priority', 'speech.gift', 'speech.background'):
                if op == 'speech.background' and data['actor'] != 'main': raise CapabilityRejected('invalid_actor')
                result = asdict(executor.enqueue_speech(self.envelope(data), data['text'],
                    priority='high' if op in ('speech.priority','speech.gift') else 'background' if op == 'speech.background' else 'normal',
                    gesture=gift_gesture(data['gesture']) if op == 'speech.gift' else None))
            elif op == 'speech.cancel':
                result = asdict(executor.cancel_speech(self.envelope(data))); self.revoke_background()
            elif op == 'provider.cancel_plan':
                if data['actor'] != 'main': raise CapabilityRejected('invalid_actor')
                executor.check_owner(data['boot_id'],data['epoch'],data['actor'])
                self.ports.check_game_generation(data['game_generation'])
                lease = executor.claim(self.envelope(data))
                if type(data['planning_id']) is not str or not re.fullmatch(r'[A-Za-z0-9:._-]{1,128}',data['planning_id']):
                    raise CapabilityRejected('invalid_planning_id')
                plan = self.provider_plan
                matched = (plan is not None and plan['identity'] == (data['boot_id'],data['epoch'],data['game_generation'],data['planning_id'])
                    and plan['lease'].is_current() and lease.is_current() and self.provider_task is not None and not self.provider_task.done())
                if matched:
                    plan['preempted'] = True
                    if plan['started']:
                        self.provider_task.cancel()
                result = {'requested':matched}
            else:
                if op.startswith('game.'):
                    executor.check_owner(data['boot_id'], data['epoch'], data['actor'])
                    if data['actor'] != 'main': raise CapabilityRejected('invalid_actor')
                    self.ports.check_game_generation(data['game_generation'], new=op == 'game.control')
                if op == 'provider.complete' and self.provider_task is not None and not self.provider_task.done():
                    raise CapabilityRejected('provider_busy')
                if op == 'speech.synthesize':
                    executor.validate_text(data['text'])
                    if self.ports.runtime.status()['mode'] == 'estopped':
                        raise CapabilityRejected('not_running')
                    if self.synthesis_task is not None and not self.synthesis_task.done():
                        raise CapabilityRejected('synthesis_busy')
                if op in ('game.observe', 'game.move', 'game.click', 'game.right_click', 'game.drag'):
                    for key in PARAMETERS[op]-ENVELOPE-GAME_GENERATION:
                        if type(data[key]) is not int or not 0 <= data[key] < 4096:
                            raise CapabilityRejected('invalid_coordinates')
                    if self.game_task is not None and not self.game_task.done(): raise CapabilityRejected('game_busy')
                if op.startswith('stage.') and self.stage_task is not None and not self.stage_task.done():
                    raise CapabilityRejected('stage_busy')
                cleanup = op in ('speech.register_asset', 'speech.synthesize', 'music.stop', 'music.volume') or (
                    op == 'game.control' and data['action'] in ('pause', 'takeover', 'estop'))
                lease = executor.claim(self.envelope(data), require_running=not cleanup,
                    allow_paused=op in ('music.play', 'music.skip'))
                if op.startswith('stage.'):
                    self.stage_task = asyncio.create_task(self.background(rpc, lease, 'stage', op.split('.')[1],
                        {key:data[key] for key in PARAMETERS[op]-ENVELOPE}, data['actor']))
                    return
                if op == 'provider.complete':
                    plan = None
                    if plan_fields:
                        if (data['actor'] != 'main' or type(data['body']) is not dict
                                or data['body'].get('response_format') != {'type':'json_object'}
                                or any(key in data['body'] for key in ('tools','tool_choice','functions','function_call'))
                                or self.ports.game_mode != 'auto'
                                or type(data['planning_id']) is not str
                                or not re.fullmatch(r'[A-Za-z0-9:._-]{1,128}',data['planning_id'])):
                            raise CapabilityRejected('invalid_game_plan')
                        self.ports.check_game_generation(data['game_generation'])
                        plan = {'identity':(data['boot_id'],data['epoch'],data['game_generation'],data['planning_id']),
                                'lease':lease,'preempted':False,'started':False}
                    self.provider_plan = plan
                    self.provider_task = asyncio.create_task(self.background(rpc, lease, 'provider', data['body'], data['actor'],
                        plan=plan, request_class=data.get('request_class')))
                    return
                if op == 'speech.synthesize':
                    self.synthesis_task = asyncio.create_task(self.background(rpc, lease, 'synthesis', data['text'], data['actor']))
                    return
                if op in ('game.observe', 'game.move', 'game.click', 'game.right_click', 'game.drag'):
                    self.game_task = asyncio.create_task(self.background(rpc, lease, 'game', op.split('.')[1],
                        {key: data[key] for key in PARAMETERS[op]-ENVELOPE-GAME_GENERATION}, data['game_generation']))
                    return
                if op == 'speech.register_asset': result = self.register_asset(data['file_path'])
                elif op == 'speech.replay':
                    record = self.assets.get(data['asset_id']) if type(data['asset_id']) is str else None
                    if record is None or type(data['content']) is not str or len(data['content'])>1000:
                        raise CapabilityRejected('invalid_asset')
                    path, signature = record; info = path.stat()
                    if signature != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                        raise CapabilityRejected('asset_changed')
                    result = self.ports.replay(path, data['content'], data['actor'], lease)
                elif op == 'game.control': result = self.ports.game_control(data['action'], data['game_generation'])
                elif op.startswith('game.reference.'):
                    result = self.ports.game_reference(op.rsplit('.',1)[1],
                        {key:data[key] for key in PARAMETERS[op]-ENVELOPE-GAME_GENERATION},
                        data['game_generation'],lease,data['boot_id'],data['epoch'])
                else: result = self.ports.music(op.split('.')[1], data)
            await self.reply(rpc, result=result)
        except CapabilityRejected as error:
            await self.reply(rpc, error=error.code)
        except Exception:
            await self.reply(rpc, error='execution_failed')

    async def close(self):
        if self.closed:
            return
        self.closed = True
        self.revoke_background()
        self.ports.broadcast.close()
        await asyncio.gather(*(task for task in (self.provider_task, self.game_task, self.synthesis_task, self.broadcast_task, self.state_task, self.stage_task)
                               if task is not None), return_exceptions=True)
        self.assets.clear()
        try:
            close_provider = getattr(self.ports.provider, 'aclose', None)
            if close_provider is not None:
                await close_provider()
        except Exception:
            logging.getLogger(__name__).warning('provider_shutdown_failed')
        finally:
            self.ports.close()


async def serve(reader, write, ports):
    worker = Worker(ports, write)
    try:
        while line := await reader.readline():
            if len(line)>MAX_FRAME or not line.endswith(b'\n'): break
            try: data = decode(line)
            except (ValueError, UnicodeError): break
            await worker.handle(data)
    finally:
        await worker.close()
