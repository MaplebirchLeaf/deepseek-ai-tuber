"""Bounded song requests; network work never holds the chat processing thread."""
from pathlib import Path
from contextlib import nullcontext
import threading
import time
import re

from utils.broadcast_guard import BroadcastGuard
from utils.message import build
from utils.netease_music import NeteaseError, NeteaseTrackUnavailable, RecommendationDownload, request_netease_song
from utils.netease_recommendations import DailyRecommendations


class SongRequests:
    @staticmethod
    def is_control_command(text):
        return isinstance(text, str) and text.strip() in (
            '下一首', '切歌', '取消点歌', '关闭歌曲', '取消歌曲', '别唱了')

    def __init__(self, config, audio, resolver=request_netease_song, *, recommender=None, recommendation_resolver=None):
        self.config, self.audio, self.resolve = config, audio, resolver
        from utils.netease_music import _download_candidate
        source=config.get('choose_song','daily_recommendations','source')
        self.daily = recommender or DailyRecommendations(source='daily' if source is None else source)
        self.resolve_recommendation = recommendation_resolver or _download_candidate
        self._owned_recommendation_resolver = recommendation_resolver is None
        self.broadcast_guard = getattr(audio, 'broadcast_guard', None) or BroadcastGuard.from_config(config)
        self.lock = threading.RLock()
        self.pending = []
        self.current = None
        self.last_error = ''
        self.last_request = float('-inf')
        self.running = False
        self.worker = None
        self.wake = threading.Event()
        self.closed = False
        self.recommendations_stopped = False
        self.audio.song_playback_result = self._playback_result

    def _playback_result(self, message, started):
        """Only actual playback can clear backoff; queue admission proves nothing."""
        origin = message.get('song_origin')
        if origin not in ('request', 'recommendation') or (origin == 'request' and not started): return
        current = getattr(self.audio, 'runtime_message_is_current', lambda _:True)
        with self.lock:
            # Song generation checks are lock-free in Audio; never take runtime after this lock.
            if self.closed or message.get('_song_cancelled') or not current(message): return
            try:
                if started: self.daily.succeeded()
                else: self.daily.failed()
            except NeteaseError: pass
            if not started: self.last_error = '自动播放未完成，已暂停自动重试；观众点歌仍可使用。'
            self.wake.set()

    def _daily_enabled(self):
        return bool(self.config.get('choose_song', 'enable') and
                    self.config.get('choose_song', 'daily_recommendations', 'enabled'))

    def _runtime_epoch(self):
        runtime = getattr(self.audio, 'runtime_control', None)
        if runtime is None: return ()
        state = runtime.status()
        # Ordinary chat/game pause changes epoch, not the independent sound lease.
        return (state['sound_epoch'],) if state['mode'] in ('paused','running') and not state['audio_muted'] else None

    def start(self):
        """The owned media worker calls this only after binding its runtime."""
        with self.lock:
            if self.closed or self.running or not (self.pending or self._daily_enabled()): return
            self.running = True
            self.worker = threading.Thread(target=self._work, daemon=True, name='netease-requests')
            self.worker.start()

    def close(self):
        cancel = None
        with self.lock:
            self.closed = True
            self.pending.clear()
            if self.current:
                self.current['cancelled'] = True
                cancel = self.current.get('download_cancel')
            self.wake.set()
        if cancel is not None: cancel.cancel()
        if self.worker is not None: self.worker.join(timeout=.2)

    def _guard(self):
        return getattr(self.audio, 'broadcast_guard', None) or self.broadcast_guard

    def _public_text(self, text):
        return text if self._guard().filter(text) is not None else '曲目（内容已隐藏）'

    def _public_error(self, text):
        if not isinstance(text, str):
            return '点歌处理未完成，请在本机面板检查。'
        # Provider errors can contain cache paths or cookies without any policy term.
        if (re.search(r'[/\\]|\b(?:cookie|password|token|api[_ -]?key)\s*[:=]', text, re.I)
                or self._guard().filter(text) is None):
            return '点歌处理未完成，请在本机面板检查。'
        return text

    def status(self):
        with self.lock:
            state = dict(self.audio.song_status())
            mix_status = getattr(self.audio, 'mix_status', None)
            if mix_status is not None:
                state['mix'] = mix_status()
            if 'current_title' in state:
                state['current_title'] = self._public_text(state['current_title'])
            if 'queued_titles' in state:
                state['queued_titles'] = [self._public_text(title) for title in state['queued_titles']]
            return {**state, 'enabled': bool(self.config.get('choose_song', 'enable')),
                'resolving': self._public_text(self.current['keyword']) if self.current and not self.current['cancelled'] else '',
                'cancelling': bool(self.current and self.current['cancelled']),
                'pending_requests': [self._public_text(item['keyword']) for item in self.pending],
                'recommendations_enabled': self._daily_enabled(),
                'recommendations_paused': self.recommendations_stopped,
                'recommendations_source': getattr(self.daily,'source','daily'),
                'recommendations': self.daily.status(),
                'last_error': self._public_error(self.last_error)}

    def request(self, keyword, username='本机面板'):
        keyword = str(keyword).strip()
        username = str(username)
        if not 1 <= len(keyword) <= 120:
            raise ValueError('请输入 1–120 字的歌名、网易云歌曲链接或编号。')
        if self._guard().filter(keyword) is None or self._guard().filter(username) is None:
            raise ValueError('这条点歌内容不适合公开，未加入歌曲队列。')
        cfg = self.config.get('choose_song') or {}
        epoch = self._runtime_epoch()
        cancel = None
        with self.lock:
            if self.closed: raise ValueError('点歌服务已关闭。')
            if epoch is None: raise ValueError('音频当前急停或静音，未接受新点歌。')
            state = self.audio.song_status()
            if not cfg.get('enable') or not state['available']:
                raise ValueError('请启用点歌并使用 pygame 独立歌曲通道，保存后重新运行核心。')
            count = (len(self.pending) + bool(self.current and not self.current['cancelled'] and self.current['origin']=='request')
                     + state.get('queued_requests', state['queued_count']))
            if count >= max(1, min(20, int(cfg.get('queue_limit', 5)))):
                raise ValueError('歌曲队列已满，请等待或清空歌曲队列。')
            if time.monotonic() - self.last_request < max(0, float(cfg.get('request_cooldown', 2))):
                raise ValueError('点歌太快，请稍后再试。')
            self.pending.append({'keyword': keyword, 'username': username[:40], 'cancelled': False,
                                 'origin':'request', 'epoch':epoch})
            if self.current and self.current['origin']=='recommendation':
                self.current['cancelled'] = True
                cancel = self.current.get('download_cancel')
            self.recommendations_stopped = False
            self.last_request = time.monotonic()
            self.last_error = ''
            self.wake.set()
            self.start()
            status = self.status()
        if cancel is not None: cancel.cancel()
        return status

    def _work(self):
        while True:
            epoch = self._runtime_epoch()
            with self.lock:
                if self.closed:
                    self.running = False
                    return
                item = self.pending.pop(0) if self.pending else None
                if item is None and self._daily_enabled() and not self.recommendations_stopped and epoch is not None:
                    state, daily = self.audio.song_status(), self.daily.status()
                    if (state['available'] and not state['playing'] and not state['queued_count']
                            and not daily['retry_seconds'] and not daily['blocked_today']):
                        label='热歌榜' if getattr(self.daily,'source','daily')=='popular' else '每日推荐'
                        item = {'keyword':label, 'username':label, 'cancelled':False,
                                'origin':'recommendation', 'epoch':epoch,
                                'download_cancel':RecommendationDownload()}
                if item is None:
                    if not self._daily_enabled() or self.recommendations_stopped:
                        self.running = False
                        return
                    self.wake.clear()
                else: self.current = item
            if item is None:
                self.wake.wait(1)
                continue
            recommendation_loaded = False
            try:
                if item['cancelled'] or self.closed or item['epoch']!=self._runtime_epoch(): continue
                folder = self.config.get('choose_song', 'song_path') or str(Path.home() / '.local/share/dafeiyu/music')
                if item['origin']=='recommendation':
                    song = self.daily.next_song()
                    recommendation_loaded = True
                    if item['cancelled'] or self.closed: continue
                    options = {'cancel':item['download_cancel']} if self._owned_recommendation_resolver else {}
                    path, title = self.resolve_recommendation(song, folder, **options)
                else: path, title = self.resolve(item['keyword'], folder)
                if self._guard().filter(title) is None:
                    raise ValueError('这首歌曲的标题不适合公开，未加入播放队列。')
                runtime = getattr(self.audio, 'runtime_control', None)
                with runtime.lock if runtime is not None else nullcontext():
                    with self.lock:
                        if not self.closed and not item['cancelled'] and item['epoch']==self._runtime_epoch():
                            if not self.audio.song_status()['available']: raise ValueError('独立歌曲通道暂不可用，未打断聊天。')
                            if item['origin']=='request':
                                prioritize = getattr(self.audio, 'prioritize_requested_song', None)
                                if prioritize is not None: prioritize()
                            message = build(self.config, 'song', item['username'], path, song_title=title)
                            message['song_origin'] = item['origin']
                            result = self.audio.audio_synthesis(message)
                            if isinstance(result, dict) and result.get('code') == 1:
                                raise ValueError(result.get('msg', '歌曲未加入播放队列。'))
                            else:
                                self.last_error = ''
            except Exception as error:
                if recommendation_loaded and not item['cancelled'] and not self.closed:
                    try:
                        if isinstance(error, NeteaseTrackUnavailable): self.daily.skip_unavailable(song['id'])
                        else: self.daily.failed()
                    except NeteaseError: pass
                with self.lock:
                    if not item['cancelled']:
                        self.last_error = (self._public_error(str(error)) if isinstance(error, (NeteaseError, ValueError))
                                           else '点歌处理失败，请检查网易云连接与音频配置。')
            finally:
                with self.lock:
                    self.current = None

    def control(self, action):
        cancel = None
        with self.lock:
            if action == 'stop':
                self.recommendations_stopped = True
                self.pending.clear()
                if self.current:
                    self.current['cancelled'] = True
                    cancel = self.current.get('download_cancel')
                # Runtime estop already stopped every channel. Its muted player
                # deliberately refuses normal song commands; still clear this queue.
                runtime = getattr(self.audio, 'runtime_control', None)
                if not getattr(runtime, 'audio_muted', False): self.audio.stop_songs()
            elif action == 'skip':
                if self.current and not self.audio.song_status()['playing']:
                    self.current['cancelled'] = True
                    cancel = self.current.get('download_cancel')
                self.audio.skip_song()
            else:
                raise ValueError('未知歌曲操作。')
            self.last_error = ''
            self.wake.set()
            status = self.status()
        if cancel is not None: cancel.cancel()
        return status

    def comment(self, data):
        text = str(data.get('content', '')).strip()
        cfg = self.config.get('choose_song') or {}
        if not cfg.get('enable'):
            return False
        if self.is_control_command(text):
            if self.config.get('music_agent', 'enable') and self.config.get('chat_type') == 'chatgpt':
                return False
            self.last_error = '切歌和停止歌曲请使用本机面板；聊天语音继续播放。'
            return True
        for prefix in cfg.get('start_cmd', ['点歌']):
            if text.startswith(prefix):
                try:
                    self.request(text[len(prefix):], data.get('username', '观众'))
                except ValueError as error:
                    self.last_error = self._public_error(str(error))
                return True
        return False
