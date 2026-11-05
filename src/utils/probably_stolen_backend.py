"""Visible game input for the original GameAgent; no model, memory or speech loop."""
# Copyright (C) 2026 maplebirchleaf. SPDX-License-Identifier: GPL-3.0-only
import base64
import hashlib
import json
import os
import time
from pathlib import Path
import stat
import subprocess

def _state_reader_binary():
    directory = Path.home() / ".local/lib/deepseek-ai-tuber/game-state"
    for folder in (directory.parent, directory):
        info = folder.lstat()
        if (folder.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise RuntimeError("只读游戏状态程序目录身份无效。")
    path = directory / "deepseek-game-state"
    info = path.lstat()
    if (path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o022 or not os.access(path, os.X_OK)):
        raise RuntimeError("只读游戏状态程序身份无效。")
    return path

def _owned_game_process(state):
    """Locate only descendants of the authenticated original Steam launch wrapper."""
    from utils.probably_stolen_control import _process_info, _direct_children
    root = state.get("game_pid")
    if type(root) is not int or root <= 1:
        raise RuntimeError("游戏启动进程不可用。")
    info = _process_info(root)
    if not info or info["uid"] != os.getuid() or info["state"] in ("Z", "X"):
        raise RuntimeError("游戏启动进程已经结束。")
    pending, seen, found = [(root, info["start"])], set(), []
    while pending:
        pid, start = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if len(seen) > 128:
            raise RuntimeError("游戏进程树超出只读范围。")
        current = _process_info(pid)
        if (not current or current["uid"] != os.getuid() or current["start"] != start
                or current["state"] in ("Z", "X")):
            continue
        try:
            name = Path(f"/proc/{pid}/comm").read_text().strip()
        except (OSError, UnicodeError):
            continue
        if name == "Probably Stolen":
            found.append((pid, start))
        pending.extend(_direct_children(pid).items())
    if len(found) != 1:
        raise RuntimeError("未发现唯一的本次原游戏进程。")
    final = _process_info(root)
    if (not final or any(final.get(key) != info.get(key) for key in ("pid", "uid", "start", "parent"))
            or final["state"] in ("Z", "X")):
        raise RuntimeError("游戏启动代际已变化。")
    return found[0]



def game_session_id(state):
    directory = state.get('state_dir')
    if not isinstance(directory, str) or not Path(directory).is_absolute() or '\0' in directory:
        raise ValueError('游戏会话身份不可用。')
    return hashlib.sha256(('probably-stolen-session-v1\0'+directory).encode()).hexdigest()


class ProbablyStolenBackend:
    def __init__(self, state_dir=None, client=None):
        if client is None:
            from utils.probably_stolen_control import client_request
            client = client_request
        self.client, self.state_dir = client, state_dir
        self.latest_image = None
        self.observation_signature = None
        self.latest_frame_change = None
        self.frame_sha256, self.frame_sequence = None, 0
        self.frame_session_id = None
        self._thumbnail = None
        self.view_origin = None

    def request(self, op, **parameters):
        return self.client(op, state_dir=self.state_dir, **parameters)

    def read_state(self):
        """Fresh typed Rust memory projection; no save fallback, input or model call."""
        unavailable = {'schema_version': 1, 'status': 'unavailable', 'source': 'live_process',
                       'observed_at_ms': int(time.time() * 1000), 'reason': 'state_unavailable'}
        try:
            before = self.client('status', state_dir=self.state_dir, timeout=0.4)
            if (before.get('app_id') != 4348910 or before.get('simulated') is not False
                    or before.get('running') is not True or before.get('mode') not in ('running', 'paused')
                    or before.get('backend') != 'isolated_gamescope'):
                return unavailable
            session = game_session_id(before)
            pid, ticks = _owned_game_process(before)
            binary = _state_reader_binary()
            process = subprocess.run([str(binary), 'snapshot', '--pid', str(pid), '--start-ticks', ticks],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3, check=True)
            if len(process.stdout) > 8192:
                return unavailable
            result = json.loads(process.stdout)
            if (not isinstance(result, dict) or result.get('schema_version') != 1
                    or result.get('source') != 'live_process'):
                return unavailable
            if result.get('status') == 'unavailable':
                return unavailable
            expected = {'schema_version', 'status', 'source', 'observed_at_ms', 'pid',
                        'start_ticks', 'version', 'store', 'consistency'}
            if (not expected.issubset(result) or result.get('status') != 'ok' or result.get('pid') != pid
                    or result.get('start_ticks') != ticks or result.get('consistency') != 'double_read'):
                return unavailable
            after = self.client('status', state_dir=self.state_dir, timeout=0.4)
            if (game_session_id(after) != session or after.get('game_pid') != before.get('game_pid')
                    or after.get('running') is not True or after.get('mode') not in ('running', 'paused')
                    or _owned_game_process(after) != (pid, ticks)):
                return unavailable
            # Addresses/reader diagnostics stay local; only the fixed typed contract crosses the RPC.
            return {**{key: result[key] for key in expected}, 'session_id': session}
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            return unavailable

    def tools(self):
        point = {'x': {'type': 'integer', 'minimum': 0}, 'y': {'type': 'integer', 'minimum': 0}}
        definitions = [
            ('game_observe', '读取当前游戏画面，不追加操作。', {}),
            ('game_inspect', '放大当前游戏的一个区域；返回左上角原点，点击仍用全局画面坐标。', {
                key: {'type': 'integer', 'minimum': 1 if key in ('width', 'height') else 0}
                for key in ('x', 'y', 'width', 'height')}),
            ('game_move', '移动真实游戏鼠标，可用于悬停。', point),
            ('game_click', '在指定画面坐标单击左键，随后检查实际结果。', point),
            ('game_right_click', '在当前隔离游戏坐标单击右键以查看物品菜单，随后检查结果。', point),
            ('game_drag', '按住左键拖拽物品，然后释放；不能操作画面外。', {
                key: {'type': 'integer', 'minimum': 0} for key in ('fromX', 'fromY', 'toX', 'toY')}),
        ]
        return [{'type': 'function', 'function': {'name': name, 'description': description,
                 'parameters': {'type': 'object', 'properties': properties,
                                'required': list(properties), 'additionalProperties': False}}}
                for name, description, properties in definitions]

    def execute(self, name, parameters, is_current=lambda: True):
        expected = {'game_observe': (), 'game_move': ('x', 'y'), 'game_click': ('x', 'y'),
                    'game_right_click': ('x', 'y'),
                    'game_inspect': ('x', 'y', 'width', 'height'),
                    'game_drag': ('fromX', 'fromY', 'toX', 'toY')}
        if name not in expected or not isinstance(parameters, dict) or set(parameters) != set(expected[name]):
            raise ValueError('工具或参数不在游戏鼠标白名单中。')
        state = self.request('status')
        if (state.get('app_id') != 4348910 or state.get('simulated') is not False
                or state.get('running') is not True or state.get('mode') != 'running'):
            raise RuntimeError('真实游戏隔离会话未运行。')
        if name == 'game_right_click' and state.get('backend') != 'isolated_gamescope':
            raise RuntimeError('右键只支持当前私有Gamescope游戏会话。')
        for key, value in parameters.items():
            limit = state['width'] if key in ('x', 'fromX', 'toX', 'width') else state['height']
            if type(value) is not int or not (1 <= value <= limit if key in ('width', 'height') else 0 <= value < limit):
                raise ValueError('坐标超出真实游戏画面。')
        if name == 'game_inspect' and (parameters['x'] + parameters['width'] > state['width']
                                     or parameters['y'] + parameters['height'] > state['height']):
            raise ValueError('放大区域超出真实游戏画面。')
        session_id = game_session_id(state)
        if name not in ('game_observe', 'game_inspect') and self.frame_session_id not in (None, session_id):
            raise RuntimeError('游戏会话已更换，请重新观察。')
        if not is_current():
            raise ValueError('人工控制已改变，未追加游戏操作。')
        result = self.request('observe') if name == 'game_inspect' else self.request(name.removeprefix('game_'), **parameters)
        if result.get('ready') is False:
            raise RuntimeError('游戏窗口还未就绪，未追加鼠标操作。')
        self.latest_image = self._image(result, state)
        raw = base64.b64decode(self.latest_image['image_url']['url'].split(',', 1)[1])
        if self.frame_session_id != session_id:
            self.frame_sequence = 0
        self.frame_session_id = session_id
        self.frame_sha256 = hashlib.sha256(raw).hexdigest()
        self.frame_sequence += 1
        try:
            thumbnail = self._render(raw, 'scale=64:36', raw_pixels=True)
            self.observation_signature = hashlib.sha256(thumbnail).hexdigest()[:16]
            self.latest_frame_change = (round(sum(abs(a-b) for a,b in zip(thumbnail, self._thumbnail))
                                             / (len(thumbnail)*255), 6) if self._thumbnail else None)
            self._thumbnail = thumbnail
            self.view_origin = None
        except (OSError, subprocess.SubprocessError):
            # Frame inspection is optional; the validated full frame remains usable.
            self.latest_frame_change = None
        if name == 'game_inspect':
            x, y, width, height = (parameters[key] for key in ('x', 'y', 'width', 'height'))
            try:
                rendered = self._render(raw, f'crop={width}:{height}:{x}:{y},scale=960:720:force_original_aspect_ratio=decrease')
            except (OSError, subprocess.SubprocessError):
                raise ValueError('局部画面暂不可用，请使用完整游戏画面。') from None
            self.latest_image = {'type': 'image_url', 'image_url': {
                'url': 'data:image/png;base64,' + base64.b64encode(rendered).decode(), 'detail': 'original'}}
            self.view_origin = {'x': x, 'y': y, 'width': width, 'height': height}
        return {'ok': True, 'simulated': False, 'operation': name, 'parameters': dict(parameters),
                'width': result['width'], 'height': result['height'], 'delivery': result.get('delivery'),
                'view_origin': self.view_origin, 'visual_change': self.latest_frame_change,
                'game_result': 'unverified', 'note': '已读回画面；输入回执不代表成交、获胜或任务完成。'}

    @staticmethod
    def _render(raw, filters, raw_pixels=False):
        """Use the already required FFmpeg; one frame, no paths, network or new packages."""
        command = ['ffmpeg', '-v', 'error', '-threads', '1', '-filter_threads', '1',
                   '-i', 'pipe:0', '-vf', filters, '-frames:v', '1', '-threads', '1']
        command += ['-pix_fmt', 'rgb24', '-f', 'rawvideo'] if raw_pixels else ['-c:v', 'png', '-f', 'image2pipe']
        return subprocess.run(command + ['pipe:1'], input=raw, capture_output=True,
                              timeout=3, check=True).stdout

    @staticmethod
    def _image(result, state):
        image = Path(result['image_path'])
        directory = Path(state['state_dir'])
        if (not image.is_absolute() or image.is_symlink() or not directory.is_absolute()
                or image.parent.resolve() != directory.resolve()):
            raise RuntimeError('截图不属于本次隔离会话。')
        info = image.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
            raise RuntimeError('游戏截图格式或大小无效。')
        raw = image.read_bytes()
        if (raw[:8] != b'\x89PNG\r\n\x1a\n' or len(raw) < 24
                or int.from_bytes(raw[16:20], 'big') != state['width']
                or int.from_bytes(raw[20:24], 'big') != state['height']):
            raise RuntimeError('游戏截图尺寸不匹配。')
        return {'type': 'image_url', 'image_url': {
            'url': 'data:image/png;base64,' + base64.b64encode(raw).decode(), 'detail': 'original'}}

    def attach_image(self, messages):
        # Only the latest frame is sent; narration and persistent memories contain no image payload.
        for message in messages:
            if isinstance(message.get('content'), list):
                message['content'] = [part for part in message['content'] if part.get('type') != 'image_url']
        messages.append({'role': 'user', 'content': [
            {'type': 'text', 'text': ('这是刚读回的独立游戏画面。坐标从左上角开始；只根据实际可见信息判断。'
                + (f'当前是局部放大图，原图区域为{self.view_origin}；工具坐标要换算回全图。' if self.view_origin else ''))},
            self.latest_image]})

    def estop(self):
        if self.request('estop').get('stopped') is not True:
            raise RuntimeError('隔离游戏急停尚未确认。')
