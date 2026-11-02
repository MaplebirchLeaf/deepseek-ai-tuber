"""Estimate mouth energy from the decoded PCM on the original Pygame channel.

No microphone, loopback capture or second audio player. This is a playback-clock
estimate, not measurement of the physical speaker or hardware output latency.
"""
import json
import os
from pathlib import Path
from project_paths import stage_signal_dir
import threading
import time

import numpy as np
import pygame


class PlaybackMeter(threading.Thread):
    def __init__(self, sound, channel, output=None, speaker='main'):
        super().__init__(daemon=True)
        if speaker not in ('main', 'pet'):
            raise ValueError('Unknown playback speaker')
        self.speaker = speaker
        self.channel = channel
        self.output = Path(output) if output is not None else stage_signal_dir() / 'mouth.json'
        self.output.parent.mkdir(parents=True, exist_ok=True)
        pcm = pygame.sndarray.array(sound)
        self.rate, sample_format, _ = pygame.mixer.get_init()
        self.samples = pcm.astype(np.float32)
        if sample_format > 0:
            self.samples -= 2 ** (sample_format - 1)
        self.samples /= 2 ** (abs(sample_format) - 1)
        self.done = threading.Event()
        self.paused = False

    def publish(self, peak, active):
        state = {"updated_at": time.time(), "peak": float(peak),
                 "source_pid": os.getpid(), "session_count": int(active),
                 "source": "linux-pygame-pcm-estimate", "speaker": self.speaker}
        temporary = self.output.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, self.output)

    def close(self):
        self.done.set()
        if self.is_alive():
            self.join(timeout=1)

    def run(self):
        cursor = 0.0
        last = time.monotonic()
        try:
            while not self.done.is_set() and self.channel.get_busy():
                now = time.monotonic()
                if not self.paused:
                    cursor += now - last
                last = now
                start = int(cursor * self.rate)
                window = self.samples[start:start + max(1, int(self.rate * .04))]
                peak = 0 if self.paused or not window.size else np.max(np.abs(window)) * self.channel.get_volume()
                self.publish(peak, not self.paused)
                self.done.wait(.04)
        finally:
            self.publish(0, False)
