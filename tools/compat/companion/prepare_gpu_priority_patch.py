#!/usr/bin/env python3
# Part of deepseek-ai-tuber; see ../../../LICENSE (GPL-3.0).
"""Prepare an explicitly gated Wine compatibility patch; never apply or restart."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

VERSION = '13.2.3'
BUILD = '13.2.3.536865543'
TARGET = 'resource/js/73124.bdf09aed.js'
EXPECTED_SHA256 = '7652274089ea7102cd2a0d8458e5506ce4d0da949e93b30f724d80cc002c0661'
FLAG = 'DFY_WINE_DISABLE_GPU_PRIORITY_PROBE'
_PREFIX = '(0,n.useEffect)((()=>{'
ANCHOR = _PREFIX + '(async()=>{const e=await ve.mediasdkPbWeb.call.msapi.GetGpuPriority({});'
GUARD = ('if(globalThis.process?.env?.DFY_WINE_DISABLE_GPU_PRIORITY_PROBE==="1")'
         '{globalThis.__DFY_GPU_PRIORITY_PROBE_STATUS__=Object.freeze('
         '{state:"unsupported",reason:"wine_compatibility_flag"});'
         'S.default.info("[compat]gpu_priority_v2 unsupported; skipped");return;}')


def _directory(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('unsafe_path')
    descriptor = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _read(path, limit):
    directory = _directory(path.parent)
    descriptor = None
    try:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                             dir_fd=directory)
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_size > limit):
            raise ValueError('unsafe_app_file')
        data = bytearray()
        while len(data) <= limit:
            chunk = os.read(descriptor, min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        after = os.fstat(descriptor)
        if (len(data) > limit or len(data) != before.st_size
                or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError('app_file_changed')
        return bytes(data)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(directory)


def patch_source(source):
    if source.count(ANCHOR) != 1 or '__DFY_GPU_PRIORITY_PROBE_STATUS__' in source:
        raise ValueError('patch_anchor_not_unique')
    return source.replace(ANCHOR, _PREFIX + GUARD + ANCHOR[len(_PREFIX):], 1)


def _write(directory, name, data):
    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, 'wb', closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(descriptor)
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError('review_requires_private_filesystem')
    finally:
        os.close(descriptor)


def prepare(app_root, output):
    """Write only a new private review directory; installation and environment stay untouched."""
    app_root, output = Path(app_root), Path(output)
    try:
        package = json.loads(_read(app_root / 'package.json', 65536))
        if not isinstance(package, dict) or package.get('version') != VERSION:
            raise ValueError('app_version_mismatch')
        original = _read(app_root / TARGET, 8 * 1024 * 1024)
        if hashlib.sha256(original).hexdigest() != EXPECTED_SHA256:
            raise ValueError('app_hash_mismatch')
        candidate = patch_source(original.decode('utf-8')).encode('utf-8')
        plan = {'prepared_only': True, 'app_not_modified': True, 'app_not_restarted': True,
                'environment_not_modified': True, 'platform_network_calls': 0,
                'target_version': BUILD, 'target': TARGET,
                'before_sha256': EXPECTED_SHA256,
                'after_sha256': hashlib.sha256(candidate).hexdigest(),
                'required_environment': {FLAG: '1'},
                'unsupported_status': {'state': 'unsupported', 'reason': 'wine_compatibility_flag'},
                'backup': 'original.js', 'candidate': 'candidate.js',
                'apply_gate': 'Review hashes and backup, stop companion normally, apply only if '
                              'current target hash still matches, then explicitly opt in through '
                              'the isolated launcher environment. This tool cannot apply or restart.',
                'validation_boundary': 'Synthetic JS tests do not prove cold-start recovery. '
                                       'Original UI has no dedicated probe-status label; the fixed '
                                       'status object and log report unsupported, never native success.'}
        parent = _directory(output.parent)
        directory = None
        try:
            os.mkdir(output.name, 0o700, dir_fd=parent)
            directory = os.open(output.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=parent)
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError('review_requires_private_filesystem')
            for name, data in [('original.js', original), ('candidate.js', candidate),
                               ('plan.json', (json.dumps(plan, indent=2) + '\n').encode())]:
                _write(directory, name, data)
        finally:
            if directory is not None:
                os.close(directory)
            os.close(parent)
        return plan
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('prepare_input_or_output_unavailable') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True,
                        help='A new absolute private review directory; parent must already exist.')
    options = parser.parse_args()
    try:
        plan = prepare(options.app_root, options.output)
    except ValueError as error:
        parser.exit(1, str(error) + '\n')
    print(json.dumps({'prepared_only': True, 'plan': str(options.output / 'plan.json'),
                      'after_sha256': plan['after_sha256']}))


if __name__ == '__main__':
    main()
