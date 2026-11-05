"""One lazy bounded PCM contract shared by approved speech providers."""
import queue
import threading
import time


class PCMSource:
    rate = 44100
    frame_bytes = 7056  # 80 ms, signed 16-bit mono
    _network_slots = threading.BoundedSemaphore(2)

    def __init__(self, data, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError('invalid_pcm_request')
        self._data, self._text = dict(data), text
        self._queue = queue.Queue(maxsize=4)
        self._stop, self._done = threading.Event(), threading.Event()
        self.error = None
        self.timing = {'first_pcm_ms': None, 'bytes': 0}
        self._thread = None
        self._started = False

    def __repr__(self):
        return '<'+type(self).__name__+'>'

    def start(self):
        if self._started:
            raise ValueError('pcm_source_already_started')
        self._started = True
        if not self._network_slots.acquire(blocking=False):
            self.error = 'speech_pcm_source_busy'; self._done.set(); return
        self._thread = threading.Thread(target=self._read, daemon=True, name='speech-pcm-source')
        try:
            self._thread.start()
        except Exception:
            self._network_slots.release()
            raise

    def close(self):
        self._stop.set()
        self._cancel_io()

    def _cancel_io(self):
        pass

    @property
    def stopped(self):
        return self._stop.is_set()

    def take(self, timeout=.02):
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            if self._done.is_set():
                if self.error:
                    raise ValueError(self.error)
                return b''
            return None

    def _put(self, block):
        while not self.stopped:
            try:
                self._queue.put(block, timeout=.05); return
            except queue.Full:
                pass

    def _read(self):
        began = time.monotonic()
        chunks = None
        try:
            pending = b''
            if not self.stopped:
                chunks = self._chunks()
                for chunk in chunks:
                    if self.stopped: break
                    if not isinstance(chunk, bytes): raise ValueError('invalid_pcm_bytes')
                    if not chunk: continue
                    if self.timing['bytes'] == 0 and chunk[:4] in (b'RIFF', b'OggS', b'ID3\x04'):
                        raise ValueError('pcm_unexpected_container')
                    self.timing['bytes'] += len(chunk)
                    if self.timing['bytes'] > 16*1024*1024 or time.monotonic()-began > 60:
                        raise ValueError('pcm_source_limit')
                    chunk = pending+chunk; length = len(chunk)//2*2; pending = chunk[length:]
                    if length:
                        if self.timing['first_pcm_ms'] is None:
                            self.timing['first_pcm_ms'] = round((time.monotonic()-began)*1000)
                        self._put(chunk[:length])
                if (pending or not self.timing['bytes']) and not self.stopped:
                    raise ValueError('pcm_incomplete_audio')
        except Exception:
            self.error = 'speech_pcm_source_failed'
        finally:
            try:
                if chunks is not None:
                    chunks.close()
            except Exception:
                self.error = 'speech_pcm_source_failed'
            self._data = {}; self._text = ''
            self.timing['complete_ms'] = round((time.monotonic()-began)*1000)
            self._network_slots.release(); self._done.set()

    def _chunks(self):
        raise NotImplementedError
