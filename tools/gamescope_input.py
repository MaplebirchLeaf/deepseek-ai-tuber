#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 maplebirchleaf
"""One bounded pointer request to a verified private gamescope EIS socket; never XTest/portal."""
import ctypes as C
import json
import os
from pathlib import Path
import select
import signal
import socket
import stat
import struct
import sys
import time

from gamescope_xwayland import private


def process_identity(pid, expected):
    if type(pid) is not int or pid <= 1:
        raise RuntimeError('隔离compositor身份无效。')
    folder = Path(f'/proc/{pid}')
    fields = (folder / 'stat').read_text().rsplit(')', 1)[1].split()
    if folder.stat().st_uid != os.getuid() or fields[0] in ('Z', 'X') or fields[19] != expected:
        raise RuntimeError('隔离compositor已经变更。')


def configuration(path):
    private(path)
    private(path.parent, directory=True)
    if not path.is_absolute() or path.name != 'session.json' or path.stat().st_size > 4096:
        raise ValueError('需要明确的隔离会话配置。')
    value = json.loads(path.read_text())
    if value.get('mode') != 'gamescope' or value.get('app_id') != 4348910 or value.get('state_dir') != str(path.parent):
        raise ValueError('只允许当前游戏的隔离会话。')
    runtime, endpoint = Path(value['ei_runtime']), Path(value['ei_socket'])
    if not runtime.is_absolute() or not endpoint.is_absolute() or endpoint.parent != runtime:
        raise ValueError('隔离EIS路径无效。')
    private(runtime, directory=True)
    info = endpoint.lstat()
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or (info.st_dev, info.st_ino) != (value['ei_socket_dev'], value['ei_socket_ino'])):
        raise RuntimeError('隔离EIS端点已经变更。')
    process_identity(value['compositor_pid'], value['compositor_start'])
    return value


def validate_request(value, width, height):
    fields = {'move': {'x', 'y'}, 'click': {'x', 'y'}, 'right_click': {'x', 'y'},
              'drag': {'fromX', 'fromY', 'toX', 'toY', 'duration_ms'}}
    if not isinstance(value, dict) or value.get('op') not in fields or set(value) - fields[value['op']] - {'op'}:
        raise ValueError('只允许移动、单次左/右击或有界左键拖拽。')
    def point(x, y):
        if type(x) is not int or type(y) is not int or not 0 <= x < width or not 0 <= y < height:
            raise ValueError('坐标超出游戏视口。')
    if value['op'] == 'drag':
        point(value.get('fromX'), value.get('fromY'))
        point(value.get('toX'), value.get('toY'))
        duration = value.get('duration_ms', 450)
        if type(duration) is not int or not 100 <= duration <= 1200:
            raise ValueError('拖拽时长须为100至1200毫秒。')
    else:
        point(value.get('x'), value.get('y'))
    return value


def endpoint_connection(config):
    process_identity(config['compositor_pid'], config['compositor_start'])
    endpoint = Path(config['ei_socket'])
    info = endpoint.lstat()
    if not stat.S_ISSOCK(info.st_mode) or (info.st_dev, info.st_ino, info.st_uid) != (config['ei_socket_dev'], config['ei_socket_ino'], os.getuid()):
        raise RuntimeError('隔离EIS端点不匹配。')
    link = socket.socket(socket.AF_UNIX)
    try:
        link.settimeout(.5)
        link.connect(str(endpoint))
        pid, uid, _ = struct.unpack('3i', link.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if pid != config['compositor_pid'] or uid != os.getuid():
            raise RuntimeError('EIS对端不是本次compositor。')
        current = endpoint.lstat()
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise RuntimeError('EIS连接期间端点变更。')
        process_identity(pid, config['compositor_start'])
        link.setblocking(False)
        return link
    except BaseException:
        link.close()
        raise


class PointerClient:
    """libei 1.3.901 public sender API; only absolute pointer and button capabilities."""
    def __init__(self, link, verify, library=None):
        self.lib = library if library is not None else C.CDLL('libei.so.1')
        self.verify, self.context, self.device = verify, None, None
        self.devices, self.available, self.held, self.started = set(), False, False, False
        self.deadline = time.monotonic() + 2.9
        p = C.c_void_p
        specs = {
            'ei_new_sender': (p, [p]), 'ei_configure_name': (None, [p, C.c_char_p]),
            'ei_setup_backend_fd': (C.c_int, [p, C.c_int]), 'ei_get_fd': (C.c_int, [p]),
            'ei_dispatch': (None, [p]), 'ei_get_event': (p, [p]),
            'ei_event_get_type': (C.c_int, [p]), 'ei_event_get_seat': (p, [p]),
            'ei_seat_bind_capabilities': (None, [p]), 'ei_event_get_device': (p, [p]),
            'ei_device_ref': (p, [p]), 'ei_device_unref': (p, [p]),
            'ei_device_has_capability': (C.c_bool, [p, C.c_int]), 'ei_event_unref': (p, [p]),
            'ei_unref': (p, [p]), 'ei_new_ping': (p, [p]), 'ei_ping': (None, [p]),
            'ei_ping_unref': (p, [p]), 'ei_event_pong_get_ping': (p, [p]),
            'ei_device_start_emulating': (None, [p, C.c_uint32]), 'ei_device_stop_emulating': (None, [p]),
            'ei_device_pointer_motion_absolute': (None, [p, C.c_double, C.c_double]),
            'ei_device_button_button': (None, [p, C.c_uint32, C.c_bool]),
            'ei_device_frame': (None, [p, C.c_uint64]), 'ei_now': (C.c_uint64, [p]),
        }
        try:
            for name, (result, arguments) in specs.items():
                function = getattr(self.lib, name)
                function.restype, function.argtypes = result, arguments
            self.context = self.lib.ei_new_sender(None)
            if not self.context:
                raise RuntimeError('无法创建EIS客户端。')
            self.lib.ei_configure_name(self.context, b'dafeiyu-game-pointer')
            if self.lib.ei_setup_backend_fd(self.context, link.detach()) != 0:
                raise RuntimeError('EIS连接初始化失败。')
            end = min(self.deadline, time.monotonic() + .6)
            while not self.available:
                self.pump(end)
        except BaseException:
            self.close()
            raise
        finally:
            link.close()

    def drain(self, ping=None):
        self.verify()
        self.lib.ei_dispatch(self.context)
        seen, count = False, 0
        while (event := self.lib.ei_get_event(self.context)):
            try:
                count += 1
                if count > 64:
                    raise RuntimeError('EIS事件过多。')
                kind = self.lib.ei_event_get_type(event)
                if kind == 2:  # DISCONNECT can follow an emulated PONG; drain before accepting it.
                    self.available = False
                    raise RuntimeError('EIS已经断开。')
                if kind == 3:
                    self.lib.ei_seat_bind_capabilities(self.lib.ei_event_get_seat(event), C.c_uint(2), C.c_uint(32), C.c_void_p())
                if kind == 5:
                    device = self.lib.ei_event_get_device(event)
                    self.devices.add(self.lib.ei_device_ref(device))
                if kind == 8:
                    device = self.lib.ei_event_get_device(event)
                    if not all(self.lib.ei_device_has_capability(device, cap) for cap in (2, 32)):
                        raise RuntimeError('EIS缺少绝对指针或按钮能力。')
                    self.device, self.available = device, True
                if kind in (6, 7) and self.lib.ei_event_get_device(event) == self.device:
                    self.available = False
                    raise RuntimeError('EIS设备已暂停或移除。')
                if kind == 90 and self.lib.ei_event_pong_get_ping(event) == ping:
                    seen = True
                # SYNC is acknowledged by event_unref; no keyboard/touch APIs are used.
            finally:
                self.lib.ei_event_unref(event)
        return seen

    def pump(self, end, ping=None):
        if time.monotonic() >= end:
            raise TimeoutError('EIS握手或往返确认超时。')
        seen = self.drain(ping)
        if not seen and not (ping is None and self.available):
            select.select([self.lib.ei_get_fd(self.context)], [], [], max(0, end - time.monotonic()))
        return seen

    def barrier(self):
        ping = self.lib.ei_new_ping(self.context)
        if not ping:
            raise RuntimeError('无法创建EIS往返确认。')
        try:
            self.lib.ei_ping(ping)
            end = min(self.deadline, time.monotonic() + .35)
            while not self.pump(end, ping):
                pass
        finally:
            self.lib.ei_ping_unref(ping)

    def frame(self):
        self.lib.ei_device_frame(self.device, self.lib.ei_now(self.context))
        self.barrier()  # Do not disconnect until this frame was processed in-order by EIS.

    def move(self, x, y):
        if time.monotonic() >= self.deadline:
            raise TimeoutError('隔离指针操作超时。')
        if not self.available:
            raise RuntimeError('EIS设备不可用。')
        self.lib.ei_device_pointer_motion_absolute(self.device, x, y)
        self.frame()

    def button(self, pressed, button=272):
        if button not in (272, 273):
            raise ValueError('只允许固定左/右键。')
        if pressed and time.monotonic() >= self.deadline:
            raise TimeoutError('隔离指针操作超时。')
        if pressed:
            self.held = button  # Latch the actual button before C; cleanup must release that button.
        else:
            button = self.held or button
        self.lib.ei_device_button_button(self.device, button, pressed)
        self.frame()
        if not pressed:
            self.held = False

    def perform(self, request, permit):
        self.lib.ei_device_start_emulating(self.device, 1)
        self.started = True
        self.barrier()
        permit('before_move')
        if request['op'] in ('move', 'click', 'right_click'):
            self.move(request['x'], request['y'])
            if request['op'] in ('click', 'right_click'):
                time.sleep(.12)  # Let the game consume hover before the next input frame.
                permit('before_press')
                self.button(True, 273 if request['op'] == 'right_click' else 272)
                time.sleep(.25)
                self.button(False)
        else:
            self.move(request['fromX'], request['fromY'])
            time.sleep(.12)
            permit('before_press')
            self.button(True)
            for step in range(1, 13):
                time.sleep(request.get('duration_ms', 450) / 12000)
                self.move(request['fromX'] + (request['toX'] - request['fromX']) * step / 12,
                          request['fromY'] + (request['toY'] - request['fromY']) * step / 12)
            self.button(False)

    def close(self):
        if not self.context:
            return
        self.deadline = time.monotonic() + .3
        error = None
        try:
            if self.held:
                if not self.available:
                    raise RuntimeError('EIS断开，无法确认鼠标按键释放。')
                self.button(False)
        except (OSError, RuntimeError, TimeoutError) as failure:
            error = failure
        try:
            if self.started and self.available:
                self.lib.ei_device_stop_emulating(self.device)
                self.barrier()
        except (OSError, RuntimeError, TimeoutError) as failure:
            error = error or failure
        finally:
            for device in self.devices:
                self.lib.ei_device_unref(device)
            self.lib.ei_unref(self.context)
            self.context = None
        if error:
            raise error



class InputRefused(RuntimeError):
    pass


def permission_gate(stage, sequence, stream=sys.stdin.buffer):
    print(json.dumps({'checkpoint': stage, 'sequence': sequence}), flush=True)
    end, line = time.monotonic() + .5, b''
    while b'\n' not in line:
        remaining = end - time.monotonic()
        if remaining <= 0 or not select.select([stream.fileno()], [], [], remaining)[0]:
            raise InputRefused('等待最新窗口校验许可超时。')
        chunk = stream.read1(1025 - len(line))
        if not chunk:
            raise InputRefused('窗口校验许可通道已关闭。')
        line += chunk
        if len(line) > 1024:
            raise InputRefused('窗口校验许可过大。')
    try:
        value = json.loads(line)
    except (ValueError, UnicodeError):
        raise InputRefused('窗口校验许可无效。') from None
    if not isinstance(value, dict) or value.get('permit') is not True or type(value.get('sequence')) is not int or value != {'permit': True, 'checkpoint': stage, 'sequence': sequence}:
        raise InputRefused('最新窗口校验未允许本次输入。')


def cancelled(_signal, _frame):
    raise InterruptedError('隔离指针操作已取消。')


def main(config_file):
    config = configuration(config_file)
    line = sys.stdin.buffer.readline(4097)
    if len(line) > 4096:
        raise ValueError('隔离指针请求过大。')
    request = validate_request(json.loads(line), config['width'], config['height'])
    link = endpoint_connection(config)
    client = None
    try:
        client = PointerClient(link, lambda: process_identity(config['compositor_pid'], config['compositor_start']))
        sequence = 0
        def permit(stage):
            nonlocal sequence
            sequence += 1
            permission_gate(stage, sequence)
        client.perform(request, permit)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # A repeated stop must not interrupt button neutralization.
        if client:
            client.close()
        link.close()
    print(json.dumps({'ok': True, 'synchronized': True}))


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, cancelled)
    try:
        main(Path(sys.argv[1]))
    except (Exception, KeyboardInterrupt) as error:
        print(json.dumps({'ok': False, 'refused': isinstance(error, InputRefused), 'error': str(error)[:240]}))
        raise SystemExit(1)
