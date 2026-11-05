"""Single-attempt Edge MP3 -> owned fixed-argument FFmpeg -> original PCM queue."""
import asyncio
import importlib.metadata
import inspect
import shutil
import subprocess
import threading
from .pcm_stream import PCMSource

EDGE_STREAM_VERSION = '7.3.1'


async def single_attempt_stream(communicate):
    """Same successful SDK segmentation/offset handling, without its 403 retry.

    Review this private seam explicitly before upgrading edge-tts. A different
    version/layout fails closed instead of falling back to the retrying method.
    """
    method = getattr(communicate, '_Communicate__stream', None)
    state = getattr(communicate, 'state', None)
    keys = {'partial_text','offset_compensation','last_duration_offset','stream_was_called','chunk_audio_bytes','cumulative_audio_bytes'}
    if (importlib.metadata.version('edge-tts') != EDGE_STREAM_VERSION
            or not inspect.isasyncgenfunction(method) or list(inspect.signature(method).parameters)
            or not isinstance(state, dict) or set(state) != keys
            or state['stream_was_called'] is not False or not isinstance(state['partial_text'], bytes)
            or any(type(state[k]) is not int for k in keys-{'partial_text','stream_was_called'})):
        raise ValueError('edge_stream_sdk_unsupported')
    state['stream_was_called'] = True
    for state['partial_text'] in communicate.texts:
        state['chunk_audio_bytes'] = 0
        async for chunk in method():
            yield chunk


class EdgePCMSource(PCMSource):
    def __init__(self, data, text):
        super().__init__(data, text)
        self._process = self._loop = self._task = None
        self._feed_error = False

    def _cancel_io(self):
        process = self._process
        if process is not None and process.poll() is None:
            try: process.terminate()
            except OSError: pass
        if self._loop is not None and self._task is not None and not self._task.done():
            try: self._loop.call_soon_threadsafe(self._task.cancel)
            except RuntimeError: pass

    def _feed(self, process):
        async def run():
            import edge_tts
            self._loop = asyncio.get_running_loop(); self._task = asyncio.current_task()
            if self.stopped: return
            data = self._data
            communicate = edge_tts.Communicate(text=self._text.replace('"','').replace("'",''),
                voice=data['voice'], rate=data['rate'], volume=data['volume'], proxy=data.get('proxy') or None,
                connect_timeout=5, receive_timeout=10)
            count = 0
            async for chunk in single_attempt_stream(communicate):
                if self.stopped: break
                if chunk.get('type') == 'audio':
                    payload = chunk.get('data')
                    if not isinstance(payload, bytes): raise ValueError('invalid_edge_audio')
                    count += len(payload)
                    if count > 8*1024*1024: raise ValueError('edge_audio_limit')
                    process.stdin.write(payload); process.stdin.flush()
        try:
            asyncio.run(run())
        except BaseException:
            self._feed_error = not self.stopped
        finally:
            try: process.stdin.close()
            except (OSError, ValueError): pass

    def _chunks(self):
        binary = shutil.which('ffmpeg')
        if not binary or self.stopped: raise ValueError('edge_pcm_decoder_unavailable')
        process = subprocess.Popen([binary,'-nostdin','-hide_banner','-loglevel','error','-threads','1',
            '-f','mp3','-probesize','32','-analyzeduration','0','-i','pipe:0',
            '-f','s16le','-acodec','pcm_s16le','-ar','44100','-ac','1','-flush_packets','1','pipe:1'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        self._process = process
        feeder = threading.Thread(target=self._feed,args=(process,),daemon=True,name='edge-pcm-feed')
        try:
            if self.stopped: return
            feeder.start()
            while not self.stopped:
                chunk = process.stdout.read(self.frame_bytes)
                if not chunk: break
                yield chunk
            code = process.wait(timeout=1) if not self.stopped else None
            if not self.stopped and (code != 0 or self._feed_error):
                raise ValueError('edge_pcm_decode_failed')
        finally:
            self._cancel_io()
            try: process.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=.5)
            process.stdout.close()
            # Retain this source's shared network slot until its own feeder is
            # gone; close() itself never joins or waits for DNS/network cleanup.
            if feeder.ident is not None: feeder.join()
            self._process = self._loop = self._task = None
