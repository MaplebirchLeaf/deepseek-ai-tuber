"""Read authored, versioned gameplay facts for the broadcaster, never Codex skills."""
import json
from pathlib import Path

from project_paths import ROOT


def probably_stolen_skill(path=None):
    try:
        source = Path(path) if path is not None else ROOT / 'configs/game_skills/probably-stolen.json'
        if source.stat().st_size > 32768:
            return None
        value = json.loads(source.read_text(encoding='utf-8'))
        lines = value.get('guidance')
        if (value.get('schema_version') != 1 or value.get('app_id') != 4348910
                or not isinstance(lines, list) or not 1 <= len(lines) <= 24
                or any(not isinstance(line, str) or not line.strip() or len(line) > 1000 for line in lines)
                or sum(map(len, lines)) > 6000):
            return None
        return {'version': str(value.get('game_version', ''))[:40], 'guidance': '\n'.join(lines)}
    except (OSError, ValueError, TypeError, AttributeError):
        return None
