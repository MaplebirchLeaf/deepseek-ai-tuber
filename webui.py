"""Compatibility entry point; implementation lives in src/."""
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)
runpy.run_path(str(ROOT / "src/webui.py"), run_name="__main__")
