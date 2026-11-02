#!/usr/bin/env python3
# Part of deepseek-ai-tuber; see ../../LICENSE (GPL-3.0).
"""Print the current scene's unique fixed OBS loopback source UUID; local read only."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

if __package__:
    from .client import UDP
else:
    from client import UDP

MAX_STORE_BYTES = 2 * 1024 * 1024
_UUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z')


class SourceDiscoveryError(ValueError):
    """Only fixed codes, never paths or source contents."""


def _read_store(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise SourceDiscoveryError('source_store_unsafe')
    directory = fd = None
    try:
        directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=directory)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid():
            raise SourceDiscoveryError('source_store_unsafe')
        if before.st_size > MAX_STORE_BYTES:
            raise SourceDiscoveryError('source_store_too_large')
        chunks = bytearray()
        while len(chunks) <= MAX_STORE_BYTES:
            chunk = os.read(fd, min(65536, MAX_STORE_BYTES + 1 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > MAX_STORE_BYTES:
            raise SourceDiscoveryError('source_store_too_large')
        after = os.fstat(fd)
        if before.st_size != len(chunks) or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise SourceDiscoveryError('source_store_changed')
        return chunks
    except (OSError, ValueError) as error:
        if isinstance(error, SourceDiscoveryError):
            raise
        raise SourceDiscoveryError('source_store_unavailable') from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise SourceDiscoveryError('source_store_invalid')
        value[key] = item
    return value


def _invalid_constant(_value):
    raise SourceDiscoveryError('source_store_invalid')


def discover_source(store):
    """Return an exact source ID, not a nickname, account ID, or cached previous ID."""
    raw = _read_store(store)
    try:
        data = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise SourceDiscoveryError('source_store_invalid') from None
    root = data.get('sourceStore') if isinstance(data, dict) else None
    if not isinstance(root, dict):
        raise SourceDiscoveryError('source_store_invalid')
    scene, scenes = root.get('currentScene'), root.get('sceneSource')
    if not isinstance(scene, str) or not scene or not isinstance(scenes, dict):
        raise SourceDiscoveryError('source_scene_invalid')
    current = scenes.get(scene)
    if not isinstance(current, dict) or not isinstance(current.get('data'), dict):
        raise SourceDiscoveryError('source_scene_invalid')
    order = current.get('order')
    if not isinstance(order, list) or not all(isinstance(item, str) for item in order):
        raise SourceDiscoveryError('source_scene_invalid')
    matches = []
    for identifier, item in current['data'].items():
        if not isinstance(item, dict) or item.get('type') != 'onlineMedia':
            continue
        payload = item.get('payload')
        if not isinstance(payload, dict) or payload.get('url') != UDP:
            continue
        if (type(item.get('viewIndex')) is not int or item['viewIndex'] != 0
                or item.get('secondSource') is not False or order.count(identifier) != 1
                or not _UUID.fullmatch(identifier) or uuid.UUID(identifier).int == 0):
            raise SourceDiscoveryError('loopback_source_invalid')
        matches.append(identifier)
    if len(matches) != 1:
        raise SourceDiscoveryError('loopback_source_missing' if not matches else 'loopback_source_ambiguous')
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, required=True, help='Absolute WBStore/sourceStore.json path.')
    options = parser.parse_args()
    try:
        identifier = discover_source(options.store)
    except SourceDiscoveryError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(identifier)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
