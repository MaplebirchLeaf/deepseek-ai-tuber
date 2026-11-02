import pytest
from utils.local_replay import replay_message

class Config:
    def get(self, *keys):
        return {'audio_synthesis_type': 'edge-tts', 'edge-tts': {}, 'filter': {}}.get(keys[0])


def test_replay_uses_existing_audio_without_tts(tmp_path):
    out = tmp_path / 'out'; out.mkdir(); audio = out / 'reply.wav'; audio.write_bytes(b'wave')
    message = replay_message(Config(), {'file_path': str(audio), 'content': '你好'}, root=tmp_path)
    assert message['type'] == 'local_qa_audio'
    assert message['file_path'] == str(audio)
    assert message['content'] == '你好'


def test_replay_rejects_private_paths_and_symlinks(tmp_path):
    out = tmp_path / 'out'; out.mkdir(); private = tmp_path / 'key.wav'; private.write_bytes(b'private')
    (out / 'link.wav').symlink_to(private)
    for path in [private, out / 'link.wav']:
        with pytest.raises(ValueError):
            replay_message(Config(), {'file_path': str(path), 'content': 'test'}, root=tmp_path)


def test_replay_routes_pet_and_rejects_unknown_speaker(tmp_path):
    out = tmp_path / 'out'; out.mkdir()
    audio = out / 'reply.wav'; audio.write_bytes(b'wave')
    data = {'file_path': str(audio), 'content': '小肥鱼回应', 'speaker': 'pet'}
    assert replay_message(Config(), data, root=tmp_path)['speaker'] == 'pet'
    with pytest.raises(ValueError):
        replay_message(Config(), {**data, 'speaker': 'both'}, root=tmp_path)
