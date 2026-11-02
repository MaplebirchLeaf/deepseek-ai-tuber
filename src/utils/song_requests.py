"""Bounded song requests; network work never holds the chat processing thread."""
from pathlib import Path
from contextlib import nullcontext
import threading
import time
import re

from utils.broadcast_guard import BroadcastGuard
from utils.message import build
from utils.netease_music import NeteaseError, request_netease_song


class SongRequests:
    @staticmethod
    def is_control_command(text):
        return isinstance(text, str) and text.strip() in (
            '下一首', '切歌', '取消点歌', '关闭歌曲', '取消歌曲', '别唱了')

    def __init__(self, config, audio, resolver=request_netease_song):
        self.config, self.audio, self.resolve = config, audio, resolver
        self.broadcast_guard = getattr(audio, 'broadcast_guard', None) or BroadcastGuard.from_config(config)
        self.lock = threading.RLock()
        self.pending = []
        self.current = None
        self.last_error = ''
        self.last_request = float('-inf')
        self.running = False
        self.worker = None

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
            if 'current_title' in state:
                state['current_title'] = self._public_text(state['current_title'])
            if 'queued_titles' in state:
                state['queued_titles'] = [self._public_text(title) for title in state['queued_titles']]
            return {**state, 'enabled': bool(self.config.get('choose_song', 'enable')),
                'resolving': self._public_text(self.current['keyword']) if self.current and not self.current['cancelled'] else '',
                'cancelling': bool(self.current and self.current['cancelled']),
                'pending_requests': [self._public_text(item['keyword']) for item in self.pending],
                'last_error': self._public_error(self.last_error)}

    def request(self, keyword, username='本机面板'):
        keyword = str(keyword).strip()
        username = str(username)
        if not 1 <= len(keyword) <= 120:
            raise ValueError('请输入 1–120 字的歌名、网易云歌曲链接或编号。')
        if self._guard().filter(keyword) is None or self._guard().filter(username) is None:
            raise ValueError('这条点歌内容不适合公开，未加入歌曲队列。')
        cfg = self.config.get('choose_song') or {}
        with self.lock:
            state = self.audio.song_status()
            if not cfg.get('enable') or not state['available']:
                raise ValueError('请启用点歌并使用 pygame 独立歌曲通道，保存后重新运行核心。')
            count = len(self.pending) + bool(self.current and not self.current['cancelled']) + state['queued_count']
            if count >= max(1, min(20, int(cfg.get('queue_limit', 5)))):
                raise ValueError('歌曲队列已满，请等待或清空歌曲队列。')
            if time.monotonic() - self.last_request < max(0, float(cfg.get('request_cooldown', 2))):
                raise ValueError('点歌太快，请稍后再试。')
            self.pending.append({'keyword': keyword, 'username': username[:40], 'cancelled': False})
            self.last_request = time.monotonic()
            self.last_error = ''
            if not self.running:
                self.running = True
                self.worker = threading.Thread(target=self._work, daemon=True, name='netease-requests')
                self.worker.start()
            return self.status()

    def _work(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.running = False
                    return
                item = self.current = self.pending.pop(0)
            try:
                folder = self.config.get('choose_song', 'song_path') or str(Path.home() / '.local/share/dafeiyu/music')
                path, title = self.resolve(item['keyword'], folder)
                if self._guard().filter(title) is None:
                    raise ValueError('这首歌曲的标题不适合公开，未加入播放队列。')
                runtime = getattr(self.audio, 'runtime_control', None)
                with runtime.lock if runtime is not None else nullcontext():
                    with self.lock:
                        if not item['cancelled']:
                            result = self.audio.audio_synthesis(build(self.config, 'song', item['username'], path,
                                                                     song_title=title))
                            if isinstance(result, dict) and result.get('code') == 1:
                                self.last_error = self._public_error(result.get('msg', '歌曲未加入播放队列。'))
            except (NeteaseError, ValueError) as error:
                with self.lock:
                    if not item['cancelled']:
                        self.last_error = self._public_error(str(error))
            except Exception:
                with self.lock:
                    if not item['cancelled']:
                        self.last_error = '点歌处理失败，请检查网易云连接与音频配置。'
            finally:
                with self.lock:
                    self.current = None

    def control(self, action):
        with self.lock:
            if action == 'stop':
                self.pending.clear()
                if self.current:
                    self.current['cancelled'] = True
                self.audio.stop_songs()
            elif action == 'skip':
                if self.current and not self.audio.song_status()['playing']:
                    self.current['cancelled'] = True
                self.audio.skip_song()
            else:
                raise ValueError('未知歌曲操作。')
            self.last_error = ''
            return self.status()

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
