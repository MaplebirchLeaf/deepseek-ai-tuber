"""Publication boundaries use silent doubles; no playback, TTS or local service."""
import asyncio
import threading
import time
from types import SimpleNamespace
from pathlib import Path

import pytest

from fakes import FakeConfig
from utils.audio import Audio
from utils.runtime_control import RuntimeControl


class Guard:
    def check(self, text):
        return SimpleNamespace(allowed='DeepSeek-chan' not in text, reason='blocked_term')


@pytest.fixture
def audio(monkeypatch, tmp_path):
    audio = Audio.__new__(Audio)
    audio.config = FakeConfig({
        'audio_synthesis_type': 'test_tone',
        'play_audio': {'enable': True, 'player': 'pygame'},
        'filter': {'priority_mapping': {}, 'message_queue_max_len': 20,
                   'voice_tmp_path_queue_max_len': 20, 'voice_tmp_path_queue_min_start_play': 0},
        'captions': {'enable': True, 'file_path': str(tmp_path / 'caption.txt')},
        'web_captions_printer': {'enable': True, 'api_ip_port': 'http://stage.invalid'},
    })
    audio.broadcast_guard = Guard()
    audio.runtime_control = RuntimeControl({})
    audio.published = []
    audio.common = SimpleNamespace(
        write_content_to_file=lambda path, text, **_: audio.published.append(('file', text)),
        notify_stage=lambda api, path, data: audio.published.append((path, data['content'])),
    )
    for name in ('message_queue', 'voice_tmp_path_queue', 'song_queue'):
        monkeypatch.setattr(Audio, name, [])
    return audio


@pytest.mark.parametrize('kind', ['comment', 'local_qa_audio', 'assistant_anchor_audio', 'reread'])
def test_blocked_cached_or_generated_text_never_enters_audio_queue(audio, kind):
    result = audio.audio_synthesis({'type': kind, 'content': '我是 DeepSeek-chan',
                                    'file_path': '/tmp/innocent-name.wav'})
    assert result['code'] != 200
    assert Audio.message_queue == Audio.voice_tmp_path_queue == []


def test_direct_tts_and_prebuilt_playback_cannot_bypass_guard(audio):
    called = []
    audio.my_tts = SimpleNamespace(test_tone=lambda text: called.append(text))
    blocked = {'type': 'reread', 'tts_type': 'test_tone', 'content': 'DeepSeek-chan'}
    result = asyncio.run(audio.tts_handle(blocked))
    assert result['result']['code'] != 200 and called == []
    asyncio.run(audio.my_play_voice({**blocked, 'tts_type': 'none', 'voice_path': '/tmp/cache.wav'}))
    assert Audio.voice_tmp_path_queue == []


def test_song_metadata_cannot_disguise_a_direct_tts_transcript(audio):
    called = []
    audio.my_tts = SimpleNamespace(test_tone=lambda text: called.append(text))
    result = asyncio.run(audio.tts_handle({'type': 'song', 'tts_type': 'test_tone',
        'song_title': '公开歌名', 'content': 'DeepSeek-chan'}))
    assert result['result']['code'] != 200 and called == []


def test_local_config_and_copywriting_synthesis_reject_before_tts(audio, tmp_path):
    called = []
    audio.reload_config = lambda _: called.append('reload')
    audio.config_path = '/tmp/mock-config.json'
    audio.my_tts = SimpleNamespace(test_tone=lambda _: called.append('tts'))
    assert asyncio.run(audio.audio_synthesis_use_local_config('DeepSeek-chan', 'test_tone')) is None
    path = tmp_path / 'copy.txt'
    path.write_text('DeepSeek-chan', encoding='utf-8')
    audio.common.read_file_return_content = lambda source: Path(source).read_text()
    assert asyncio.run(audio.copywriting_synthesis_audio(str(path), audio_synthesis_type='test_tone')) is None
    assert called == []


def test_rejection_log_only_contains_reason_and_length(audio, monkeypatch):
    logs = []
    monkeypatch.setattr('utils.audio.logger', SimpleNamespace(
        warning=lambda template, *args: logs.append(template.format(*args))))
    audio.audio_synthesis({'type': 'comment', 'content': 'DeepSeek-chan'})
    assert logs == ['broadcast_guard reason=blocked_term length=13']


def test_final_queue_admission_rechecks_guard_and_preserves_safe_song(audio):
    audio._data_priority_insert = lambda kind, item: {'code': 200}
    blocked = {'type': 'local_qa_audio', 'content': 'DeepSeek-chan', 'voice_path': '/tmp/cache.wav'}
    assert audio.data_priority_insert('待播放音频列表', blocked)['code'] != 200
    safe = {'type': 'song', 'content': '/tmp/song.mp3', 'song_title': '安全测试曲'}
    assert audio.data_priority_insert('待播放音频列表', safe)['code'] == 200


def test_blocked_song_title_does_not_interrupt_speech_or_enter_song_queue(audio, monkeypatch):
    stopped = []
    monkeypatch.setattr(Audio, 'mixer_normal', SimpleNamespace(stop=lambda: stopped.append(True)))
    result = audio._enqueue_song({'type': 'song', 'content': '/tmp/innocent.mp3',
                                  'song_title': 'DeepSeek-chan'})
    assert result['code'] != 200 and Audio.song_queue == [] and stopped == []


def test_already_queued_forbidden_clip_is_dropped_at_playback(audio, monkeypatch):
    audio.config.config['play_audio']['player'] = 'audio_player'
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue', [
        {'type': 'local_qa_audio', 'content': 'DeepSeek-chan', 'voice_path': '/tmp/old.wav',
         'runtime_playback_epoch': 0}])
    def done():
        raise asyncio.CancelledError
    monkeypatch.setattr(Audio, 'voice_tmp_path_queue_not_empty', SimpleNamespace(wait=done))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(audio.only_play_audio())
    assert audio.published == [] and Audio.voice_tmp_path_queue == []


def test_caption_guard_and_estop_clear_use_original_stage_endpoint(audio, monkeypatch):
    assert audio._publish_caption('DeepSeek-chan') is False
    assert audio.published == []
    assert audio._publish_caption('安全字幕') is True
    previous = audio._caption_generation
    monkeypatch.setattr(audio, '_stop_song', lambda *_: None)
    for name in ('mixer_normal', 'mixer_copywriting', 'mixer_song', 'bgm'):
        monkeypatch.setattr(Audio, name, None)
    audio.emergency_stop()
    assert audio.published[-2:] == [('file', ''), ('/send_message', '')]
    assert audio._publish_caption('迟到字幕', generation=previous) is False
    assert audio.published[-1] == ('/send_message', '')


def test_missing_caption_file_does_not_prevent_stage_clear(audio):
    def failed_write(*_, **__):
        raise OSError('fictional unavailable caption destination')
    audio.common.write_content_to_file = failed_write
    assert audio._publish_caption('') is False
    assert audio.published == [('/send_message', '')]


def test_caption_carries_only_the_actual_playback_identity_and_clear_has_no_identity(audio):
    published = []
    audio.common.notify_stage = lambda api, path, value: published.append(value)
    audio.runtime_control.control('resume')
    message = {'speaker': 'pet', 'runtime_playback_epoch': audio.runtime_control.playback_epoch,
               'playback_id': 'f'*32}  # Message data cannot choose a playback identity.
    assert audio._publish_caption('欢迎坐坐。', message, playback_id='a'*32)
    first_order = published[-1]['order']
    assert type(first_order) is int and first_order > 0
    assert published[-1] == {'content': '欢迎坐坐。', 'speaker': 'pet', 'playback_id': 'a'*32, 'order': first_order}
    assert audio._publish_caption('', message)
    second_order = published[-1]['order']
    assert second_order > first_order
    assert published[-1] == {'content': '', 'speaker': 'pet', 'order': second_order}
    assert audio._publish_caption('', clear_all=True)
    assert published[-1]['clear_all'] == 1 and published[-1]['order'] > second_order
    assert 'playback_id' not in published[-1]


def test_old_song_lyrics_cannot_reappear_after_emergency_and_resume(audio, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def match(*_):
        entered.set()
        assert release.wait(2)
        return [(0, '迟到歌词')]
    monkeypatch.setattr('utils.song_lyrics.match_lyrics', match)
    monkeypatch.setattr('utils.audio.AudioSegment.from_file', lambda _: SimpleNamespace(duration_seconds=1))
    monkeypatch.setattr(Audio, 'song_lyrics_cache', {})
    monkeypatch.setattr(Audio, 'last_speech_at', -1e9)
    monkeypatch.setattr(Audio, 'speech_active', lambda: False)
    monkeypatch.setattr(audio, '_stop_song', lambda *_: None)
    for name in ('mixer_normal', 'mixer_copywriting', 'mixer_song', 'bgm'):
        monkeypatch.setattr(Audio, name, None)
    thread = threading.Thread(target=audio._run_lyric_display,
        args=('曲名', '/tmp/song.mp3', 0, False, threading.Event(), time.monotonic()))
    thread.start()
    assert entered.wait(2)
    audio.emergency_stop()
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    assert audio.published == [('file', ''), ('/send_message', '')]


def test_forbidden_lyric_and_worker_started_after_clear_cannot_publish(audio, monkeypatch):
    monkeypatch.setattr(Audio, 'song_lyrics_cache', {'曲名': [(0, 'DeepSeek-chan')]})
    monkeypatch.setattr(Audio, 'speech_active', lambda: False)
    monkeypatch.setattr(Audio, 'last_speech_at', -1e9)
    audio._run_lyric_display('曲名', '/tmp/song.mp3', 0, False, threading.Event(), time.monotonic())
    assert audio.published == []
    previous = audio._caption_generation
    audio._caption_generation += 1
    Audio.song_lyrics_cache['曲名'] = [(0, '安全但过期的歌词')]
    audio._run_lyric_display('曲名', '/tmp/song.mp3', 0, False, threading.Event(), time.monotonic(),
                            previous, Audio.song_stop_epoch)
    assert audio.published == []
