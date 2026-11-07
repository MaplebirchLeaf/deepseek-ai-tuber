"""一条独立的 pygame 播放通道。

以前 `Audio.mixer_normal` 和 `Audio.mixer_copywriting` 都被赋成 `pygame.mixer` 模块
本身，而 `pygame.mixer.music` 是**全局唯一**的一条流：所谓「弹幕音频」和「文案音频」
两条通道其实共用一个播放器。后果是暂停文案会把正在播的弹幕回复一起暂停、
`music.get_busy()` 的忙等会互相牵制、两路音量/淡出无法分别控制。

这里给两条流各分一个 `pygame.mixer.Channel`。接口名保持成 `.music.load/play/...`，
和 `pygame.mixer` 原来那套一样，调用点不用改。
"""

import math
import secrets
import threading

from utils.my_log import logger

PCM_FIRST_CHUNK_TIMEOUT = 10
PCM_STARTUP_BUFFER_TIMEOUT = .64
PCM_STARTUP_FRAMES = 8
PCM_STREAM_TIMEOUT = 60


class MusicFacade:
    """让调用方继续写 stream.music.load(...) / stream.music.play()。"""

    def __init__(self, stream):
        self._stream = stream

    def load(self, path):
        self._stream.load(path)

    def play(self):
        return self._stream.play()

    def stop(self):
        self._stream.stop()

    def pause(self):
        self._stream.pause()

    def unpause(self):
        self._stream.unpause()

    def get_busy(self):
        return self._stream.get_busy()

    def fadeout(self, ms):
        self._stream.fadeout(ms)

    def set_volume(self, value):
        self._stream.set_volume(value)


class PlaybackStream:
    """占用一个固定 channel 的播放流。

    Args:
        channel_index (int): 这条流独占的 pygame channel 编号
    """

    def __init__(self, channel_index):
        self._channel_index = channel_index
        self._channel = None
        self._path = None
        self._speaker = 'main'
        self._volume = 1.0
        self._gain = 1.0
        self._pcm_lock = threading.RLock()
        self.playback_id = None
        self.music = MusicFacade(self)

    def init(self):
        import pygame

        if not pygame.mixer.get_init():
            pygame.mixer.init()
        if pygame.mixer.get_init() and self._channel is None:
            self._channel = pygame.mixer.Channel(self._channel_index)
            self._channel.set_volume(self._volume * self._gain)

    def quit(self):
        # 只停自己这条通道。不能调 pygame.mixer.quit()——那是把整个音频设备关掉，
        # 另一条流会跟着哑掉（以前两个对象是同一个模块时就是这个行为，属于 bug）
        self.stop()
        self._path = None

    def load(self, path):
        self._path = path
        runtime = getattr(self, 'runtime_control', None)
        if runtime is not None:
            self._runtime_sound_epoch = runtime.sound_epoch

    def set_speaker(self, speaker):
        """Route the next clip's mouth signal without changing its audio channel."""
        if speaker not in ('main', 'pet'):
            raise ValueError('Unknown playback speaker')
        self._speaker = speaker

    def prepare(self):
        """Decode the loaded clip without starting it; callers may cancel before play."""
        if self._path is None:
            logger.error("播放前没有 load 音频路径")
            return None
        self.init()
        if self._channel is None:
            logger.error("pygame mixer 未就绪，无法播放 %s" % self._path)
            return None
        return self._load_sound()

    def play(self, prepared_sound=None):
        self.playback_id = None
        if self._path is None:
            logger.error("播放前没有 load 音频路径")
            return

        self.init()
        if self._channel is None:
            logger.error("pygame mixer 未就绪，无法播放 %s" % self._path)
            return

        sound = prepared_sound if prepared_sound is not None else self._load_sound()
        previous = getattr(self, '_lip_meter', None)
        if previous:
            previous.close()
        runtime = getattr(self, 'runtime_control', None)
        started = []
        def start():
            alive = getattr(self, 'runtime_alive', None)
            if alive is not None and not alive():
                return
            self._channel.play(sound)
            self.playback_id = secrets.token_hex(16)
            started.append(True)
        if runtime is not None:
            sound_epoch = getattr(self, '_runtime_sound_epoch', -1)
            playback_epoch = getattr(self, 'runtime_playback_epoch', None)
            def guarded_start():
                if playback_epoch is None:
                    start()
                else:
                    runtime.guard_playback(playback_epoch, start)
            if not runtime.guard_sound(sound_epoch, guarded_start):
                return
        else:
            start()
        if not started:
            return
        self._start_meter(sound)
        return self.playback_id

    def _start_meter(self, sound, *, streaming=False):
        # Optional Linux diagnostic bridge; the existing channel remains the player.
        import os
        if os.environ.get("LUNA_LINUX_LIPSYNC") == "1" and self._channel_index == 0:
            try:
                from utils.audio_handle.linux_lipsync import PlaybackMeter
                self._lip_meter = PlaybackMeter(sound, self._channel, speaker=self._speaker,
                                               streaming=streaming, playback_id=self.playback_id)
                self._lip_meter.start()
            except Exception:
                logger.exception("Linux 口型信号初始化失败；音频继续播放")

    def stop(self):
        with self._pcm_lock:
            source = getattr(self, '_pcm_source', None)
            if source:
                source.close()
            if self._channel is not None:
                self._channel.stop()
        meter = getattr(self, "_lip_meter", None)
        if meter:
            meter.close()

    def pause(self):
        meter = getattr(self, "_lip_meter", None)
        if meter:
            meter.paused = True
        if self._channel is not None:
            self._channel.pause()

    def unpause(self):
        meter = getattr(self, "_lip_meter", None)
        if meter:
            meter.paused = False
        if self._channel is not None:
            runtime = getattr(self, 'runtime_control', None)
            if runtime is None:
                self._channel.unpause()
            else:
                runtime.guard_sound(getattr(self, '_runtime_sound_epoch', -1), self._channel.unpause)

    def get_busy(self):
        if getattr(self, '_pcm_active', False):
            return True
        if self._channel is None:
            return False
        return self._channel.get_busy()

    def play_pcm_stream(self, source, current, start_guard, on_start):
        """Consume approved speech on this same channel with bounded PCM chunks."""
        import time
        import pygame
        self.init()
        rate, sample_format, channels = pygame.mixer.get_init()
        if rate != source.rate or sample_format != -16 or channels not in (1, 2):
            raise ValueError('speech_pcm_mixer_format_unsupported')
        self._pcm_active, self._pcm_source = True, source
        self.playback_id = None
        started = False
        underruns = 0
        prefetched = b''
        try:
            previous = getattr(self, '_lip_meter', None)
            if previous:
                previous.close()
            source.start()
            began = time.monotonic()
            while current() and not source.stopped:
                elapsed = time.monotonic()-began
                if elapsed > PCM_STREAM_TIMEOUT or (not started and elapsed > PCM_FIRST_CHUNK_TIMEOUT):
                    raise ValueError('speech_pcm_playback_timeout')
                if self._channel.get_queue() is not None:
                    time.sleep(.005)
                    continue
                chunk = prefetched if prefetched else source.take()
                prefetched = b''
                if chunk is None:
                    continue
                if not chunk:
                    break
                if not started and len(chunk) < source.frame_bytes*PCM_STARTUP_FRAMES:
                    # Bound initial jitter reserve; ready audio and EOF never wait a fixed delay.
                    deadline = min(began+PCM_FIRST_CHUNK_TIMEOUT,
                                   time.monotonic()+PCM_STARTUP_BUFFER_TIMEOUT)
                    while current() and not source.stopped and len(chunk) < source.frame_bytes*PCM_STARTUP_FRAMES:
                        remaining = deadline-time.monotonic()
                        if remaining <= 0: break
                        extra = source.take(timeout=min(.02, remaining))
                        if extra is None: continue
                        if not extra: break
                        room = source.frame_bytes*PCM_STARTUP_FRAMES-len(chunk)
                        chunk += extra[:room]
                        prefetched = extra[room:]
                    if not current() or source.stopped: break
                    if time.monotonic()-began > PCM_FIRST_CHUNK_TIMEOUT:
                        raise ValueError('speech_pcm_playback_timeout')
                if channels == 2:
                    import numpy as np
                    chunk = np.repeat(np.frombuffer(chunk, dtype='<i2'), 2).tobytes()
                sound = pygame.mixer.Sound(buffer=chunk)
                delivered = []
                def append():
                    nonlocal started, underruns
                    with self._pcm_lock:
                        if source.stopped:
                            return
                        if self._channel.get_busy():
                            self._channel.queue(sound)
                        else:
                            if started: underruns += 1
                            self._channel.play(sound)
                        delivered.append(True)
                if not started:
                    if not start_guard(append) or not delivered:
                        break
                    started = True
                    self.playback_id = secrets.token_hex(16)
                    self._start_meter(None, streaming=True)
                    on_start()
                else:
                    runtime = getattr(self, 'runtime_control', None)
                    if runtime is None:
                        if not current(): break
                        append()
                    elif not runtime.guard_playback(self.runtime_playback_epoch, append):
                        break
            while current() and not source.stopped and self._channel.get_busy():
                time.sleep(.005)
            return {'started': started, 'underruns': underruns, **source.timing}
        finally:
            source.close()
            self._channel.stop()
            meter = getattr(self, '_lip_meter', None)
            if meter:
                meter.close()
            self._pcm_active, self._pcm_source = False, None

    def fadeout(self, ms):
        if self._channel is None:
            return
        sound = self._channel.get_sound()
        if sound is None:
            self.stop()
            return
        sound.fadeout(ms)

    def set_volume(self, value):
        """只改本通道音量，0.0~1.0；初始化后保留该设置。"""
        self._volume = max(0.0, min(1.0, float(value)))
        if self._channel is None:
            return
        self._channel.set_volume(self._volume * self._gain)

    def set_gain(self, value):
        """Live mix trim, independent of ducking; never touches system outputs."""
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError('直播通道音量须为0–100%。')
        self._gain = float(value)
        if self._channel is not None:
            self._channel.set_volume(self._volume * self._gain)

    def gain_status(self):
        return {'percent': round(self._gain * 100),
                'effective_percent': round(self._volume * self._gain * 100)}

    def _load_sound(self):
        import pygame

        try:
            return pygame.mixer.Sound(self._path)
        except FileNotFoundError:
            raise
        except Exception:
            # m4a/aac 这类 SDL_mixer 的 Sound 支持面不确定，退一步用 pydub 转成 wav
            # 再读（旧代码走 music 流时这些格式是能放的，不能因为换 channel 就倒退）
            logger.debug("Sound 直接读取失败，转 wav 重试：%s" % self._path)
            return pygame.mixer.Sound(self._to_wav())

    def _to_wav(self) -> str:
        import os

        from pydub import AudioSegment

        wav_path = os.path.splitext(self._path)[0] + "_stream_fallback.wav"
        AudioSegment.from_file(self._path).export(wav_path, format="wav")
        return wav_path
