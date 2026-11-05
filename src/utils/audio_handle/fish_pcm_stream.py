"""Fish fixed-endpoint PCM transport for the original speech player."""
import json
import os
import socket
import threading
import urllib.request
from .pcm_stream import PCMSource


class FishPCMSource(PCMSource):
    def __init__(self, data, text):
        if (data.get('model', 's2.1-pro-free') != 's2.1-pro-free'
                or data.get('latency', 'balanced') not in ('normal', 'balanced', 'low')):
            raise ValueError('invalid_fish_pcm_request')
        super().__init__(data, text)
        self._io_lock = threading.Lock()
        self._socket = None

    def _cancel_io(self):
        with self._io_lock:
            owned = self._socket
        if owned is not None:
            try: owned.shutdown(socket.SHUT_RDWR)
            except OSError: pass

    def _chunks(self):
        data = self._data
        key = data.get('api_key') or os.environ.get('FISH_API_KEY', '')
        if not isinstance(key, str) or not key.strip(): raise ValueError('fish_pcm_unconfigured')
        body = {'text': self._text, 'format': 'pcm', 'sample_rate': self.rate,
                'latency': data.get('latency', 'balanced'), 'normalize': True,
                'prosody': {'speed': float(data.get('speed', 1)), 'volume': 0, 'normalize_loudness': True}}
        if data.get('reference_id'): body['reference_id'] = data['reference_id']
        request = urllib.request.Request('https://api.fish.audio/v1/tts',
            data=json.dumps(body, ensure_ascii=False).encode(), method='POST',
            headers={'Authorization': 'Bearer '+key, 'Content-Type': 'application/json; charset=utf-8',
                     'model': 's2.1-pro-free'})
        if self.stopped: return
        with urllib.request.urlopen(request, timeout=5) as response:
            # Interrupt only this response's known socket. Never close the
            # BufferedReader from close(): its lock may be held by read().
            owned = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
            with self._io_lock:
                self._socket = owned if isinstance(owned, socket.socket) else None
            try:
                if self.stopped: self._cancel_io()  # close may precede response binding.
                while not self.stopped:
                    chunk = response.read(self.frame_bytes)
                    if not chunk: break
                    yield chunk
            finally:
                with self._io_lock:
                    self._socket = None
