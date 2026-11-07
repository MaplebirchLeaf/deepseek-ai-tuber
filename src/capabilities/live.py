"""Explicit media assembly. No import of the legacy brain, platforms or timers."""
import asyncio
from http.client import HTTPConnection, HTTPException
import json
import math
import threading
from time import monotonic, monotonic_ns, time
from urllib.parse import urlencode
from copy import deepcopy
from pathlib import Path
from .audio_adapter import build_speech_message, create_audio_executor, require_media_dispatch
from .executor import CapabilityRejected
from utils.probably_stolen_backend import game_session_id


class MockAudio:
    runtime_control = None
    def __init__(self): self.messages = []
    def bind_runtime_control(self, runtime): self.runtime_control = runtime
    def audio_synthesis(self, message): self.messages[:] = (self.messages + [message])[-64:]
    async def tts_handle(self, message): return {'result': {'code': 503, 'audio_path': None}}
    def clear_chat_queues(self): self.messages.clear()
    def emergency_stop(self): self.messages.clear()
    def close(self): self.messages.clear()


class MockProvider:
    def __init__(self, delay=0): self.delay = delay
    async def complete(self, body, actor, *, request_class=None):
        # A deterministic fixture, not an API request or a claim of model autonomy.
        await asyncio.sleep(self.delay)
        return {'choices': [{'index': 0, 'finish_reason': 'stop',
            'message': {'role': 'assistant', 'content': '本地协议测试完成。'}}]}


class MediaPorts:
    def __init__(self, config=None, *, mock=False, root=None, provider=None, reference=None):
        from utils.runtime_control import RuntimeControl
        from project_paths import ROOT
        self.root = Path(root or ROOT).resolve()
        self.mock, self.game_mode, self.game_epoch = mock, 'manual', 0
        self.game_generation = 0
        self._thinking_order = 0
        self._game_slot = threading.Lock()
        self._synthesis_slot = threading.Lock()
        self._reference_lock = threading.RLock()
        self._reference_scope = None
        self._stage_slot = threading.Lock()
        self._stage_cooldowns = {}
        self.reference = reference
        from .broadcast_adapter import BroadcastAdapter
        self.broadcast = BroadcastAdapter(self.root, None if mock else config)
        self.runtime = RuntimeControl({'start_paused': True})
        self.songs = self.game = None
        if mock:
            self.audio = MockAudio()
            self.provider = provider or MockProvider()
            builder = lambda actor, text: {'type': 'reread', 'content': text, 'username': actor}
        else:
            from utils.audio import Audio
            from utils.song_requests import SongRequests
            from utils.probably_stolen_backend import ProbablyStolenBackend
            from utils.message import build
            from .provider import RawProvider
            self.audio = Audio(str(config.config_path), capability_mode=True)
            self.songs = SongRequests(config, self.audio)
            self.game = ProbablyStolenBackend()
            self.provider = provider if provider is not None else RawProvider(config, config_path=config.config_path)
            if provider is None:
                self.provider.prepare_sdk()
            def builder(actor, text):
                speech = config.get('small_character', 'speech') or {} if actor == 'pet' else {}
                selected = speech.get('provider') or config.get('audio_synthesis_type')
                message = build(config, 'reread', '小鲸鱼' if actor == 'pet' else '大鲸鱼', text, tts_type=selected)
                message['data'] = deepcopy(config.get(selected) or {})
                if actor == 'pet' and selected == 'edge-tts':
                    message['data'].update({key: speech[key] for key in ('voice', 'rate', 'volume', 'proxy') if key in speech})
                if actor == 'pet' and selected == 'fish_audio':
                    if speech.get('reference_id') or speech.get('voice'):
                        message['data']['reference_id'] = speech.get('reference_id') or speech['voice']
                    if 'speed' in speech:
                        speed = speech['speed']
                        if type(speed) not in (int, float) or not .5 <= speed <= 2:
                            raise CapabilityRejected('invalid_speech_speed')
                        message['data']['speed'] = float(speed)
                return message
        self._build_speech = builder
        self.executor = create_audio_executor(self.runtime, self.audio, builder, command_mode='monotonic')
        if self.songs is not None: self.songs.start()
        if not mock and self.reference is None:
            from .game_reference import GameReference
            self.reference = GameReference(reference_path=self.root / 'configs/game_skills/probably-stolen-reference.json')

    def notify_thinking(self, on, actor):
        """Best-effort owned presentation, never model content or a caller URL."""
        if self.mock or type(on) is not bool or actor not in ('main', 'pet'): return False
        self._thinking_order = max(self._thinking_order + 1, monotonic_ns())
        connection = HTTPConnection('127.0.0.1', 5500, timeout=.2)
        try:
            # A kernel-monotonic sequence survives worker restarts in this boot.
            connection.request('GET', f'/thinking?on={int(on)}&actor={actor}&order={self._thinking_order}')
            return connection.getresponse().status == 200
        except (OSError, HTTPException):
            return False
        finally:
            connection.close()

    def _stage_effect(self, name, actor):
        if self.mock:
            return
        connection = HTTPConnection('127.0.0.1', 5500, timeout=.2)
        try:
            payload = {'name': name, 'actor': actor, 'order': monotonic_ns()}
            if name != 'talent:cancel':
                payload['expires_at_ms'] = int(time()*1000) + 1500
            connection.request('GET', '/effect?' + urlencode(payload))
            response = connection.getresponse()
            if response.status != 200:
                raise CapabilityRejected('stage_unavailable')
            raw = response.read(4097)
            if len(raw) > 4096:
                raise CapabilityRejected('stage_unavailable')
            reply = json.loads(raw)
            if (type(reply) is not dict or type(reply.get('code')) is not int or reply['code'] != 200
                    or reply.get('applied', True) is not True
                    or reply.get('name') != name or reply.get('actor') != actor
                    or type(reply.get('seq')) is not int or not 1 <= reply['seq'] < 2**64
                    or type(reply.get('at')) not in (int, float)
                    or not math.isfinite(reply['at']) or reply['at'] <= 0):
                raise CapabilityRejected('stage_unavailable')
        except (OSError, HTTPException, ValueError, UnicodeError, OverflowError):
            raise CapabilityRejected('stage_unavailable') from None
        finally:
            connection.close()

    def stage(self, action, data, actor, lease):
        # Only the Rust owner can reach this fixed, small inventory through RPC.
        if actor not in ('main', 'pet'):
            raise CapabilityRejected('invalid_actor')
        if action == 'perform':
            if actor != 'pet': raise CapabilityRejected('invalid_actor')
            name = data.get('name')
            if type(name) is not str or name not in ('spray', 'bubble', 'selfie'):
                raise CapabilityRejected('invalid_stage_action')
            effect, key, cooldown = 'talent:' + name, 'perform', 8.
        elif action == 'react':
            from .executor import gift_gesture
            effect = 'gift:gesture:' + gift_gesture(data.get('gesture'))
            key, cooldown = 'react:' + actor, .4
        else:
            raise CapabilityRejected('invalid_stage_action')
        if not self._stage_slot.acquire(blocking=False):
            raise CapabilityRejected('stage_busy')
        try:
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            current = monotonic()
            if current < self._stage_cooldowns.get(key, 0):
                raise CapabilityRejected('stage_cooldown')
            self._stage_effect(effect, actor)
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            self._stage_cooldowns[key] = current + cooldown
            return {'status': 'sent', **({'simulated': True} if self.mock else {})}
        finally:
            self._stage_slot.release()

    def cancel_stage(self):
        # Serialize a newer cancellation after any bounded in-flight send. The
        # server's order gate also rejects a timed-out older HTTP request arriving late.
        with self._stage_slot:
            try: self._stage_effect('talent:cancel', 'both')
            except CapabilityRejected: pass

    def speech_status(self):
        if self.mock:
            return {'speech_active': False, 'queued_speech': 0, 'queued_synthesis': 0}
        audio = self.audio
        with audio.message_queue_lock, audio.voice_tmp_path_queue_lock:
            # speech_active alone deliberately omits in-flight TTS for BGM;
            # autonomous admission must also wait through that empty-queue gap.
            return {'speech_active': bool(audio.speech_active() or
                                         getattr(audio, '_speech_synthesis_inflight', 0)),
                    'queued_speech': len(audio.voice_tmp_path_queue),
                    'queued_synthesis': len(audio.message_queue)}

    def synthesize(self, text, actor, lease):
        """Operator-only render, with no enqueue, caption or playback call."""
        if not self._synthesis_slot.acquire(blocking=False):
            raise CapabilityRejected('synthesis_busy')
        try:
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            message = build_speech_message(self._build_speech, actor, text, lease.markers())
            response = asyncio.run(self.audio.tts_handle(message))
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            result = response.get('result', {}) if isinstance(response, dict) else {}
            path = result.get('audio_path')
            if result.get('code') != 200 or type(path) is not str or not path:
                raise CapabilityRejected('synthesis_failed')
            path = Path(path)
            if not path.is_absolute(): path = self.root/path
            if path.is_symlink(): raise CapabilityRejected('synthesis_failed')
            path = path.resolve()
            if (not path.is_relative_to((self.root/'out').resolve()) or not path.is_file()
                    or path.suffix.lower() not in ('.mp3', '.wav', '.ogg', '.flac')):
                raise CapabilityRejected('synthesis_failed')
            return {'code': 200, 'msg': '合成成功', 'audio_path': str(path.relative_to(self.root))}
        finally:
            self._synthesis_slot.release()

    def music(self, action, data):
        if action == 'play' and (type(data['query']) is not str or not 1 <= len(data['query'].strip()) <= 120):
            raise CapabilityRejected('invalid_music_query')
        if action == 'volume' and (type(data['percent']) is not int or not 0 <= data['percent'] <= 100):
            raise CapabilityRejected('invalid_volume')
        if self.mock:
            return {'status': {'play': 'queued', 'skip': 'skipped', 'stop': 'stopped', 'volume': 'volume', 'status': 'unavailable'}[action],
                    **({'percent': data['percent']} if action == 'volume' else {}), 'simulated': True}
        if action == 'status':
            return self.songs.status()
        if action == 'play':
            if type(self.songs.request(data['query'], '主播')) is not dict:
                raise CapabilityRejected('music_request_rejected')
            return {'status': 'queued'}
        if action in ('skip', 'stop'):
            previous = self.songs.status()
            self.songs.control(action)
            return {'status': ('skipped' if action == 'skip' else 'stopped')
                    if previous.get('playing') or previous.get('resolving') else 'unavailable'}
        stream = self.audio.mixer_song
        if stream is None:
            return {'status': 'unavailable'}
        stream.set_gain(data['percent']/100)
        return {'status': 'volume', 'percent': stream.gain_status()['percent']}

    def game_status(self):
        if self.mock: return {'simulated': True, 'mode': self.game_mode, 'ready': False}
        state = self.game.request('status')
        return {**{key: state[key] for key in ('running', 'ready', 'mode', 'degraded', 'width', 'height') if key in state},
                'session_id': game_session_id(state)}

    def game_state(self):
        """Read-only Rust sample; never load saved progress as live evidence."""
        if self.mock:
            return {'status': 'unavailable', 'source': 'live_process', 'reason': 'mock_game'}
        return self.game.read_state()

    def reset_game_reference(self):
        """Revoke old references without replacing an occupied HTTP worker."""
        with self._reference_lock:
            self._reference_scope = None
            if self.reference is not None: self.reference.reset()

    def game_reference(self, action, parameters, generation, lease, boot_id, epoch):
        """Nonblocking owned lookup/status; no game input, provider or speech."""
        from dataclasses import asdict
        from .game_reference import ReferenceScope
        with self._reference_lock:
            self.check_game_generation(generation)
            if self.game_mode != 'auto' or not lease.is_current():
                raise CapabilityRejected('game_not_running')
            if self.reference is None:
                return {'ok':False,'status':'unavailable','untrusted':True,
                    'reference_only':True,'not_for_broadcast':True}
            session = getattr(self.game, 'frame_session_id', None)
            if (type(session) is not str or len(session)!=64
                    or any(char not in '0123456789abcdef' for char in session)):
                raise CapabilityRejected('game_reference_unavailable')
            scope = ReferenceScope(boot_id, epoch, generation, session)
            if self._reference_scope != scope:
                self.reference.reset(scope)
                self._reference_scope = scope
            if action == 'status':
                result = self.reference.snapshot(scope)
            else:
                name = {'search':'game_wiki_search','read':'game_wiki_read'}.get(action)
                if name is None: raise CapabilityRejected('invalid_reference_request')
                result = self.reference.request(scope, name, parameters)
            if not lease.is_current(): raise CapabilityRejected('cancelled')
            return {**result, 'scope':asdict(scope)}

    def check_game_generation(self, value, *, new=False):
        if type(value) is not int or not 0 < value < 2**64:
            raise CapabilityRejected('invalid_game_generation')
        if (value <= self.game_generation if new else value != self.game_generation):
            raise CapabilityRejected('stale_game_generation')

    def game_control(self, action, generation):
        if action not in ('resume', 'pause', 'takeover', 'estop'):
            raise CapabilityRejected('invalid_game_control')
        self.check_game_generation(generation, new=True)
        self.game_generation = generation
        self.game_epoch += 1
        self.game_mode = 'auto' if action == 'resume' else 'manual'
        self.reset_game_reference()
        if action == 'estop' and self.game is not None: self.game.estop()
        return {'mode': self.game_mode, 'simulated': self.mock, 'game_generation': generation}

    def game_execute(self, action, parameters, generation, lease):
        if not self._game_slot.acquire(blocking=False): raise CapabilityRejected('game_busy')
        try:
            return self._game_execute(action, parameters, generation, lease)
        finally:
            self._game_slot.release()

    def _game_execute(self, action, parameters, generation, lease):
        self.check_game_generation(generation)
        if self.game_mode != 'auto' or not lease.is_current(): raise CapabilityRejected('game_not_running')
        if self.mock: return {'simulated': True, 'operation': action, 'game_result': 'unverified'}
        epoch = self.game_epoch
        before_hash, before_sequence = self.game.frame_sha256, self.game.frame_sequence
        result = self.game.execute('game_'+action, parameters,
            is_current=lambda: lease.is_current() and self.game_mode == 'auto' and self.game_epoch == epoch
                and self.game_generation == generation)
        if (not lease.is_current() or self.game_epoch != epoch or self.game_generation != generation):
            raise CapabilityRejected('cancelled')
        response = {'simulated': False, 'width': result['width'], 'height': result['height'],
                    'image': self.game.latest_image, 'game_result': 'unverified'}
        # Initial observation keeps the strict GameFrame wire contract. Only
        # input receipts add diagnostics; Rust rebuilds and stores a fixed subset.
        if action != 'observe':
            delivery = result.get('delivery') or {}
            response['diagnostic'] = {'schema_version': 1, 'operation': action,
                'session_id': self.game.frame_session_id,
                'parameters': dict(result['parameters']), 'before_sha256': before_hash,
                'after_sha256': self.game.frame_sha256, 'before_sequence': before_sequence,
                'after_sequence': self.game.frame_sequence,
                'delivery_synchronized': delivery.get('synchronized') is True,
                'transport': 'gamescope_eis' if delivery.get('transport') == 'gamescope_eis' else 'unverified'}
        return response

    def replay(self, path, text, actor, lease):
        if not lease.is_current(): raise CapabilityRejected('cancelled')
        message = {'type': 'local_qa_audio', 'tts_type': 'none', 'username': '本地重放',
                   'content': text, 'file_path': str(path), 'speaker': actor, **lease.markers()}
        accepted = self.runtime.guard_generation(lease.runtime_epoch,
            lambda: require_media_dispatch(self.audio.audio_synthesis(message)))
        return {'accepted': accepted, 'state': 'dispatched' if accepted else 'cancelled'}

    def close(self):
        self.game_mode = 'manual'; self.game_epoch += 1
        with self._reference_lock:
            self._reference_scope = None
            if self.reference is not None: self.reference.close()
        self.broadcast.close()
        if self.songs is not None: self.songs.close()
        try:
            if self.songs is not None: self.songs.control('stop')
        finally:
            try: self.runtime.control('estop')
            finally: self.audio.close()
