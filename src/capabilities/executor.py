# SPDX-License-Identifier: GPL-3.0-only
"""One owner authorizes speech; injected media executes it without a second brain.

The host supplies an existing RuntimeControl and a callback accepting SpeechRequest.
That callback builds a trusted audio message, adds request.markers(), then calls
request.publish(lambda: audio.audio_synthesis(message)) before returning. A blocking
synthesis callback uses that gate after synthesis; queued Audio keeps those markers
for its own later playback check. Detached callback publication is refused.
Neither caller text nor the envelope may
provide a file path, provider configuration, tool dictionary or runtime epoch.
"""
from dataclasses import dataclass, field
import re
import threading
from typing import Callable, Protocol


class CapabilityRejected(ValueError):
    """Only fixed reason codes cross the future transport boundary."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def gift_gesture(value):
    if type(value) is not str or value not in ('nod', 'look', 'tilt', 'bounce'):
        raise CapabilityRejected('invalid_gift_gesture')
    return value


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value):
        raise CapabilityRejected('invalid_identifier')
    return value


def _epoch(value):
    if type(value) is not int or not 0 <= value < 2**64:
        raise CapabilityRejected('invalid_epoch')
    return value


@dataclass(frozen=True)
class CommandEnvelope:
    boot_id: str = field(repr=False)
    epoch: int
    command_id: str = field(repr=False)
    actor: str

    def __post_init__(self):
        _identifier(self.boot_id)
        _epoch(self.epoch)
        _identifier(self.command_id)
        if type(self.actor) is not str or self.actor not in ('main', 'pet'):
            raise CapabilityRejected('invalid_actor')


@dataclass(frozen=True)
class CommandResult:
    accepted: bool
    state: str


@dataclass(frozen=True)
class ExecutionLease:
    _current: Callable = field(repr=False)
    runtime_epoch: int
    runtime_playback_epoch: int
    runtime_sound_epoch: int

    def is_current(self):
        return self._current()

    def markers(self):
        return {'runtime_epoch': self.runtime_epoch, 'runtime_playback_epoch': self.runtime_playback_epoch,
                'runtime_sound_epoch': self.runtime_sound_epoch}


@dataclass(frozen=True)
class SpeechRequest:
    actor: str
    text: str = field(repr=False)
    runtime_epoch: int
    runtime_playback_epoch: int
    runtime_sound_epoch: int
    _publish: Callable = field(repr=False, compare=False)
    priority: str = 'normal'
    gesture: str | None = None

    def markers(self):
        return {'runtime_epoch': self.runtime_epoch, 'runtime_playback_epoch': self.runtime_playback_epoch,
                'runtime_sound_epoch': self.runtime_sound_epoch}

    def publish(self, action: Callable[[], object]) -> bool:
        """One-shot commit gate, including after a slow synthesis completes."""
        return self._publish(action)


class RuntimePort(Protocol):
    def status(self) -> dict: ...
    def control(self, action: str) -> dict: ...
    def guard_generation(self, epoch: int, action: Callable[[], object]) -> bool: ...


class CapabilityExecutor:
    MAX_COMMANDS = 1024
    MAX_BOOTS = 64
    MAX_TEXT = 4000
    _ACTIONS = {'pause': 'pause', 'resume': 'resume', 'clear': 'clear_chat', 'estop': 'estop', 'reset': 'reset'}

    def __init__(self, runtime: RuntimePort, enqueue_speech: Callable[[SpeechRequest], object], *, command_mode='opaque'):
        if command_mode not in ('opaque', 'monotonic'):
            raise CapabilityRejected('invalid_command_mode')
        self._runtime, self._enqueue = runtime, enqueue_speech
        self._lock = threading.RLock()
        self._boot, self._epoch, self._binding = None, 0, None
        self._boots, self._seen = set(), set()
        self._last_control = None
        self._inflight = False
        self._command_mode, self._highwater, self._command_count = command_mode, None, 0

    def _runtime_state(self):
        state = self._runtime.status()
        if state.get('mode') not in ('paused', 'running', 'estopped'):
            raise CapabilityRejected('runtime_unavailable')
        binding = tuple(state.get(key) for key in ('epoch', 'playback_epoch', 'sound_epoch'))
        if any(type(value) is not int or value < 0 for value in binding):
            raise CapabilityRejected('runtime_unavailable')
        return state['mode'], binding

    def register_boot(self, boot_id: str, epoch: int = 0):
        """Trusted owner registration; a new host never silently resumes media."""
        _identifier(boot_id)
        _epoch(epoch)
        with self._lock:
            if boot_id == self._boot:
                if epoch != self._epoch:
                    raise CapabilityRejected('stale_generation')
                return self.status()
            if boot_id in self._boots:
                raise CapabilityRejected('retired_boot')
            if len(self._boots) >= self.MAX_BOOTS:
                raise CapabilityRejected('boot_capacity')
            self._boot, self._binding = None, None  # Revoke old callbacks before clearing queues.
            try:
                mode, _ = self._runtime_state()
                if mode != 'estopped':
                    self._runtime.control('pause')
                self._runtime.control('clear_chat')
                mode, binding = self._runtime_state()
                if mode == 'running':
                    raise CapabilityRejected('runtime_unavailable')
            except Exception:
                raise CapabilityRejected('runtime_rejected') from None
            self._boot, self._epoch, self._binding = boot_id, epoch, binding
            self._boots.add(boot_id)
            self._seen.clear()
            self._highwater, self._command_count = None, 0
            self._last_control = None
            return self.status()

    def _current(self, boot_id, epoch):
        if self._boot is None:
            raise CapabilityRejected('unregistered')
        if boot_id != self._boot or epoch != self._epoch:
            raise CapabilityRejected('stale_generation')

    def control(self, boot_id: str, epoch: int, action: str):
        """Owner-only state sync; external epochs map to actual local audio epochs."""
        _identifier(boot_id)
        _epoch(epoch)
        if type(action) is not str or action not in self._ACTIONS:
            raise CapabilityRejected('invalid_control')
        with self._lock:
            if self._boot is None:
                raise CapabilityRejected('unregistered')
            if boot_id != self._boot or epoch < self._epoch:
                raise CapabilityRejected('stale_generation')
            if epoch == self._epoch:
                if self._last_control == (epoch, action):
                    return self.status()
                raise CapabilityRejected('stale_generation')
            self._binding = None
            try:
                self._runtime.control(self._ACTIONS[action])
                _, binding = self._runtime_state()
            except Exception:
                raise CapabilityRejected('runtime_rejected') from None
            self._epoch, self._binding, self._last_control = epoch, binding, (epoch, action)
            return self.status()

    def _admit(self, envelope, *, speech=False):
        if type(envelope) is not CommandEnvelope:
            raise CapabilityRejected('invalid_envelope')
        self._current(envelope.boot_id, envelope.epoch)
        sequence = None
        if self._command_mode == 'monotonic':
            matched = re.fullmatch(r'cmd-(0|[1-9][0-9]{0,19})', envelope.command_id)
            if not matched or int(matched[1]) >= 2**64:
                raise CapabilityRejected('invalid_command_id')
            sequence = int(matched[1])
            if self._highwater is not None and sequence <= self._highwater:
                raise CapabilityRejected('duplicate_command')
        else:
            if envelope.command_id in self._seen:
                raise CapabilityRejected('duplicate_command')
            if len(self._seen) >= self.MAX_COMMANDS:
                raise CapabilityRejected('command_capacity')
        mode, binding = self._runtime_state()
        if speech and mode != 'running':
            raise CapabilityRejected('not_running')
        if self._binding != binding:
            raise CapabilityRejected('runtime_changed')
        if speech and self._inflight:
            raise CapabilityRejected('media_busy')
        if sequence is None:
            self._seen.add(envelope.command_id)
        else:
            self._highwater = sequence
        self._command_count += 1
        return binding

    def check_owner(self, boot_id, epoch, actor):
        CommandEnvelope(boot_id, epoch, 'query', actor)
        with self._lock:
            self._current(boot_id, epoch)

    def claim(self, envelope, *, require_running=True, allow_paused=False):
        """Typed worker operations use this lease; no caller-supplied code executes."""
        with self._lock:
            binding = self._admit(envelope)
            mode = self._runtime_state()[0]
            if require_running and mode != 'running' and not (allow_paused and mode == 'paused'):
                raise CapabilityRejected('not_running')
            # Music has its own sound generation. A chat pause leaves it usable,
            # but an emergency stop (including its muted reset state) never does.
            if allow_paused and self._runtime.status().get('audio_muted') is not False:
                raise CapabilityRejected('not_running')
        def current():
            with self._lock:
                return (self._boot == envelope.boot_id and self._epoch == envelope.epoch
                    and self._binding == binding and self._runtime_state() == (mode, binding))
        return ExecutionLease(current, *binding)

    def enqueue_speech(self, envelope: CommandEnvelope, text: str, *, priority='normal', gesture=None):
        if type(priority) is not str or priority not in ('normal', 'high', 'background'):
            raise CapabilityRejected('invalid_priority')
        self.validate_text(text)
        if gesture is not None:
            gift_gesture(gesture)
        with self._lock:
            binding = self._admit(envelope, speech=True)
            self._inflight = True
        attempted, published, finished = False, False, False
        def publish(action):
            nonlocal attempted, published
            with self._lock:
                if attempted or finished:
                    return False
                attempted = True
                if (self._boot != envelope.boot_id or self._epoch != envelope.epoch
                        or self._binding != binding or self._runtime_state() != ('running', binding)):
                    return False
                published = self._runtime.guard_generation(binding[0], action)
                return published
        request = SpeechRequest(envelope.actor, text, *binding, publish, priority, gesture)
        try:
            self._enqueue(request)
            return CommandResult(published, 'dispatched' if published else 'cancelled')
        except Exception:
            raise CapabilityRejected('media_failed') from None
        finally:
            with self._lock:
                finished = True
                self._inflight = False

    @classmethod
    def validate_text(cls, text):
        if type(text) is not str or not text.strip() or len(text) > cls.MAX_TEXT:
            raise CapabilityRejected('invalid_text')
        try:
            if len(text.encode('utf-8')) > 16_000:
                raise CapabilityRejected('invalid_text')
        except UnicodeError:
            raise CapabilityRejected('invalid_text') from None

    def cancel_speech(self, envelope: CommandEnvelope):
        """Clear the shared speech lane; this does not stop the independent music lane."""
        with self._lock:
            self._admit(envelope)
            self._binding = None
            try:
                self._runtime.control('clear_chat')
                _, self._binding = self._runtime_state()
            except Exception:
                raise CapabilityRejected('runtime_rejected') from None
            return CommandResult(True, 'cancelled')

    def status(self):
        with self._lock:
            mode, _ = self._runtime_state()
            return {'registered': self._boot is not None, 'mode': mode if self._boot else 'unregistered',
                    'epoch': self._epoch, 'commands_seen': self._command_count,
                    'command_capacity': self.MAX_COMMANDS if self._command_mode == 'opaque' else None,
                    'command_mode': self._command_mode,
                    'media_busy': self._inflight}
