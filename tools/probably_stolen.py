#!/usr/bin/env python3
"""Probably Stolen doctor and bounded private controls; only run launches a game."""
# Copyright (C) 2026 maplebirchleaf. SPDX-License-Identifier: GPL-3.0-only
import argparse
import json
from pathlib import Path
import re
import shutil
import sys
import xml.etree.ElementTree as ET

APPID = 4348910
KEY_FILES = ('Probably Stolen.exe', 'UnityPlayer.dll',
             'Probably Stolen_Data/globalgamemanagers',
             'Probably Stolen_Data/Managed/Assembly-CSharp.dll')


def read_small(path, maximum=1024 * 1024):
    with path.open('rb') as source:
        data = source.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError('清单超过大小限制。')
    return data


def vdf(path):
    text = read_small(path).decode('utf-8-sig')
    tokens, end = [], 0
    for match in re.finditer(r'\s+|//[^\n]*|"(?:\\.|[^"\\])*"|[{}]', text):
        if match.start() != end:
            raise ValueError('Steam 清单格式损坏。')
        token, end = match.group(), match.end()
        if not token.isspace() and not token.startswith('//'):
            tokens.append(token)
    if end != len(text):
        raise ValueError('Steam 清单格式损坏。')
    index = 0

    def group(nested=False, depth=0):
        nonlocal index
        if depth > 16:
            raise ValueError('Steam 清单嵌套过深。')
        result = {}
        while index < len(tokens):
            key = tokens[index]
            index += 1
            if key == '}' and nested:
                return result
            if not key.startswith('"') or index >= len(tokens):
                break
            value = tokens[index]
            index += 1
            decode = lambda item: re.sub(r'\\(["\\])', r'\1', item[1:-1])
            key = decode(key)
            if key in result or (value != '{' and not value.startswith('"')):
                break
            result[key] = group(True, depth + 1) if value == '{' else decode(value)
        else:
            if not nested:
                return result
        raise ValueError('Steam 清单格式损坏。')

    return group()


def libraries(explicit=None, home=None):
    if explicit is not None:
        return [Path(explicit).expanduser().resolve()]
    home = Path(home or Path.home())
    roots = [home / '.local/share/Steam/steamapps', home / '.steam/steam/steamapps',
             home / '.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps']
    result = list(dict.fromkeys(path.resolve() for path in roots))
    for root in list(result):
        source = root / 'libraryfolders.vdf'
        if source.is_file():
            folders = vdf(source).get('libraryfolders', {})
            if not isinstance(folders, dict):
                raise ValueError('Steam 库清单损坏。')
            for item in folders.values():
                location = item.get('path') if isinstance(item, dict) else None
                if isinstance(location, str) and Path(location).is_absolute():
                    result.append((Path(location) / 'steamapps').resolve())
    return list(dict.fromkeys(result))


def mod_manifests(game):
    mods = game / 'Mods'
    if not mods.resolve().is_relative_to(game):
        raise ValueError('Mods 目录越出游戏目录。')
    entries = []
    for path in sorted(mods.glob('*/manifest.xml')):
        if not path.resolve().is_relative_to(mods.resolve()):
            continue
        item = {'path': str(path)}
        try:
            raw = read_small(path, 65536).decode('utf-8-sig')
            if '\x00' in raw or '<!DOCTYPE' in raw.upper() or '<!ENTITY' in raw.upper():
                raise ValueError('禁止 XML 实体。')
            root = ET.fromstring(raw)
            if root.tag != 'Manifest':
                raise ValueError('模组清单根节点无效。')
            for tag, field in [('ID', 'id'), ('Name', 'name'), ('Author', 'author'), ('ModVersion', 'mod_version')]:
                item[field] = (root.findtext(tag) or '')[:256]
            item['declared_game_versions'] = [(node.text or '')[:64] for node in root.findall('GameVersions/Version')][:32]
        except (OSError, ValueError, ET.ParseError):
            item['error'] = 'invalid_manifest'
        entries.append(item)
    return entries


def doctor(steamapps=None, *, home=None):
    roots = libraries(steamapps, home)
    for apps in roots:
        manifest = apps / f'appmanifest_{APPID}.acf'
        if not manifest.is_file():
            continue
        state = vdf(manifest).get('AppState')
        if not isinstance(state, dict) or state.get('appid') != str(APPID):
            raise ValueError('游戏清单损坏或 AppID 不匹配。')
        directory, build, flags = (state.get(key, '') for key in ('installdir', 'buildid', 'StateFlags'))
        if not all(isinstance(value, str) for value in (directory, build, flags)) or not build.isdecimal() or not flags.isdecimal():
            raise ValueError('游戏清单缺少有效构建或安装状态。')
        if not int(flags) & 4:
            raise ValueError('游戏未安装完成，请由用户在 Steam 核对。')
        if not directory or directory in ('.', '..') or any(char in directory for char in '/\\:'):
            raise ValueError('游戏安装目录无效或包含路径穿越。')
        game = (apps / 'common' / directory).resolve()
        if not game.is_relative_to(apps / 'common') or not game.is_relative_to(apps) or not game.is_dir():
            raise ValueError('游戏目录不存在或越出 Steam 库。')
        files = {name: (game / name).is_file() for name in KEY_FILES}
        mono = (game / 'MonoBleedingEdge').is_dir()
        ready = all(files.values()) and mono
        candidates = sorted({str(path.resolve()) for base in roots for path in (base / 'common').glob('Proton*')
                             if path.is_dir() and (path / 'proton').is_file()})
        dotnet = shutil.which('dotnet')
        return {'ok': True, 'appid': APPID, 'name': 'Probably Stolen', 'build': build,
                'gamepath': str(game), 'steamapps': str(apps), 'key_files': files,
                'mono_directory_exists': mono, 'windows_unity_mono': ready,
                'mod_manifests': mod_manifests(game), 'compatdata_exists': (apps / 'compatdata' / str(APPID)).is_dir(),
                'proton_candidates': candidates, 'proton_selection': 'not_checked',
                'dotnet': {'available': bool(dotnet), 'path': dotnet},
                'next_stage': 'waiting_for_first_launch' if ready else 'repair_installation',
                'runtime_validation': 'not_performed'}
    raise ValueError('Probably Stolen 未安装或未在所选 Steam 库找到清单。')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    check = commands.add_parser('doctor', help='只读核验安装，不启动任何服务')
    check.add_argument('--steamapps', type=Path, help='显式指定 Steam 库的 steamapps 目录')
    launch = commands.add_parser('run', help='由Steam启动选项调用，完整保留 -- 后的命令')
    launch.add_argument('--sdk-root', type=Path)
    launch.add_argument('--width', type=int, default=1280)
    launch.add_argument('--height', type=int, default=720)
    launch.add_argument('arguments', nargs=argparse.REMAINDER)
    for name in ('status', 'observe', 'move', 'click', 'drag', 'estop'):
        command = commands.add_parser(name)
        if name in ('move', 'click'):
            for coordinate in ('x', 'y'):
                command.add_argument(coordinate, type=int)
        if name == 'drag':
            for coordinate in ('fromX', 'fromY', 'toX', 'toY'):
                command.add_argument(coordinate, type=int)
            command.add_argument('--duration-ms', type=int, default=450)
        command.add_argument('--state-dir', type=Path)
    launch.add_argument('--state-dir', type=Path)
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or (argv[0].startswith('-') and argv[0] not in ('-h', '--help')):
        argv.insert(0, 'doctor')
    args = parser.parse_args(argv)
    try:
        if args.command == 'doctor':
            result = doctor(args.steamapps)
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
            from utils.probably_stolen_control import ControlError, client_request, run_game
            if args.command == 'run':
                arguments = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
                return run_game(arguments, state_dir=args.state_dir, sdk_root=args.sdk_root, width=args.width, height=args.height)
            parameters = {key: value for key, value in vars(args).items() if key not in ('command', 'state_dir')}
            result = {'ok': True, 'result': client_request(args.command, state_dir=args.state_dir, **parameters)}
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        # Fixed messages never echo file contents, accounts or raw parser errors.
        known = type(error) is ValueError or (args.command != 'doctor' and isinstance(error, ControlError))
        message = str(error) if known else '本机安装或隔离控制不可用，请检查私有运行日志。'
        result = {'ok': False, 'appid': APPID, 'message': message}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
