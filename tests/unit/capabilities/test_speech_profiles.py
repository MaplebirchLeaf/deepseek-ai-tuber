"""Actor-local voice options on the original trusted media builder, no network."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from capabilities import CapabilityRejected
from capabilities.live import MediaPorts, MockAudio
from fakes import FakeConfig


@pytest.fixture
def voice_ports(monkeypatch, tmp_path):
    from utils import audio, probably_stolen_backend, song_requests

    class Audio(MockAudio):
        def __init__(self, *_args, **_kwargs): super().__init__()

    config = FakeConfig({'audio_synthesis_type': 'fish_audio', 'filter': {},
        'fish_audio': {'reference_id': 'original-voice', 'speed': 1,
                       'streaming': True, 'latency': 'balanced'},
        'small_character': {'speech': {'provider': 'fish_audio', 'speed': 1.06}}})
    config.config_path = tmp_path/'unused.json'
    monkeypatch.setattr(audio, 'Audio', Audio)
    monkeypatch.setattr(song_requests, 'SongRequests', lambda *_: SimpleNamespace(
        start=lambda: None, close=lambda: None, control=lambda _: None))
    monkeypatch.setattr(probably_stolen_backend, 'ProbablyStolenBackend', lambda: object())
    ports = MediaPorts(config, provider=object(), root=tmp_path)
    yield ports, config
    ports.close()


@pytest.mark.parametrize('speed', [.5, 1, 1.06, 2])
def test_pet_fish_speed_is_actor_local_and_preserves_original_pcm_options(voice_ports, speed):
    ports, config = voice_ports
    config.config['small_character']['speech']['speed'] = speed
    before = deepcopy(config.config)
    pet = ports._build_speech('pet', '欢迎来坐坐。')
    main = ports._build_speech('main', '继续游戏。')
    assert pet['data'] == {**before['fish_audio'], 'speed': float(speed)}
    assert main['data'] == before['fish_audio']
    assert config.config == before
    assert pet['data'] is not main['data']


@pytest.mark.parametrize('speed', [True, False, None, '1.06', [], {}, 0, -.1, .49,
                                 2.01, float('nan'), float('inf'), -float('inf')])
def test_invalid_pet_fish_speed_fails_before_media_dispatch_without_affecting_main(voice_ports, speed):
    ports, config = voice_ports
    config.config['small_character']['speech']['speed'] = speed
    with pytest.raises(CapabilityRejected, match='^invalid_speech_speed$'):
        ports._build_speech('pet', '测试')
    assert ports.audio.messages == []
    assert ports._build_speech('main', '测试')['data']['speed'] == 1


def test_missing_pet_speed_inherits_main_voice_defaults(voice_ports):
    ports, config = voice_ports
    config.config['small_character']['speech'] = {'provider': 'fish_audio', 'reference_id': 'pet-voice'}
    assert ports._build_speech('pet', '测试')['data'] == {
        **config.config['fish_audio'], 'reference_id': 'pet-voice'}


def test_config_save_merge_can_clear_legacy_edge_voice_without_touching_main(voice_ports):
    from control_worker.config_service import merge_saved
    ports, config = voice_ports
    config.config['small_character']['speech'] = {'provider': 'edge-tts',
        'voice': 'zh-CN-XiaoyiNeural', 'reference_id': 'old-pet-ref', 'rate': '+8%'}
    main_before = deepcopy(config.config['fish_audio'])
    config.config = merge_saved(config.config, {'small_character': {'speech': {
        'provider': 'fish_audio', 'speed': 1.06, 'voice': '', 'reference_id': ''}}})
    assert ports._build_speech('pet', '测试')['data'] == {**main_before, 'speed': 1.06}
    assert ports._build_speech('main', '测试')['data'] == main_before
    assert config.config['small_character']['speech']['rate'] == '+8%'
