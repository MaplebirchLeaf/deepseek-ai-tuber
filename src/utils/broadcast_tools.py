"""Live controls for the broadcaster's model; reuse the original players and stage."""
from collections import deque
import threading

from utils.music_agent import MusicAgent


class BroadcastTools:
    def __init__(self, songs, audio, common, config, adapter):
        self.songs, self.audio, self.common, self.config = songs, audio, common, config
        self.music = MusicAgent({'enable': True}, songs, adapter)
        self.interactions = deque(maxlen=8)
        self.lock = threading.Lock()
        settings = config.get('game_agent', 'broadcast_tools') or {}
        initial = settings.get('initial_mix', {}) if isinstance(settings, dict) else {}
        for name, stream in [('speech', audio.mixer_normal), ('music', audio.mixer_song)]:
            value = initial.get(name, 100)
            if type(value) is not int or not 0 <= value <= 100:
                raise ValueError('初始直播音量须为0–100的整数。')
            if stream is not None:
                stream.set_gain(value / 100)

    @staticmethod
    def tools():
        definitions = [
            ('broadcast_status', '查看直播人声/歌曲、混音与最近真实互动，不包含账号资料。', {}),
            ('broadcast_mix', '调整直播通道相对配置音量的比例；不控制实体扬声器，不改变急停。', {
                'channel': {'type': 'string', 'enum': ['speech', 'music']},
                'percent': {'type': 'integer', 'minimum': 0, 'maximum': 100}}),
            ('broadcast_react', '对已发生的对话或礼物做一次角色动作或鼓掌，不制造礼物事件。', {
                'reaction': {'type': 'string', 'enum': ['clap', 'nod', 'shake', 'tilt', 'look', 'bounce', 'recoil']},
                'actor': {'type': 'string', 'enum': ['main', 'pet', 'both']}}),
        ]
        return MusicAgent.tools() + [{'type': 'function', 'function': {'name': name,
            'description': description, 'parameters': {'type': 'object', 'properties': properties,
                'required': list(properties), 'additionalProperties': False}}}
            for name, description, properties in definitions]

    def handles(self, name):
        return name in {'music_status', 'music_request', 'music_skip', 'music_stop',
                        'broadcast_status', 'broadcast_mix', 'broadcast_react'}

    def record_interaction(self, kind, data):
        if kind not in ('comment', 'gift', 'entrance'):
            return
        text = str(data.get('content', ''))
        if kind == 'gift':
            text = f"{data.get('gift_name', '礼物')} × {data.get('num', 1)}"
        username = str(data.get('username', '朋友'))
        if self.audio.broadcast_guard.filter(text) is None or self.audio.broadcast_guard.filter(username) is None:
            return
        with self.lock:
            self.interactions.append({'kind': kind, 'username': username[:24], 'text': text[:160],
                                      'simulated': data.get('simulated') is True})

    def status(self):
        with self.lock:
            interactions = list(self.interactions)
        levels = {}
        for name, stream in [('speech', self.audio.mixer_normal), ('music', self.audio.mixer_song)]:
            levels[name] = stream.gain_status() if stream is not None else None
        return {'music': self.music._status(), 'audio': self.audio.get_audio_info(),
                'voice_busy': bool(getattr(self.audio, 'is_voice_busy', lambda: False)()),
                'levels': levels, 'interactions': interactions}

    def context_snapshot(self):
        """Public facts for a model user message; internal JSON keys are not speech."""
        state = self.status()
        music = state['music']
        return {'音乐': {'播放中': music['playing'], '当前曲目': music['current_title'],
                        '等待曲目': music['queued_titles'], '点歌处理中': music['resolving'],
                        '点歌失败': music['request_failed']},
                '人声播放或合成中': state['voice_busy'],
                '相对音量百分比': {('人声' if key == 'speech' else '音乐'): value['percent']
                               for key, value in state['levels'].items() if value is not None},
                '近期真实互动': state['interactions']}

    def execute(self, name, args, username):
        if name.startswith('music_'):
            return self.music._execute(name, self.music._arguments(name, args), username)
        if not isinstance(args, dict):
            raise ValueError('直播控制参数无效。')
        if name == 'broadcast_status' and not args:
            return {'ok': True, 'state': self.status()}
        if name == 'broadcast_mix' and set(args) == {'channel', 'percent'}:
            channel, percent = args['channel'], args['percent']
            if channel not in ('speech', 'music') or type(percent) is not int or not 0 <= percent <= 100:
                raise ValueError('直播音量参数无效。')
            stream = self.audio.mixer_normal if channel == 'speech' else self.audio.mixer_song
            if stream is None:
                return {'ok': False, 'note': '当前直播播放通道不可用。'}
            stream.set_gain(percent / 100)
            return {'ok': True, 'channel': channel, **stream.gain_status()}
        if name == 'broadcast_react' and set(args) == {'reaction', 'actor'}:
            reaction, actor = args['reaction'], args['actor']
            if reaction not in ('clap', 'nod', 'shake', 'tilt', 'look', 'bounce', 'recoil') or actor not in ('main', 'pet', 'both'):
                raise ValueError('角色反馈参数无效。')
            url = self.config.get('web_captions_printer', 'api_ip_port')
            if not self.config.get('web_captions_printer', 'enable') or not url:
                return {'ok': False, 'note': '角色画面未连接。'}
            sent = self.common.notify_stage(url, '/effect', {
                'name': 'clap' if reaction == 'clap' else 'gesture:' + reaction, 'actor': actor})
            return {'ok': bool(sent), 'note': '已提交角色反馈。' if sent else '角色反馈暂未送达。'}
        raise ValueError('未提供该直播控制。')
