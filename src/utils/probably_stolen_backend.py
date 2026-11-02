"""Visible game input for the original GameAgent; no model, memory or speech loop."""
# Copyright (C) 2026 maplebirchleaf. SPDX-License-Identifier: GPL-3.0-only
import base64
import hashlib
from pathlib import Path
import stat
import subprocess


class ProbablyStolenBackend:
    def __init__(self, state_dir=None, client=None):
        if client is None:
            from utils.probably_stolen_control import client_request
            client = client_request
        self.client, self.state_dir = client, state_dir
        self.latest_image = None
        self.observation_signature = None
        self.latest_frame_change = None
        self._thumbnail = None
        self.view_origin = None

    def request(self, op, **parameters):
        return self.client(op, state_dir=self.state_dir, **parameters)

    def tools(self):
        point = {'x': {'type': 'integer', 'minimum': 0}, 'y': {'type': 'integer', 'minimum': 0}}
        definitions = [
            ('game_observe', '读取当前游戏画面，不追加操作。', {}),
            ('game_inspect', '放大当前游戏的一个区域；返回左上角原点，点击仍用全局画面坐标。', {
                key: {'type': 'integer', 'minimum': 1 if key in ('width', 'height') else 0}
                for key in ('x', 'y', 'width', 'height')}),
            ('game_move', '移动真实游戏鼠标，可用于悬停。', point),
            ('game_click', '在指定画面坐标单击左键，随后检查实际结果。', point),
            ('game_drag', '按住左键拖拽物品，然后释放；不能操作画面外。', {
                key: {'type': 'integer', 'minimum': 0} for key in ('fromX', 'fromY', 'toX', 'toY')}),
        ]
        return [{'type': 'function', 'function': {'name': name, 'description': description,
                 'parameters': {'type': 'object', 'properties': properties,
                                'required': list(properties), 'additionalProperties': False}}}
                for name, description, properties in definitions]

    def execute(self, name, parameters, is_current=lambda: True):
        expected = {'game_observe': (), 'game_move': ('x', 'y'), 'game_click': ('x', 'y'),
                    'game_inspect': ('x', 'y', 'width', 'height'),
                    'game_drag': ('fromX', 'fromY', 'toX', 'toY')}
        if name not in expected or not isinstance(parameters, dict) or set(parameters) != set(expected[name]):
            raise ValueError('工具或参数不在游戏鼠标白名单中。')
        state = self.request('status')
        if (state.get('app_id') != 4348910 or state.get('simulated') is not False
                or state.get('running') is not True or state.get('mode') != 'running'):
            raise RuntimeError('真实游戏隔离会话未运行。')
        for key, value in parameters.items():
            limit = state['width'] if key in ('x', 'fromX', 'toX', 'width') else state['height']
            if type(value) is not int or not (1 <= value <= limit if key in ('width', 'height') else 0 <= value < limit):
                raise ValueError('坐标超出真实游戏画面。')
        if name == 'game_inspect' and (parameters['x'] + parameters['width'] > state['width']
                                     or parameters['y'] + parameters['height'] > state['height']):
            raise ValueError('放大区域超出真实游戏画面。')
        if not is_current():
            raise ValueError('人工控制已改变，未追加游戏操作。')
        result = self.request('observe') if name == 'game_inspect' else self.request(name.removeprefix('game_'), **parameters)
        if result.get('ready') is False:
            raise RuntimeError('游戏窗口还未就绪，未追加鼠标操作。')
        self.latest_image = self._image(result, state)
        raw = base64.b64decode(self.latest_image['image_url']['url'].split(',', 1)[1])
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
