"""Offline smoke checks for the Rust launcher, management bridge and media imports.

Uses only the tracked example configuration. Does not start a broadcaster,
open a provider, play audio, or read the operator's protected configuration.
"""
import ast
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))
MODULES = (
    'utils.config', 'utils.live2d_assets', 'utils.stage_settings',
    'utils.message', 'utils.chat_message', 'utils.process_records',
    'capabilities.executor', 'capabilities.audio_adapter',
    'control_worker.config_service', 'control_worker.storage_service',
    'control_worker.local_tools', 'control_worker.app',
    'utils.audio', 'utils.audio_handle.my_tts',
    'utils.audio_handle.audio_player', 'utils.audio_handle.playback_stream',
)


def main():
    # Imports may configure local logging. Keep that work in a disposable profile,
    # never the protected profile inherited from a running desktop session.
    with tempfile.TemporaryDirectory(prefix='deepseek-smoke-') as temporary:
        example = json.loads((ROOT / 'configs/default.json').read_text(encoding='utf-8'))
        assert isinstance(example.get('webui'), dict)
        assert isinstance(example.get('api_port'), int)
        example['runtime_storage'] = {'enabled': False}
        example['database'] = {'path': str(Path(temporary) / 'must-not-create.db')}
        profile = Path(temporary) / 'config.json'
        profile.write_text(json.dumps(example, ensure_ascii=False), encoding='utf-8')
        os.environ['LUNA_CONFIG_PATH'] = str(profile)
        os.environ['LUNA_LOG_PATH'] = str(Path(temporary) / 'logs')
        for name in MODULES:
            importlib.import_module(name)
        assert 'utils.my_handle' not in sys.modules, 'management/media imports loaded the retired brain'
        assert 'utils.gpt_model.chatgpt' not in sys.modules, 'management/media imports loaded a model adapter'
        assert not (Path(temporary) / 'must-not-create.db').exists(), 'smoke created an empty memory database'
        for path in (ROOT / 'main.py', ROOT / 'src/control_worker/__main__.py'):
            ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        assert (ROOT / 'tools/build_core.sh').is_file()
        assert (ROOT / 'ui/admin/index.html').is_file()
    print(json.dumps({'smoke': 'ok', 'provider_requests': 0, 'audio_played': False,
                      'modules': len(MODULES), 'services_started': 0}))


if __name__ == '__main__':
    main()
