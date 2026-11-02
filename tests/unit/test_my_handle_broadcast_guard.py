"""Exercise real handler entry points with no providers, timers or playback."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from utils.broadcast_guard import BroadcastGuard
from utils.my_handle import My_handle

SENTINEL = '测试专用私人事实甲乙'


@pytest.fixture
def protected(configure, monkeypatch):
    handle = configure({'content_safety': {'private_terms': [SENTINEL]},
        'visual_body': 'live2d', 'assistant_anchor': {'type': []}})
    handle.broadcast_guard = BroadcastGuard({'private_terms': [SENTINEL]})
    calls = Mock()
    monkeypatch.setattr(My_handle, 'audio', SimpleNamespace(audio_synthesis=calls))
    monkeypatch.setattr(My_handle.common, 'send_request', calls)
    handle.db = SimpleNamespace(execute=calls)
    return handle, calls


@pytest.mark.parametrize('method', ['comment_handle', 'reread_handle', 'gift_handle',
    'entrance_handle', 'follow_handle', 'schedule_handle', 'idle_time_task_handle'])
def test_rejected_event_has_no_output_or_database_side_effect(protected, method):
    handle, calls = protected
    assert getattr(handle, method)({'username': '观众', 'content': SENTINEL}) is None
    calls.assert_not_called()


def test_audio_entry_and_default_unfiltered_reread_cannot_bypass(protected):
    handle, calls = protected
    message = {'type': 'reread', 'username': '观众', 'content': SENTINEL}
    assert handle.audio_synthesis_handle(message) is False
    handle.reread_handle(message, filter=False)
    calls.assert_not_called()


def test_rejected_input_never_creates_a_timer_or_runtime_ticket(protected):
    handle, _ = protected
    runtime = Mock()
    handle.runtime_control = runtime
    assert handle.process_data({'username': '观众', 'content': SENTINEL}, 'comment') is False
    runtime.assert_not_called()
    runtime.admit.assert_not_called()
    assert handle.timers == {}


def test_rejected_reply_never_reaches_webui_or_exchange_storage(protected):
    handle, calls = protected
    data = {'username': '观众', 'content': '你好'}
    assert handle.webui_show_chat_log_callback('chatgpt', data, SENTINEL) is False
    assert handle.write_to_comment_log(SENTINEL, data) is False
    calls.assert_not_called()


def test_gift_name_and_original_alias_are_also_checked(protected):
    handle, calls = protected
    handle.gift_handle({'username': '观众', 'gift_name': SENTINEL})
    assert not handle._broadcast_data_ok({'content': '你好', 'ori_content': SENTINEL})
    calls.assert_not_called()


def test_stage_interaction_never_forwards_private_viewer_or_gift(protected):
    handle, calls = protected
    assert handle.stage_interaction('gift', {'username': '观众', 'gift_name': SENTINEL}) is False
    calls.assert_not_called()


def test_final_stage_and_caption_http_boundaries_refuse_private_text(monkeypatch):
    import asyncio
    from utils.common import Common
    import utils.common as module
    sender = Mock()
    monkeypatch.setattr(module.requests, 'get', sender)
    common = Common()
    common.broadcast_guard = BroadcastGuard({'private_terms': [SENTINEL]})
    assert common.notify_stage('http://127.0.0.1:5500', '/interaction', {'text': SENTINEL}) is False
    assert asyncio.run(common.send_to_web_captions_printer('http://127.0.0.1:5500',
        {'content': SENTINEL})) is False
    sender.assert_not_called()


def test_song_filename_remains_internal_but_title_still_cannot_bypass(protected):
    handle, calls = protected
    song = {'type': 'song', 'username': '观众',
            'content': '/home/fake_operator/music/公开歌曲.mp3', 'song_title': '公开歌曲'}
    handle.audio_synthesis_handle(song)
    calls.assert_called_once_with(song)
    calls.reset_mock()
    assert handle.audio_synthesis_handle({**song, 'song_title': SENTINEL}) is False
    calls.assert_not_called()


def test_welcome_is_checked_before_templates_and_forwarding(protected):
    handle, calls = protected
    assert handle._deliver_entrance('观众', SENTINEL) is None
    calls.assert_not_called()


def test_public_forwarder_uses_custom_private_rules(protected, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    import utils.my_handle as module
    handle, _ = protected
    sender = AsyncMock()
    monkeypatch.setattr(module, 'send_msg_to_live_comment_assistant', sender)
    assert asyncio.run(handle._safe_live_forward({}, SENTINEL)) is None
    sender.assert_not_called()
