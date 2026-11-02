"""Offline validation only: never starts Wine or calls the companion."""
from copy import deepcopy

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
