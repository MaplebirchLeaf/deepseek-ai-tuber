"""Local operator pause, cancellation and input limits for the original core."""
from contextlib import contextmanager
import math
import threading
import time
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict

from utils.local_api import operator_request


class RuntimeRejected(ValueError):
    pass


class RuntimeControl:
    def __init__(self, config, handle=None, clock=time.monotonic, supported_player=True):
        self.max_pending = config.get('max_pending', 8)
        self.min_interval = config.get('min_interval_seconds', 1.0)
        start_paused = config.get('start_paused', False)
        if type(start_paused) is not bool:
            raise ValueError('start_paused 须为布尔值。')
        if type(self.max_pending) is not int or not 1 <= self.max_pending <= 100:
            raise ValueError('聊天待处理上限须为 1–100 的整数。')
        if (type(self.min_interval) not in (int, float) or not math.isfinite(self.min_interval)
                or not 0 <= self.min_interval <= 60):
            raise ValueError('聊天最小间隔须为 0–60 秒。')
        self.handle, self.clock = handle, clock
        self.supported_player = supported_player
        self.lock, self.action_lock = threading.RLock(), threading.Lock()
        self.local = threading.local()
        self.mode = 'paused' if start_paused or not supported_player else 'running'
        self.audio_muted = not supported_player
        self.epoch = self.playback_epoch = self.sound_epoch = 0
        self.pending = {}
        self.next_ticket = 0
        self.last_admitted = float('-inf')
        self.rejected_count = 0
        self.last_rejection = ''
        self.clearing = False

    def status(self):
        with self.lock:
            return {'mode': self.mode, 'epoch': self.epoch, 'playback_epoch': self.playback_epoch,
                    'sound_epoch': self.sound_epoch, 'pending': len(self.pending),
                    'max_pending': self.max_pending, 'min_interval_seconds': self.min_interval,
                    'rejected_count': self.rejected_count, 'last_rejection': self.last_rejection,
                    'audio_muted': self.audio_muted, 'supported_player': self.supported_player}

    def admit(self, data):
        with self.lock:
            reason = ''
            if self.mode != 'running' or self.clearing:
                reason = '当前暂停或急停，未接受新聊天。'
            elif len(self.pending) >= self.max_pending:
                reason = '聊天队列已满，请稍后再试。'
            elif self.clock() - self.last_admitted < self.min_interval:
                reason = '聊天输入超过全局频率限制，请稍后再试。'
            if reason:
                self.rejected_count += 1
                self.last_rejection = reason
                raise RuntimeRejected(reason)
            self.next_ticket += 1
            self.pending[self.next_ticket] = self.epoch
            self.last_admitted = self.clock()
            return {**data, '_runtime_epoch': self.epoch, '_runtime_ticket': self.next_ticket}

    def finish(self, data):
        with self.lock:
            self.pending.pop(data.get('_runtime_ticket'), None)

    def context_epoch(self):
        return getattr(self.local, 'epoch', None)

    @contextmanager
    def scope(self, data):
        old = self.context_epoch()
        with self.lock:
            epoch, ticket = data.get('_runtime_epoch'), data.get('_runtime_ticket')
            valid = (type(ticket) is int and self.pending.get(ticket) == epoch and self.accepts(epoch))
        self.local.epoch = epoch
        try:
            yield valid
        finally:
            self.local.epoch = old
            self.finish(data)

    def capture(self, data):
        with self.lock:
            epoch = data.get('_runtime_epoch', self.context_epoch())
            if epoch is None:
                epoch = self.epoch
            data['_runtime_epoch'] = epoch
            return epoch if self.accepts(epoch) else None

    def accepts(self, epoch):
        with self.lock:
            return (type(epoch) is int and self.mode == 'running' and not self.clearing
                    and epoch == self.epoch)

    def playback_valid(self, epoch):
        with self.lock:
            return type(epoch) is int and not self.audio_muted and epoch == self.playback_epoch

    def sound_valid(self, epoch):
        with self.lock:
            return type(epoch) is int and not self.audio_muted and epoch == self.sound_epoch

    def guard_generation(self, epoch, action):
        with self.lock:
            if not self.accepts(epoch):
                return False
            action()
            return True

    def guard_playback(self, epoch, action):
        with self.lock:
            if not self.playback_valid(epoch):
                return False
            action()
            return True

    def guard_sound(self, epoch, action):
        with self.lock:
            if not self.sound_valid(epoch):
                return False
            action()
            return True

    def _control_game(self, action):
        game = getattr(self.handle, 'game_agent', None)
        if game is None or not game.enabled or action == 'resume':
            return
        mode = game.status()['mode']
        if action in ('pause', 'clear_chat'):
            if mode == 'estopped':
                return
            action = 'pause'
        if action == 'reset' and mode != 'estopped':
            return
        game.control(action)

    def control(self, action):
        if action not in ('pause', 'resume', 'clear_chat', 'estop', 'reset'):
            raise ValueError('未知运行控制。')
        with self.action_lock:
            game = getattr(self.handle, 'game_agent', None)
            with self.lock:
                if self.mode == 'estopped' and action in ('pause', 'resume'):
                    raise ValueError('急停已锁存，请先人工复位，再继续聊天。')
                if action == 'reset' and self.mode != 'estopped':
                    raise ValueError('当前没有需要解除的急停锁存。')
                if action == 'resume' and not self.supported_player:
                    raise ValueError('当前运行控制仅支持本地 pygame 播放器。')
                if ((action == 'resume' and self.mode == 'running')
                        or (action == 'pause' and self.mode == 'paused' and not (game is not None and game.enabled))):
                    return self.status()
                self.epoch += 1
                self.pending.clear()
                self.clearing = True
                if action in ('clear_chat', 'estop'):
                    self.playback_epoch += 1
                if action == 'estop':
                    self.sound_epoch += 1
                    self.mode, self.audio_muted = 'estopped', True
                elif action == 'reset':
                    self.mode = 'paused'
                elif action == 'resume':
                    self.mode, self.audio_muted = 'running', False
                    self.last_admitted = float('-inf')
                elif action == 'pause':
                    self.mode = 'paused'
            try:
                try:
                    # Game cancellation owns a separate epoch; never acquire its
                    # lock while holding the runtime/audio generation lock.
                    self._control_game(action)
                finally:
                    if self.handle is not None:
                        self.handle._runtime_clear_inputs()
                        if action == 'clear_chat':
                            self.handle._runtime_clear_chat()
                        elif action == 'estop':
                            self.handle._runtime_estop()
            finally:
                with self.lock:
                    self.clearing = False
            return self.status()


class RuntimeAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['pause', 'resume', 'clear_chat', 'estop', 'reset']


def register_runtime_api(app, handle):
    @app.get('/runtime/status')
    def status(request: Request):
        operator_request(request)
        return {'code': 200, 'data': handle.runtime_control.status()}

    @app.post('/runtime/control')
    def control(request: Request, body: RuntimeAction):
        operator_request(request, write=True)
        try:
            return {'code': 200, 'data': handle.runtime_control.control(body.action)}
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
