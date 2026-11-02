"""Offline validation only: never starts Wine or calls the companion."""
from copy import deepcopy
import json

import pytest

from tools.companion_local import client


def reload_request():
    return {'method': 'updateSource', 'args': [
        'onlineMedia', '5eca679b-ec78-462a-9186-17d2fa119c90',
        {'url': client.UDP, 'hardwareDecode': False, 'bufferSize': 2,
         'timeout': 10, 'activeRestartPlay': False, 'playEndNoDisplay': False,
         'linearAlpha': False, 'ffmpegOptions': '', 'colorRange': 3},
    ]}


def test_fixed_loopback_source_reload_is_accepted_without_changing_the_request():
    request = reload_request()
    before = deepcopy(request)
    assert client.validate(request) == ('updateSource', request['args'])
    assert request == before


def test_existing_fixed_source_creation_remains_valid():
    request = {'method': 'addSource', 'args': [{
        'name': '主播画面与声音', 'type': 'onlineMedia', 'viewIndex': 0,
        'secondSource': False, 'liveScene': '', 'payload': reload_request()['args'][2],
    }]}
    assert client.validate(request) == ('addSource', request['args'])


@pytest.mark.parametrize('change', ['external_url', 'extra_field', 'wrong_type',
                                    'invalid_id', 'numeric_toggle', 'float_buffer'])
def test_source_reload_rejects_any_expansion_of_the_fixed_preset(change):
    request = reload_request()
    if change == 'external_url':
        request['args'][2]['url'] = 'https://example.test/live'
    elif change == 'extra_field':
        request['args'][2]['headers'] = {}
    elif change == 'wrong_type':
        request['args'][0] = 'window'
    elif change == 'invalid_id':
        request['args'][1] = 'not-a-source-uuid'
    elif change == 'numeric_toggle':
        request['args'][2]['hardwareDecode'] = 0
    else:
        request['args'][2]['bufferSize'] = 2.0
    with pytest.raises(ValueError):
        client.validate(request)


def test_public_stream_operations_remain_rejected():
    for method in ('startStream', 'startTransmitStream', 'setSourceData', 'restartSource'):
        with pytest.raises(ValueError):
            client.validate({'method': method, 'args': []})


SOURCE_ID = '5eca679b-ec78-462a-9186-17d2fa119c90'


def test_audio_read_and_output_only_patch_preserve_the_request():
    for request in (
        {'method': 'getAudioData', 'args': [SOURCE_ID]},
        {'method': 'updateSourceAudio', 'args': [SOURCE_ID, {'monitorType': 1}, True]},
    ):
        before = deepcopy(request)
        assert client.validate(request) == (request['method'], request['args'])
        assert request == before


@pytest.mark.parametrize('args', [
    [SOURCE_ID, {'monitorType': 0}, True],
    [SOURCE_ID, {'monitorType': 2}, True],
    [SOURCE_ID, {'monitorType': 3}, True],
    [SOURCE_ID, {'monitorType': True}, True],
    [SOURCE_ID, {'monitorType': 1.0}, True],
    [SOURCE_ID, {'monitorType': 1, 'syncOffset': 3000}, True],
    [SOURCE_ID, {'monitorType': 1, 'outputDeviceId': 'device'}, True],
    [SOURCE_ID, {'monitorType': 1}, False],
    [SOURCE_ID, {'monitorType': 1}, 1],
    [SOURCE_ID, {'monitorType': 1}, True, False],
    ['not-a-source-uuid', {'monitorType': 1}, True],
])
def test_audio_route_patch_cannot_expand_fields_or_target_non_sources(args):
    with pytest.raises(ValueError):
        client.validate({'method': 'updateSourceAudio', 'args': args})


@pytest.mark.parametrize('args', [[], ['bad'], [SOURCE_ID, True]])
def test_audio_read_requires_exactly_one_source_uuid(args):
    with pytest.raises(ValueError):
        client.validate({'method': 'getAudioData', 'args': args})


def test_audio_readback_projects_only_public_scalar_properties():
    setting = {'volume': 1, 'balancing': 0.5, 'monitorType': 1,
               'syncOffset': 0, 'isDownmixMono': False}
    raw = {**setting, 'setting': {**setting, 'renderId': 'private-device'},
           'outputDeviceId': 'private-device', 'unknown': 'do-not-return'}
    assert client.filtered('getAudioData', [SOURCE_ID], raw) == {
        **setting, 'setting': setting,
    }
    assert client.filtered('getAudioData', [SOURCE_ID], None) is None


@pytest.mark.parametrize('raw', [
    'unexpected raw reply', {'monitorType': 'private-device'},
    {'setting': {'volume': float('nan')}}, {'isDownmixMono': 'false'},
])
def test_audio_readback_rejects_non_scalar_or_non_finite_values(raw):
    with pytest.raises(ValueError):
        client.filtered('getAudioData', [SOURCE_ID], raw)


@pytest.mark.parametrize('offset', [0, 390, 900])
def test_source_audio_delay_accepts_integer_milliseconds_with_rollback(offset):
    request = {'method': 'updateSourceAudio',
               'args': [SOURCE_ID, {'syncOffset': offset}, True]}
    before = deepcopy(request)
    assert client.validate(request) == ('updateSourceAudio', request['args'])
    assert request == before


@pytest.mark.parametrize('patch', [
    {'syncOffset': -1}, {'syncOffset': 901},
    {'syncOffset': False}, {'syncOffset': True}, {'syncOffset': 390.0},
    {'syncOffset': '390'}, {'syncOffset': None},
    {'syncOffset': 390, 'monitorType': 1},
    {'syncOffset': 390, 'volume': 1},
    {'syncOffset': 390, 'outputDeviceId': 'device'},
])
def test_source_audio_delay_cannot_expand_the_finite_patch(patch):
    with pytest.raises(ValueError):
        client.validate({'method': 'updateSourceAudio', 'args': [SOURCE_ID, patch, True]})


def tuning_request(resolution=None):
    resolution = [1920, 1080] if resolution is None else resolution
    settings = {'resolution': resolution, 'fps': 30}
    return {'method': 'updateSettings', 'args': [{
        **settings, 'smartRecommendTuningPatchJson': json.dumps(settings),
    }]}


@pytest.mark.parametrize('resolution', [[1920, 1080], [1080, 1920]])
def test_manual_1080p_tuning_override_requires_matching_outer_settings(resolution):
    request = tuning_request(resolution)
    before = deepcopy(request)
    assert client.validate(request) == ('updateSettings', request['args'])
    assert request == before


@pytest.mark.parametrize('serialized', [
    None, True, 30, {'resolution': [1920, 1080], 'fps': 30},
    '', 'not json', 'null', '[]', '"settings"',
    '{"resolution":[1920,1080]}', '{"fps":30}',
    '{"resolution":[1280,720],"fps":30}',
    '{"resolution":[1080,1920],"fps":30}',
    '{"resolution":[1920.0,1080],"fps":30}',
    '{"resolution":[true,1080],"fps":30}',
    '{"resolution":[1920,1080,1],"fps":30}',
    '{"resolution":[1920,1080],"fps":60}',
    '{"resolution":[1920,1080],"fps":30.0}',
    '{"resolution":[1920,1080],"fps":"30"}',
    '{"resolution":[1920,1080],"fps":true}',
    '{"resolution":[1920,1080],"fps":NaN}',
    '{"resolution":[1920,1080],"fps":30,"level":0}',
    '{"resolution":[1920,1080],"fps":30,"bitrate":9000}',
    '{"resolution":[1280,720],"resolution":[1920,1080],"fps":30}',
    '{"resolution":[1920,1080],"fps":60,"fps":30}',
])
def test_manual_tuning_json_cannot_expand_fields_types_or_mismatch_the_patch(serialized):
    request = tuning_request()
    request['args'][0]['smartRecommendTuningPatchJson'] = serialized
    with pytest.raises(ValueError):
        client.validate(request)


@pytest.mark.parametrize('change', [
    'missing_resolution', 'missing_fps', 'bad_resolution', 'bad_fps', 'extra_level',
])
def test_manual_tuning_override_cannot_omit_or_expand_outer_settings(change):
    request = tuning_request()
    settings = request['args'][0]
    if change.startswith('missing_'):
        del settings[change.removeprefix('missing_')]
    elif change == 'bad_resolution':
        settings['resolution'] = [1280, 720]
    elif change == 'bad_fps':
        settings['fps'] = 60
    else:
        settings['level'] = 0
    with pytest.raises(ValueError):
        client.validate(request)
