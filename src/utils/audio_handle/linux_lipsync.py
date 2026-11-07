"""Estimate mouth energy from the decoded PCM on the original Pygame channel.

No microphone, loopback capture or second audio player. This is a playback-clock
estimate, not measurement of the physical speaker or hardware output latency.
"""
import json
import os
from pathlib import Path
from project_paths import stage_signal_dir
import threading
import tempfile
import time
import weakref

import numpy as np
import pygame


class PlaybackMeter(threading.Thread):
    _publish_lock = threading.RLock()
    _owners = weakref.WeakValueDictionary()

    def __init__(self, sound, channel, output=None, speaker='main', streaming=False, playback_id=None):
        super().__init__(daemon=True)
        if speaker not in ('main', 'pet'):
            raise ValueError('Unknown playback speaker')
        if playback_id is not None and (type(playback_id) is not str or len(playback_id) != 32
                or any(c not in '0123456789abcdef' for c in playback_id)):
            raise ValueError('Invalid playback identity')
        self.speaker = speaker
        self.playback_id = playback_id
        self.channel = channel
        self.output = Path(output) if output is not None else stage_signal_dir() / 'mouth.json'
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self._owner_key = (str(self.output.resolve()), self.speaker)
        with self._publish_lock:
            self._owners[self._owner_key] = self
        self.rate, sample_format, _ = pygame.mixer.get_init()
        self.sample_format = sample_format
        self.streaming = streaming
        self.sound = sound
        self._set_sound(sound)
        self.done = threading.Event()
        self.paused = False

    def _set_sound(self, sound):
        pcm = pygame.sndarray.array(sound) if sound is not None else np.empty(0)
        self.samples = pcm.astype(np.float32)
        if self.sample_format > 0:
            self.samples -= 2 ** (self.sample_format - 1)
        self.samples /= 2 ** (abs(self.sample_format) - 1)

    def publish(self, peak, active):
        state = {"updated_at": time.time(), "peak": float(peak),
                 "source_pid": os.getpid(), "session_count": int(active),
                 "source": "linux-pygame-pcm-estimate", "speaker": self.speaker}
        if self.playback_id is not None:
            state['playback_id'] = self.playback_id
        with self._publish_lock:
            key = getattr(self, '_owner_key', None)
            if key is not None and self._owners.get(key) is not self:
                return  # A late terminal sample cannot erase its replacement.
            actors = {}
            try:
                with self.output.open(encoding='utf-8') as previous:
                    stored = json.loads(previous.read(16384)).get('actors', {})
                for actor in ('main', 'pet'):
                    sample = stored.get(actor, {})
                    if (isinstance(sample, dict) and sample.get('source_pid') == os.getpid()
                            and sample.get('speaker') == actor and set(sample) <= {
                                'updated_at', 'peak', 'source_pid', 'session_count', 'source', 'speaker', 'playback_id'}):
                        actors[actor] = sample
            except (OSError, ValueError, AttributeError):
                pass
            actors[self.speaker] = dict(state)
            state['actors'] = actors
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.output.parent,
                        prefix=f'.{self.output.name}.', suffix='.tmp', delete=False) as stream:
                    temporary = Path(stream.name)
                    json.dump(state, stream)
                os.replace(temporary, self.output)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

    def close(self):
        self.done.set()
        if self.is_alive():
            self.join(timeout=1)

    def run(self):
        cursor = 0.0
        last = time.monotonic()
        try:
            while not self.done.is_set() and (self.streaming or self.channel.get_busy()):
                now = time.monotonic()
                if self.streaming:
                    sound = self.channel.get_sound() if self.channel.get_busy() else None
                    if sound is not self.sound:
                        self.sound = sound
                        self._set_sound(sound)
                        cursor = 0.0
                        last = now
                if not self.paused:
                    cursor += now - last
                last = now
                start = int(cursor * self.rate)
                window = self.samples[start:start + max(1, int(self.rate * .04))]
                peak = 0 if self.paused or not window.size else np.max(np.abs(window)) * self.channel.get_volume()
                # An identified session survives a pause or temporary PCM gap;
                # only finally publishes its terminal active=0 signal.
                active = (True if self.playback_id is not None else
                          not self.paused and (not self.streaming or self.sound is not None))
                self.publish(peak, active)
                self.done.wait(.04)
        finally:
            self.publish(0, False)
