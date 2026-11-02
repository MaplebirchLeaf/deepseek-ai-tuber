"""Operator replay of generated audio, through the original playback queue."""
from pathlib import Path

from project_paths import ROOT
from utils.message import build


def replay_message(config, data, root=ROOT):
    speaker = data.get('speaker', 'main')
    if speaker not in ('main', 'pet'):
        raise ValueError('只能指定大鲸鱼或小鲸鱼作为说话角色。')
    path = Path(data.get('file_path', '')).resolve()
    if (not path.is_relative_to((root / 'out').resolve()) or not path.is_file()
            or path.suffix.lower() not in {'.mp3', '.wav', '.ogg', '.flac'}):
        raise ValueError('只能重放 out/ 中已有的生成音频。')
    return build(config, 'local_qa_audio', '本地重放', str(data.get('content', ''))[:1000],
                 file_path=str(path), speaker=speaker)
