#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 maplebirchleaf
"""Owned gamescope helpers: authenticate its Xwayland, or keep its primary child alive."""
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time


def private(path, directory=False):
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise RuntimeError('隔离文件权限无效。')


def metadata(root, name, **fields):
    start = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
    value = {'pid': os.getpid(), 'start': start, 'nonce': os.environ['DFY_GAMESCOPE_NONCE'], **fields}
    temporary = root / f'.{name}.{secrets.token_hex(8)}.tmp'
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream)
        # Publish a complete inode atomically; an existing target is never replaced.
        os.link(temporary, root / name, follow_symlinks=False)
    finally:
        temporary.unlink()


def xwayland(root, arguments):
    display = [item for item in arguments if re.fullmatch(r':\d+', item)]
    if len(display) != 1 or '-auth' in arguments:
        raise RuntimeError('不接管未知Xwayland显示或认证配置。')
    authority = root / 'authority'
    private(authority)
    subprocess.run(['/usr/bin/xauth', '-q', '-f', str(authority)],
                   input=f'add {display[0]} . {secrets.token_hex(16)}\n'.encode(),
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
    metadata(root, 'xwayland.json', display=display[0])
    # exec preserves wlroots' listenfd/displayfd descriptors; neither cookie nor argv is logged.
    extra = [] if '-nolisten' in arguments else ['-nolisten', 'tcp']
    os.execv('/usr/bin/Xwayland', ['/usr/bin/Xwayland', *arguments, '-auth', str(authority), *extra])



def focus(config_file, target):
    """Read only XGetInputFocus/XQueryTree; never activate or inject into any display."""
    private(config_file)
    config = json.loads(config_file.read_text())
    root = Path(config['state_dir'])
    private(root, directory=True)
    private(root / 'authority')
    if (config.get('app_id') != 4348910 or config.get('mode') != 'gamescope'
            or not re.fullmatch(r':\d+', config.get('display', ''))
            or config_file.parent != root or config.get('authority') != str(root / 'authority')
            or os.environ.get('DISPLAY') != config['display']
            or os.environ.get('XAUTHORITY') != config['authority']
            or os.environ.get('WAYLAND_DISPLAY') or os.environ.get('WAYLAND_SOCKET')):
        raise RuntimeError('只允许核验已认证的隔离X11焦点。')
    for role in ('compositor', 'xwayland'):
        pid = config[role + '_pid']
        process = Path(f'/proc/{pid}')
        fields = (process / 'stat').read_text().rsplit(')', 1)[1].split()
        if process.stat().st_uid != os.getuid() or fields[0] in ('Z', 'X') or fields[19] != config[role + '_start']:
            raise RuntimeError('焦点所属显示进程已变更。')
    if not re.fullmatch(r'[1-9]\d*', target):
        raise RuntimeError('无效的隔离窗口。')
    import ctypes
    import ctypes.util
    x = ctypes.CDLL(ctypes.util.find_library('X11'))
    pointer, window = ctypes.c_void_p, ctypes.c_ulong
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XOpenDisplay.restype = pointer
    x.XGetInputFocus.argtypes = [pointer, ctypes.POINTER(window), ctypes.POINTER(ctypes.c_int)]
    x.XQueryTree.argtypes = [pointer, window, ctypes.POINTER(window), ctypes.POINTER(window), ctypes.POINTER(ctypes.POINTER(window)), ctypes.POINTER(ctypes.c_uint)]
    x.XFree.argtypes = [pointer]
    x.XCloseDisplay.argtypes = [pointer]
    display = x.XOpenDisplay(config['display'].encode())
    if not display:
        raise RuntimeError('隔离显示认证被拒。')
    matched = False
    try:
        current, revert = window(), ctypes.c_int()
        x.XGetInputFocus(display, ctypes.byref(current), ctypes.byref(revert))
        for _ in range(32):
            if current.value == int(target):
                matched = True
                break
            if current.value <= 1:
                break
            tree_root, parent, children, count = window(), window(), ctypes.POINTER(window)(), ctypes.c_uint()
            okay = x.XQueryTree(display, current, ctypes.byref(tree_root), ctypes.byref(parent), ctypes.byref(children), ctypes.byref(count))
            if children:
                x.XFree(children)
            if not okay or current.value == tree_root.value or parent.value == current.value:
                break
            current = parent
    finally:
        x.XCloseDisplay(display)
    print(json.dumps({'focused': matched}))


def main(arguments):
    if len(arguments) == 3 and arguments[0] == 'focus':
        focus(Path(arguments[2]), arguments[1])
        return
    root = Path(os.environ['DFY_GAMESCOPE_STATE'])
    if not root.is_absolute() or root.is_symlink():
        raise RuntimeError('隔离状态目录无效。')
    private(root, directory=True)
    if arguments == ['bootstrap']:
        metadata(root, 'bootstrap.json', display=os.environ.get('DISPLAY'), authority=os.environ.get('XAUTHORITY'))
        while True:
            time.sleep(1)
    else:
        xwayland(root, arguments)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # No command arguments, environment, or xauth cookie are included.
        sys.stderr.write(f'gamescope helper failed: {type(error).__name__}\n')
        raise SystemExit(1)
