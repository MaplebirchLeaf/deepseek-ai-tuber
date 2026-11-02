"""Atomic JSON saves with an exclusive, private copy of the previous version."""
import json
import os
from pathlib import Path
import tempfile
import uuid


def write_config(path, data):
    path = Path(path)
    content = json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')
    backup = None
    if path.exists():
        folder = path.parent / 'backups'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup = folder / f'{path.stem}-{uuid.uuid4().hex}.json'
        with os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as out:
            out.write(path.read_bytes())
            out.flush()
            os.fsync(out.fileno())
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return backup
