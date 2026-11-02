"""Repository locations shared by the original modules."""
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "configs/default.json"


def stage_signal_dir():
    """Keep isolated rehearsals from writing the running broadcaster's signals."""
    value = os.environ.get('LUNA_STAGE_SIGNAL_DIR')
    if not value:
        return ROOT / 'out/songroom'
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        raise ValueError('LUNA_STAGE_SIGNAL_DIR 须为绝对路径。')
    return folder
