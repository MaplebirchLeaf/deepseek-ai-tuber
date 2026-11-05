"""Inspect saved evidence and media offline; never calls a model or plays audio."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def media(path):
    value = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
        'format=duration:stream=codec_type,width,height,sample_rate,channels', '-of', 'json', str(path)], text=True))
    with path.open('rb') as source:
        hasher = hashlib.sha256()
        for chunk in iter(lambda: source.read(128 * 1024), b''):
            hasher.update(chunk)
        digest = hasher.hexdigest()
    return {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest, **value}


def inspect():
    receipt_path = ROOT / '.local/music-agent-real/2026-11-01-first.json'
    receipt = json.loads(receipt_path.read_text())
    recording = Path(receipt['recording']['outputPath']).resolve()
    if not recording.is_relative_to((ROOT / '.local/obs/recordings').resolve()):
        raise ValueError('收据录像不在本项目录制目录。')
    calls = receipt['model_calls']
    result = {'model_verification': {'receipt': str(receipt_path), 'model': receipt['model'],
        'requests_started': len(calls), 'budget': receipt['budget'], 'automatic_retries': receipt['automatic_retries'],
        'native_tools': [name for row in calls for name in row.get('tool_names', [])],
        'both_tools_executed': receipt['both_tools_executed'],
        'speech_active_after_tools': receipt['speech_active_after_tools'],
        'obs_audio_peak': receipt['obs_audio_peak'], 'stream_active': receipt['stream_active']},
        'recording': media(recording),
        'voice_auditions': [media(ROOT / 'out/voice-auditions' / (role + '.mp3')) for role in ('dafeiyu', 'xiaofeiyu')],
        'directories': {name: str(path) for name, path in {
            'recordings': ROOT / '.local/obs/recordings', 'generated_speech': ROOT / 'out',
            'music_cache': Path.home() / '.local/share/dafeiyu/music',
            'model_receipts': ROOT / '.local/music-agent-real', 'previous_music_test': ROOT / '.local/music-test'}.items()}}
    runtime_path = ROOT / '.local/runtime-control/verification.json'
    if runtime_path.is_file():
        runtime = json.loads(runtime_path.read_text())
        runtime_recording = Path(runtime['recording']['outputPath']).resolve()
        if not runtime_recording.is_relative_to((ROOT / '.local/obs/recordings').resolve()):
            raise ValueError('运行控制录像不在本项目录制目录。')
        result['runtime_verification'] = {'receipt': str(runtime_path), 'passed': runtime.get('passed', False),
            'model_requests': runtime['model_requests'], 'tts_network_requests': runtime['tts_network_requests'],
            'recording': media(runtime_recording), 'stream_active': runtime['stream_active']}
        levels = ROOT / '.local/runtime-control/recorded-levels.json'
        if levels.is_file():
            result['runtime_verification']['recorded_levels'] = json.loads(levels.read_text())
    state = Path.home() / '.local/state/dafeiyu/launch-real'
    for name, filename in [('launch_dialogue', 'authorized-six.json'), ('fish_synthesis', 'authorized-one-fish.json')]:
        path = state / filename
        if path.is_file():
            value = json.loads(path.read_text())
            fields = ('phase', 'budget', 'automatic_retries', 'passed', 'model_attempts',
                      'checks', 'attempts', 'model', 'reference_id', 'sha256')
            result[name] = {'receipt': str(path), **{key: value[key] for key in fields if key in value}}
            if name == 'fish_synthesis' and value.get('retained_audio'):
                audio = Path(value['retained_audio']).resolve()
                if not audio.is_relative_to((ROOT / 'out').resolve()):
                    raise ValueError('Fish 试听不在本项目输出目录。')
                result[name]['audio'] = media(audio)
    soak_path = ROOT / '.local/launch-soak/result.json'
    if soak_path.is_file():
        soak = json.loads(soak_path.read_text())
        fields = ('passed', 'elapsed_seconds', 'replays', 'error', 'driver_llm_requests',
                  'driver_tts_requests', 'max_mouth_peak', 'obs_audio_peak')
        result['launch_soak'] = {'receipt': str(soak_path),
            **{key: soak[key] for key in fields if key in soak}}
        if soak.get('recording', {}).get('outputPath'):
            video = Path(soak['recording']['outputPath']).resolve()
            if not video.is_relative_to((ROOT / '.local/obs/recordings').resolve()):
                raise ValueError('连续运行录像不在本项目录制目录。')
            result['launch_soak']['recording'] = media(video)
    reply_path = ROOT / '.local/launch-soak/fish-reply.json'
    if reply_path.is_file():
        reply = json.loads(reply_path.read_text())
        fields = ('passed', 'new_model_requests', 'new_tts_requests', 'first_mouth_seconds',
                  'exact_caption_seconds', 'max_mouth_peak', 'obs_audio_peak', 'stream_active')
        result['fish_reply_replay'] = {'receipt': str(reply_path),
            **{key: reply[key] for key in fields if key in reply}}
        video = Path(reply['recording']['outputPath']).resolve()
        if not video.is_relative_to((ROOT / '.local/obs/recordings').resolve()):
            raise ValueError('Fish 回复录像不在本项目录制目录。')
        result['fish_reply_replay']['recording'] = media(video)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--save', action='store_true', help='另外把报告保存为 .local/evidence/index.json')
    args = parser.parse_args()
    result = inspect()
    if args.save:
        path = ROOT / '.local/evidence/index.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))
