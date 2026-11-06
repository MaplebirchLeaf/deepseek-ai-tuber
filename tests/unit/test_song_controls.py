"""Song controls exercise the real queues with silent streams and no services."""
import threading
from types import SimpleNamespace

import pytest

from fakes import FakeConfig
from utils.audio import Audio
from utils.audio_handle.playback_stream import PlaybackStream


class SilentStream:
    def __init__(self):
        self.loaded = []
        self.played = []
        self.fades = []
        self.stops = 0
        self.volumes = []
        self.volume_at_play = None
        self.busy = False
        self.on_load = lambda: None

    def load(self, path):
        self.loaded.append(path)
        self.on_load()

    def prepare(self):
        return object()

    def play(self, prepared_sound=None):
        self.volume_at_play = self.volumes[-1] if self.volumes else None
        self.played.append(self.loaded[-1])
        return 'silent-playback'

    def init(self):
        pass

    def set_volume(self, value):
        self.volumes.append(value)

    def get_busy(self):
        return self.busy

    def fadeout(self, ms):
        self.fades.append(ms)
        self.busy = False

    def stop(self):
        self.stops += 1
        self.busy = False


def song(title, **extra):
    return {"type": "song", "tts_type": "none", "content": f"/songs/{title}.mp3",
            "voice_path": f"/songs/{title}.mp3", **extra}


@pytest.fixture
def audio(monkeypatch, tmp_path):
    for name, value in {
        "message_queue": [], "voice_tmp_path_queue": [], "song_queue": [],
        "song_current": None, "song_playing": False, "normal_playing_song": False,
        "song_stop_epoch": 0, "song_resume_epoch": 0, "song_queue_epoch": 0,
        "last_speech_at": -1e9,
        "voice_tmp_path_queue_not_empty_flag": True,
        "mixer_song": SilentStream(), "mixer_normal": SilentStream(),
    }.items():
        monkeypatch.setattr(Audio, name, value, raising=False)
    instance = Audio.__new__(Audio)
    instance.config = FakeConfig({
        "play_audio": {"enable": True, "player": "pygame", "out_path": str(tmp_path)},
        "visual_body": "live2d",
        "choose_song": {"overlap_speech": True, "show_title": False, "show_lyrics": False},
        "filter": {"priority_mapping": {"song": 5, "comment": 5},
                   "message_queue_max_len": 100, "voice_tmp_path_queue_max_len": 100,
                   "voice_tmp_path_queue_min_start_play": 0},
    })
    async def callback():
        pass
    instance.send_audio_play_info_to_callback = callback
    monkeypatch.setattr("utils.runtime_store.get_store", lambda: None)
    return instance


def test_status_covers_all_song_stages_without_exposing_paths(audio):
    Audio.song_current = song("正在播放", _song_started=True)
    Audio.song_playing = True
    Audio.song_queue = [song("下一首")]
    Audio.voice_tmp_path_queue = [{"type": "comment", "voice_path": "/private/chat.wav"}, song("待播放")]
    Audio.message_queue = [{"type": "comment", "content": "聊天"}, song("待调度")]

    state = audio.song_status()
    assert state == {"available": True, "mode": "overlap", "playing": True,
                     "preparing": False, "current_playback_id": None, "stopping": False, "current_title": "正在播放",
                     "queued_titles": ["下一首", "待播放", "待调度"], "queued_count": 3,
                     "current_source": "request", "queued_requests": 3,
                     "queue_limit": 5}


def test_requested_song_only_replaces_recommendations_without_touching_speech(audio):
    Audio.song_current = song('推荐', song_origin='recommendation')
    Audio.song_playing = True
    requested = song('观众点歌')
    Audio.song_queue = [song('下一首推荐', song_origin='recommendation'), requested]
    speech = {'type':'comment','voice_path':'chat.wav'}
    Audio.voice_tmp_path_queue = [speech]
    Audio.message_queue = [{'type':'comment','content':'等着回复'}]
    Audio.mixer_normal.busy = True
    audio.prioritize_requested_song()
    assert Audio.song_queue == [requested]
    assert Audio.voice_tmp_path_queue == [speech]
    assert Audio.message_queue == [{'type':'comment','content':'等着回复'}]
    assert Audio.mixer_normal.busy and Audio.mixer_normal.stops == 0
    assert Audio.mixer_song.fades == [300]


@pytest.mark.parametrize('origin', ['recommendation', 'request'])
def test_ready_request_interrupts_current_music_and_goes_first_without_touching_speech(audio, origin):
    current = song('正在播', song_origin=origin)
    queued = song('之前排队', song_origin='request')
    Audio.song_current, Audio.song_playing = current, True
    Audio.song_queue = [song('待播推荐', song_origin='recommendation'), queued]
    speech = {'type': 'comment', 'voice_path': 'pet.wav', 'speaker': 'pet'}
    Audio.voice_tmp_path_queue = [speech]
    Audio.message_queue = [{'type': 'comment', 'content': '下一条回复'}]
    Audio.mixer_normal.busy = True
    requested = song('新插播', song_origin='request')

    assert audio._enqueue_song(requested)['code'] == 200

    assert current.get('_song_cancelled') is True
    assert Audio.song_queue == [requested, queued]
    assert Audio.mixer_song.fades == [300]
    assert Audio.voice_tmp_path_queue == [speech]
    assert Audio.message_queue == [{'type': 'comment', 'content': '下一条回复'}]
    assert Audio.mixer_normal.busy and Audio.mixer_normal.stops == 0


def test_rejected_request_does_not_cancel_current_song_or_drop_any_waiting_song(audio):
    audio.config.config['choose_song']['queue_limit'] = 1
    current, queued = song('继续播放', song_origin='request'), song('已排队', song_origin='request')
    Audio.song_current, Audio.song_playing = current, True
    Audio.song_queue = [queued]
    assert audio._enqueue_song(song('队列已满', song_origin='request'))['code'] != 200
    assert not current.get('_song_cancelled') and Audio.song_queue == [queued]
    assert Audio.mixer_song.fades == []


def test_recommendations_do_not_use_up_the_requested_song_queue(audio):
    audio.config.config['choose_song']['queue_limit'] = 1
    Audio.song_queue = [song('自动推荐', song_origin='recommendation')]
    requested = song('新插播', song_origin='request')
    assert audio._enqueue_song(requested)['code'] == 200
    assert Audio.song_queue == [requested]


def test_background_resume_does_not_interrupt_the_current_requested_song(audio):
    current = song('新点歌', song_origin='request')
    queued = song('待播', song_origin='request')
    resumed = song('旧曲续播', song_origin='request', resumed=True)
    Audio.song_current, Audio.song_playing = current, True
    Audio.song_queue = [queued]
    assert audio._enqueue_song(resumed)['code'] == 200
    assert not current.get('_song_cancelled') and Audio.mixer_song.fades == []
    assert Audio.song_queue == [queued, resumed]


def test_loading_song_is_preparing_until_playback_has_actually_started(audio):
    phases = []
    Audio.mixer_song.on_load = lambda: phases.append(audio.song_status())
    audio.song_playback_result = lambda _message, started: phases.append(audio.song_status()) if started else None
    audio._play_song(song('本地曲', song_origin='request'))
    assert phases[0]['preparing'] is True and phases[0]['playing'] is False
    assert phases[1]['preparing'] is False and phases[1]['playing'] is True


def test_current_song_identity_comes_only_from_successful_stream_start(audio):
    observations = []
    identifier = 'a' * 32
    Audio.mixer_song.play = lambda **_: identifier
    Audio.mixer_song.on_load = lambda: observations.append(audio.song_status())
    audio.song_playback_result = lambda _message, started: observations.append(audio.song_status()) if started else None
    audio._play_song(song('同曲重播', song_origin='request'))
    assert observations[0].get('current_playback_id') is None
    assert observations[1].get('current_playback_id') == identifier
    assert audio.song_status().get('current_playback_id') is None


@pytest.mark.parametrize('identifier', [None, '', 'A'*32, 'x'*32, 'a'*31, '/private/audio.wav', True])
def test_status_never_exports_an_invalid_song_playback_identity(audio, identifier):
    Audio.song_current = song('曲名', _song_started=True, _song_playback_id=identifier)
    assert audio.song_status().get('current_playback_id') is None
    assert '/private' not in str(audio.song_status())


def test_rejected_stream_start_is_not_reported_as_playing(audio):
    Audio.mixer_song.play = lambda **_: None
    results = []
    audio.song_playback_result = lambda _message, started: results.append(started)
    audio._play_song(song('未开始', song_origin='request'))
    assert results == [False]
    assert not audio.song_status()['playing'] and not audio.song_status()['preparing']


@pytest.mark.parametrize('fails', [False, True])
def test_request_keeps_current_music_until_resolution_succeeds(audio, fails):
    from utils.netease_music import NeteaseError
    from utils.song_requests import SongRequests
    entered, release = threading.Event(), threading.Event()
    audio.config.config['audio_synthesis_type'] = 'test_tone'
    audio.config.config['choose_song'].update(enable=True, request_cooldown=0)
    current = song('原曲', song_origin='request', _song_started=True)
    Audio.song_current, Audio.song_playing = current, True
    Audio.mixer_song.busy = Audio.mixer_normal.busy = True
    def resolve(*_):
        entered.set()
        assert release.wait(2)
        if fails:
            raise NeteaseError('这首暂无完整播放权限。')
        return '/tmp/insert.mp3', '新插播'
    service = SongRequests(audio.config, audio, resolver=resolve)
    try:
        service.request('新插播', '观众')
        assert entered.wait(1)
        status = service.status()
        assert status['resolving'] == '新插播' and status['current_title'] == '原曲'
        assert status['playing'] and not current.get('_song_cancelled')
        release.set()
        service.worker.join(2)
        assert not service.worker.is_alive()
        assert bool(current.get('_song_cancelled')) is not fails
        assert audio.song_status()['queued_titles'] == ([] if fails else ['新插播'])
        assert Audio.mixer_normal.busy and Audio.mixer_normal.stops == 0
    finally:
        release.set()
        service.close()


@pytest.mark.parametrize("overlap", [True, False])
def test_song_dispatch_does_not_wait_for_busy_speech_when_overlap_enabled(audio, overlap):
    audio.config.config["audio_synthesis_type"] = "test_tone"
    audio.config.config["choose_song"]["overlap_speech"] = overlap
    Audio.mixer_normal.busy = True  # only_play_audio is occupied by the spoken reply.
    speech = {"type": "comment", "voice_path": "chat.wav", "speaker": "pet"}
    pending = {"type": "comment", "content": "下一条回复"}
    Audio.voice_tmp_path_queue = [speech]
    Audio.message_queue = [pending]

    result = audio.audio_synthesis(song("现在播放", song_title="歌曲 - 歌手", song_origin="recommendation"))

    assert result["code"] == 200
    assert Audio.mixer_normal.busy is True and Audio.mixer_normal.stops == 0
    assert Audio.voice_tmp_path_queue == [speech]
    if overlap:
        assert [item["song_title"] for item in Audio.song_queue] == ["歌曲 - 歌手"]
        assert Audio.song_queue[0]['song_origin'] == 'recommendation'
        assert audio.song_status()['queued_requests'] == 0
        assert Audio.message_queue == [pending]
    else:
        assert Audio.song_queue == []
        assert Audio.message_queue[0] is pending
        assert Audio.message_queue[1]["type"] == "song"


def test_skip_preserves_next_songs_and_all_speech(audio):
    current = song("当前")
    Audio.song_current = current
    Audio.song_playing = True
    Audio.song_queue = [song("下一首")]
    pending = {"type": "comment", "content": "等待合成"}
    speech = {"type": "comment", "voice_path": "chat.wav", "speaker": "pet"}
    Audio.message_queue = [pending]
    Audio.voice_tmp_path_queue = [speech, song("再下一首")]

    state = audio.skip_song(fade_ms=120)
    assert state["stopping"] is True
    assert state["queued_titles"] == ["下一首", "再下一首"]
    assert Audio.message_queue == [pending]
    assert Audio.voice_tmp_path_queue[0] is speech
    assert Audio.mixer_normal.fades == [] and Audio.mixer_normal.stops == 0
    assert Audio.mixer_song.fades == [120]


def test_repeated_skip_does_not_touch_the_next_queued_song(audio):
    Audio.song_current = song("当前")
    Audio.song_queue = [song("下一首")]
    audio.skip_song()
    audio.skip_song()
    assert Audio.mixer_song.fades == [300]
    assert audio.song_status()["queued_titles"] == ["下一首"]


def test_skip_when_idle_does_not_drop_or_stop_next_song(audio):
    queued = song("下一首")
    Audio.song_queue = [queued]
    state = audio.skip_song(fade_ms=0)
    assert state["queued_count"] == 1
    assert Audio.song_queue == [queued]
    assert Audio.mixer_song.stops == 0


def test_stop_still_silences_song_channel_if_bookkeeping_is_empty(audio):
    # A previous player error must not make the explicit stop button ineffective.
    Audio.mixer_song.busy = True
    audio.stop_songs(fade_ms=0)
    assert Audio.mixer_song.busy is False
    assert Audio.mixer_song.stops == 1
    assert Audio.mixer_normal.stops == 0


def test_clear_removes_only_songs_and_their_temporary_files(audio, tmp_path):
    regular = tmp_path / "owned.mp3"
    regular.write_bytes(b"source")
    temp = tmp_path / "resume.mp3"
    temp.write_bytes(b"temporary")
    chat = {"type": "comment", "content": "等待合成"}
    speech = {"type": "comment", "voice_path": "pet.wav", "speaker": "pet"}
    Audio.song_current = song("当前")
    Audio.song_playing = True
    Audio.song_queue = [song("队列")]
    Audio.message_queue = [chat, song("消息")]
    Audio.voice_tmp_path_queue = [song("原文件", voice_path=str(regular)), speech,
                                  song("续播", voice_path=str(temp), temp_file=True)]

    state = audio.stop_songs(fade_ms=0)
    assert state["queued_count"] == 0 and state["stopping"] is True
    assert Audio.song_queue == [] and Audio.message_queue == [chat]
    assert Audio.voice_tmp_path_queue == [speech]
    assert regular.exists() and not temp.exists()
    assert Audio.mixer_song.stops == 1
    assert Audio.mixer_normal.stops == 0


@pytest.mark.parametrize("operation", ["skip_song", "stop_songs"])
@pytest.mark.parametrize("mode", ["legacy", "unavailable"])
def test_unsafe_shared_player_controls_are_rejected(audio, operation, mode):
    if mode == "legacy":
        audio.config.config["choose_song"]["overlap_speech"] = False
    else:
        Audio.mixer_song = None
    queued = song("保留")
    Audio.message_queue = [queued]
    assert audio.song_status()["mode"] == mode
    with pytest.raises(RuntimeError, match="独立"):
        getattr(audio, operation)()
    assert Audio.message_queue == [queued]
    assert Audio.mixer_normal.stops == 0


@pytest.mark.parametrize("disabled", ["playback", "synthesis"])
def test_silent_playback_configuration_is_unavailable(audio, disabled):
    if disabled == "playback":
        audio.config.config["play_audio"]["enable"] = False
    else:
        audio.config.config["audio_synthesis_type"] = "none"
    state = audio.song_status()
    assert state["available"] is False and state["mode"] == "unavailable"
    with pytest.raises(RuntimeError, match="独立"):
        audio.skip_song()


@pytest.mark.parametrize("stage", ["等待合成消息", "待播放音频"])
def test_clear_rejects_already_popped_song_when_it_reaches_next_stage(audio, stage):
    old_song = song("已出队")
    assert audio.data_priority_insert("等待合成消息", old_song)["code"] == 200
    Audio.message_queue.pop(0)  # A consumer owns this dict while clear runs.
    audio.stop_songs(fade_ms=0)
    result = audio.data_priority_insert(stage, old_song)
    assert result["code"] != 200
    assert Audio.message_queue == [] and Audio.voice_tmp_path_queue == []
    assert audio._enqueue_song(old_song)["code"] != 200
    assert Audio.song_queue == []


def test_queue_limit_counts_all_waiting_song_stages_but_not_speech(audio):
    audio.config.config["choose_song"]["queue_limit"] = 2
    Audio.message_queue = [{"type": "comment", "content": "人声不计歌曲数"}]
    first = song("第一首")
    assert audio.data_priority_insert("等待合成消息", first)["code"] == 200
    assert audio._enqueue_song(song("第二首"))["code"] == 200
    assert audio.data_priority_insert("待播放音频", song("太多了"))["code"] != 200
    Audio.message_queue.remove(first)
    assert audio.data_priority_insert("待播放音频", first)["code"] == 200
    assert audio.song_status()["queued_count"] == 2


def test_clear_during_decode_prevents_song_from_starting(audio):
    Audio.mixer_song.on_load = lambda: audio.stop_songs(fade_ms=0)
    audio._play_song(song("正在解码"))
    assert Audio.mixer_song.played == []
    assert Audio.song_current is None and Audio.song_playing is False


def test_clear_while_loading_in_another_thread_prevents_play(audio):
    entered, release = threading.Event(), threading.Event()
    def loading():
        entered.set()
        assert release.wait(2)
    Audio.mixer_song.on_load = loading
    player = threading.Thread(target=audio._play_song, args=(song("载入中"),))
    player.start()
    try:
        assert entered.wait(2)
        audio.stop_songs(fade_ms=0)
    finally:
        release.set()
        player.join(2)
    assert not player.is_alive()
    assert Audio.mixer_song.played == []
    assert audio.song_status()["playing"] is False


@pytest.mark.parametrize("operation", ["skip_song", "stop_songs"])
def test_control_during_real_stream_decode_returns_before_decode_finishes(audio, operation):
    """Actual decoding is in PlaybackStream.play, not its path-only load method."""
    entered, release, control_done = threading.Event(), threading.Event(), threading.Event()
    played, errors = [], []
    stream = PlaybackStream(3)
    stream._channel = SimpleNamespace(play=played.append, stop=lambda: None,
                                      get_busy=lambda: False, set_volume=lambda value: None)
    stream.init = lambda: None  # No pygame device is opened.
    def decode():
        entered.set()
        assert release.wait(3)
        return object()
    stream._load_sound = decode
    Audio.mixer_song = stream
    current = song("真正解码中")
    def play():
        try:
            audio._play_song(current)
        except BaseException as exc:
            errors.append(exc)
    def control():
        try:
            getattr(audio, operation)(fade_ms=0)
        except BaseException as exc:
            errors.append(exc)
        finally:
            control_done.set()
    player = threading.Thread(target=play)
    controller = threading.Thread(target=control)
    player.start()
    try:
        assert entered.wait(2)
        controller.start()
        assert control_done.wait(1), "歌曲解码占住了取消锁"
        assert current.get("_song_cancelled") is True
    finally:
        release.set()
        player.join(2)
        if controller.ident is not None:
            controller.join(2)
    assert not player.is_alive() and not controller.is_alive()
    assert errors == []
    assert played == []
    assert Audio.mixer_normal.stops == 0


@pytest.mark.parametrize("failure", ["unavailable", "decode_error"])
def test_prepare_failure_releases_song_state_and_temporary_clip(audio, tmp_path, failure):
    temp = tmp_path / "resume.mp3"
    temp.write_bytes(b"mock temporary clip")
    def prepare():
        if failure == "decode_error":
            raise OSError("mock decoding failed")
        return None
    Audio.mixer_song.prepare = prepare
    results = []
    audio.song_playback_result = lambda message, started: results.append(started)
    current = song("预加载失败", voice_path=str(temp), temp_file=True, song_origin='recommendation')
    if failure == "decode_error":
        with pytest.raises(OSError, match="decoding"):
            audio._play_song(current)
    else:
        audio._play_song(current)
    assert Audio.song_current is None and Audio.song_playing is False
    assert Audio.mixer_song.played == [] and Audio.mixer_normal.stops == 0
    assert not temp.exists()
    assert results == [False]


def test_recommendation_success_reports_actual_play_after_prepare(audio):
    results = []
    audio.song_playback_result = lambda message, started: results.append((started, list(Audio.mixer_song.played)))
    audio._play_song(song('已解码推荐', song_origin='recommendation'))
    assert results == [(True, ['/songs/已解码推荐.mp3'])]


def test_skip_after_claim_before_play_preserves_next_song(audio, monkeypatch):
    first, second = song("跳过"), song("保留")
    Audio.song_queue = [first, second]
    original = audio._play_song
    class EndLoop(BaseException):
        pass
    def play(item):
        audio.skip_song(fade_ms=0)
        original(item)
        raise EndLoop
    monkeypatch.setattr(audio, "_play_song", play)
    with pytest.raises(EndLoop):
        audio._song_loop()
    assert Audio.mixer_song.played == []
    assert Audio.song_queue == [second]
    assert Audio.song_current is None


@pytest.mark.parametrize("operation", ["skip_song", "stop_songs"])
def test_cancel_while_song_ends_does_not_schedule_a_resume(audio, monkeypatch, operation):
    cfg = audio.config.config["choose_song"]
    cfg.update(max_play_seconds=1, resume_after_cut=True, resume_max_times=2)
    Audio.mixer_song.busy = True
    times = iter([0, 2])
    monkeypatch.setattr("utils.audio.time.monotonic", lambda: next(times, 2))
    monkeypatch.setattr("utils.audio.time.sleep", lambda value: None)
    original_fade = Audio.mixer_song.fadeout
    def fade(ms):
        original_fade(ms)
        getattr(audio, operation)(fade_ms=0)
    Audio.mixer_song.fadeout = fade
    resumed = []
    monkeypatch.setattr(audio, "_schedule_song_resume", lambda *args: resumed.append(args))
    audio._play_song(song("限时退出中"))
    assert resumed == []


def test_clear_cancels_background_resume_after_export(audio, monkeypatch, tmp_path):
    workers = []
    monkeypatch.setattr("utils.audio.threading.Thread", lambda **kwargs: SimpleNamespace(
        start=lambda: workers.append(kwargs["target"])))
    class Segment:
        def __getitem__(self, key):
            return self
        def __len__(self):
            return 10000
        def export(self, path, **kwargs):
            from pathlib import Path
            Path(path).write_bytes(b"mock export")
            audio.stop_songs(fade_ms=0)
    monkeypatch.setattr("utils.audio.AudioSegment.from_file", lambda path: Segment())
    audio._schedule_song_resume("source.mp3", 2, song("被取消"))
    workers[0]()
    assert Audio.voice_tmp_path_queue == []
    assert list((tmp_path / "song_resume").glob("*.mp3")) == []


def test_song_title_and_volume_do_not_change_speech_settings(audio, monkeypatch):
    cfg = audio.config.config["choose_song"]
    cfg.update(volume=0.4, duck_ratio=0.25, show_title=True)
    busy = iter([True] * 6 + [False])
    Audio.mixer_song.get_busy = lambda: next(busy)
    monkeypatch.setattr(Audio, "speech_active", lambda: True)
    monkeypatch.setattr("utils.audio.time.sleep", lambda value: None)
    captions = []
    monkeypatch.setattr(audio, "_send_song_caption", lambda text, *_: captions.append(text))
    audio._play_song(song("cache_12345", song_title="原曲名 - 歌手"))
    assert captions == ["♪ 原曲名 - 歌手"]
    assert Audio.mixer_song.volumes[0] == 0.4
    assert Audio.mixer_song.volume_at_play == 0.4
    assert Audio.mixer_song.volumes[-1] == pytest.approx(0.4 * 0.25)
    assert max(Audio.mixer_song.volumes) == 0.4
    assert Audio.mixer_normal.volumes == []


@pytest.mark.parametrize('origin', ['request', 'recommendation', None])
def test_background_song_keeps_existing_speech_caption_and_legacy_song_still_displays(audio, monkeypatch, origin):
    audio.config.config['choose_song'].update(show_title=True, show_lyrics=True)
    audio.config.config['web_captions_printer'] = {'enable': True}
    caption = {'text': '小鲸鱼正在回复观众', 'speaker': 'pet'}
    lyric_workers = []
    monkeypatch.setattr(Audio, 'speech_active', lambda: False)
    monkeypatch.setattr(audio, '_publish_caption', lambda text, message=None, generation=None:
        caption.update(text=text, speaker=(message or {}).get('speaker', 'main')))
    monkeypatch.setattr('utils.audio.threading.Thread', lambda **fields: SimpleNamespace(
        start=lambda: lyric_workers.append(fields['target'])))
    item = song('背景歌曲', **({'song_origin': origin} if origin is not None else {}))
    audio._play_song(item)
    assert Audio.mixer_song.played == ['/songs/背景歌曲.mp3']
    if origin is None:
        assert caption == {'text': '♪ 背景歌曲', 'speaker': 'main'}
        assert lyric_workers == [audio._run_lyric_display]
    else:
        assert caption == {'text': '小鲸鱼正在回复观众', 'speaker': 'pet'}
        assert lyric_workers == []


@pytest.mark.parametrize('origin', [None, 'request', 'recommendation'])
def test_skipping_another_song_keeps_a_previous_songs_background_resume(audio, monkeypatch, origin):
    workers = []
    monkeypatch.setattr("utils.audio.threading.Thread", lambda **kwargs: SimpleNamespace(
        start=lambda: workers.append(kwargs["target"])))
    class Segment:
        def __getitem__(self, key):
            return self
        def __len__(self):
            return 10000
        def export(self, path, **kwargs):
            from pathlib import Path
            Path(path).write_bytes(b"mock export")
    monkeypatch.setattr("utils.audio.AudioSegment.from_file", lambda path: Segment())
    previous = song("之前限时切走的歌", song_title="应当保留", _song_queue_epoch=0, _song_stop_epoch=0,
                    **({'song_origin': origin} if origin is not None else {}))
    audio._schedule_song_resume("source.mp3", 2, previous)
    Audio.song_current = song("现在要跳过的另一首")
    audio.skip_song(fade_ms=0)
    workers[0]()
    assert audio.song_status()["queued_titles"] == ["应当保留"]
    resumed = Audio.voice_tmp_path_queue[0]
    assert ('song_origin' in resumed) is (origin is not None)
    assert resumed.get('song_origin') == origin
    assert audio._song_captions_enabled(resumed) is (origin is None)
    assert audio.song_status()['queued_requests'] == (0 if origin == 'recommendation' else 1)
    audio.prioritize_requested_song()
    assert audio.song_status()['queued_titles'] == ([] if origin == 'recommendation' else ['应当保留'])
