"""Public display settings; never return the private provider configuration."""
import json
import os
from pathlib import Path

from project_paths import DEFAULT_CONFIG

CAST_OPTIONS = {'main': '仅大鲸鱼', 'pet': '仅小鲸鱼', 'both': '两个一起'}
SMALL_PERSONA = '你叫小鲸鱼，是活泼机灵的陪伴角色，说话简短俏皮；你与大鲸鱼是不同角色，不冒用对方的名字或经历。'
DEFAULT_ANNOUNCEMENT = '欢迎来到直播间，来聊聊今天的小事。'


def public_settings(path=None):
    path = Path(path or os.environ.get('LUNA_CONFIG_PATH') or DEFAULT_CONFIG)
    data = json.loads(path.read_text(encoding='utf-8'))
    settings = data.get('stage') or {}
    cast = settings.get('cast', 'both')
    return {
        'cast': cast if cast in CAST_OPTIONS else 'both',
        'announcement': str(settings.get('announcement', DEFAULT_ANNOUNCEMENT))[:120],
        'reactions': bool(settings.get('reactions', True)),
    }
