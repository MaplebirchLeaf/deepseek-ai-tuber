import json

import pytest

from tools import stream_audio as audio


@pytest.fixture
def sound_system(monkeypatch, tmp_path):
    monkeypatch.setattr(audio, 'STATE', tmp_path / 'audio-route.json')
    sinks = {60: {'node.name': 'alsa_output.speaker', 'media.class': 'Audio/Sink', 'device.api': 'alsa'}}
    state = {'default': 60, 'muted': {60: False}, 'commands': []}
    def command(*args):
        state['commands'].append(args)
        if args == ('pw-dump',):
            return json.dumps([{'id': number, 'info': {'props': props}} for number, props in sinks.items()])
        if args[:2] == ('wpctl', 'inspect'):
            return 'node.name = "' + sinks[state['default']]['node.name'] + '"'
        if args[:2] == ('wpctl', 'get-volume'):
            return 'Volume: 1.00' + (' [MUTED]' if state['muted'].get(int(args[2])) else '')
        if args[:2] == ('pw-cli', 'create-node'):
            sinks[83] = {'node.name': audio.SINK, 'media.class': 'Audio/Sink', 'factory.name': 'support.null-audio-sink'}
        elif args[:2] == ('wpctl', 'set-mute'):
            state['muted'][int(args[2])] = args[3] == '1'
        elif args[:2] == ('wpctl', 'set-default'):
            state['default'] = int(args[2])
        return ''
    monkeypatch.setattr(audio, 'run', command)
    return state, sinks


def test_quiet_capture_is_idempotent_and_never_unmutes_speakers(sound_system):
    state, _ = sound_system
    assert audio.enable()['physical_outputs_muted'] is True
    assert audio.enable()['default_sink'] == audio.SINK
    assert audio.settings()['previous_sink'] == 'alsa_output.speaker'
    assert sum(c[:2] == ('pw-cli', 'create-node') for c in state['commands']) == 1
    assert ('wpctl', 'set-mute', '60', '0') not in state['commands']


def test_restore_changes_route_but_keeps_speakers_muted(sound_system):
    state, _ = sound_system
    audio.enable()
    result = audio.restore()
    assert result['enabled'] is False
    assert result['default_sink'] == 'alsa_output.speaker'
    assert state['muted'][60] is True
    assert ('wpctl', 'set-mute', '60', '0') not in state['commands']


def test_reenable_remembers_newly_selected_output(sound_system):
    state, sinks = sound_system
    audio.enable()
    audio.restore()
    sinks[61] = {'node.name': 'alsa_output.headphones', 'media.class': 'Audio/Sink', 'device.api': 'alsa'}
    state['default'] = 61
    state['muted'][61] = False
    audio.enable()
    assert audio.restore()['default_sink'] == 'alsa_output.headphones'
    assert state['muted'][61] is True


def test_physical_device_cannot_masquerade_as_stream_sink(sound_system):
    state, sinks = sound_system
    sinks[60]['node.name'] = audio.SINK
    with pytest.raises(RuntimeError, match='虚拟声卡未就绪'):
        audio.enable()
    assert state['muted'][60] is True
