"""WebUI 的子进程与程序控制。

「一键运行 / 停止 / 重启 / 恢复出厂」这几组按钮和 /sys_cmd 接口共用这里的实现。
"""

import os
import signal
import subprocess
import sys
import threading
import traceback

from nicegui import ui
from project_paths import ROOT

from utils.my_log import logger
from webui_app.errors import explain
from webui_app import process_records
from webui_app.state import state

# 存储运行的子进程，key 为程序名
my_subprocesses = {}
_control_lock = threading.RLock()


def recover_programs():
    """Recover only recorded child identities, never discover processes by their names."""
    recovered = process_records.recover()
    for name, process in list(my_subprocesses.items()):
        if process.poll() is not None:
            del my_subprocesses[name]
    for name, process in recovered.items():
        if name in my_subprocesses and my_subprocesses[name].pid != process.pid:
            raise RuntimeError('运行记录与当前管理的进程不一致，已拒绝接管')
        my_subprocesses.setdefault(name, process)
    state.running_flag = 'main' in my_subprocesses


def start_programs(config):
    """根据配置启动所有协同程序和 main.py。"""
    with _control_lock, process_records.locked():
        recover_programs()
        if my_subprocesses:
            return False
        programs = [program for program in config.get('coordination_program') if program['enable']]
        names = [program['name'] for program in programs] + ['main']
        if len(set(names)) != len(names):
            raise ValueError('协同程序名称须唯一，且不能使用 main')
        try:
            for program in programs:
                name = program['name']
                app_dir = os.path.dirname(program['parameters'][0])
                logger.info(f'运行程序: {name} 位于: {app_dir}')
                my_subprocesses[name] = subprocess.Popen(
                    [program['executable'], *program['parameters']], cwd=app_dir or None,
                    start_new_session=(os.name != 'nt'))
                process_records.save(my_subprocesses)
            # Keep the WebUI's interpreter and the original isolated process group.
            my_subprocesses['main'] = subprocess.Popen(
                [sys.executable, 'main.py'], start_new_session=(os.name != 'nt'))
            process_records.save(my_subprocesses)
        except Exception:
            for name in list(my_subprocesses):
                try:
                    stop_program(name)
                except Exception:
                    logger.error(f'启动回滚未完成：{name}')
            state.running_flag = 'main' in my_subprocesses
            raise
        state.running_flag = True
        logger.info('运行程序: main')
        return True


def stop_program(name):
    """停止一个正在运行的程序及其所有子进程，兼容 Windows、Linux 和 macOS。

    Args:
        name (str): 要停止的程序的名称。
    """
    if name in my_subprocesses:
        pid = my_subprocesses[name].pid  # 获取进程ID
        logger.info(f"停止程序和它所有的子进程: {name} with PID {pid}")

        try:
            if os.name == 'nt':  # Windows
                command = ["taskkill", "/F", "/T", "/PID", str(pid)]
                subprocess.run(command, check=True)
            else:  # Only signal a group created for this managed child.
                process = my_subprocesses[name]
                if process.poll() is None:
                    pgid = os.getpgid(pid)
                    isolated = pgid == pid and pgid != os.getpgrp()
                    if isolated:
                        os.killpg(pgid, signal.SIGTERM)
                    else:
                        process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        if process.poll() is None:
                            if isolated and os.getpgid(pid) == pid and pgid != os.getpgrp():
                                os.killpg(pgid, signal.SIGKILL)
                            else:
                                process.kill()
                        process.wait(timeout=2)

            logger.info(f"程序 {name} 和 它所有的子进程都被终止.")
        except ProcessLookupError:
            pass  # The verified child may have exited between poll and signal.
        except Exception as e:
            logger.error(f"终止程序 {name} 失败: {e}")
            raise

        del my_subprocesses[name]  # 从进程字典中移除
        process_records.save(my_subprocesses)
    else:
        logger.warning(f"程序 {name} 没有在运行.")


def stop_programs(config):
    """停止全部已管理程序，包括运行期间在配置里禁用的协同程序。"""
    with _control_lock, process_records.locked():
        recover_programs()
        for name in list(my_subprocesses):
            stop_program(name)
        process_records.save(my_subprocesses)
        state.running_flag = False


def run_external_program(config, config_path="config.json", type="webui"):
    """启动协同程序和主程序。

    Args:
        config: 配置对象。
        config_path (str): 配置文件路径，保留给 API 调用方传参。
        type (str): "webui" 时弹出提示，"api" 时静默。
    """

    try:
        if not start_programs(config):
            message = '检测到已管理的运行程序；继续使用，或先停止再运行'
            if type == 'webui':
                ui.notify(position='top', type='warning', message=message)
            return {'code': 200, 'msg': message}

        if type == "webui":
            ui.notify(position="top", type="positive", message="程序开始运行")
        logger.info("程序开始运行")

        return {"code": 200, "msg": "程序开始运行"}
    except Exception as e:
        if type == "webui":
            ui.notify(position="top", type="negative", message=f"启动失败：{explain(e)}")
        logger.error(traceback.format_exc())
        return {"code": -1, "msg": f"运行失败！{e}"}


def stop_external_program(config, type="webui"):
    """停止正在运行的程序。"""

    try:
        stop_programs(config)
        if type == "webui":
            ui.notify(position="top", type="positive", message="程序已停止")
        logger.info("程序已停止")
        return {'code': 200, 'msg': '程序已停止'}
    except Exception as e:
        if type == "webui":
            ui.notify(position="top", type="negative", message=f"停止错误：{e}")
        logger.error(f"停止错误：{e}")
        return {"code": -1, "msg": f"停止失败！{e}"}


def restart_application(config, type="webui"):
    """停止运行后用当前解释器重新拉起 webui。"""
    try:
        # 先停止运行
        stopped = stop_external_program(config, type)
        if stopped and stopped.get('code') != 200:
            return stopped

        logger.info(f"重启webui")
        if type == "webui":
            ui.notify(position="top", type="ongoing", message=f"重启中...")
        python = sys.executable
        # runpy temporarily changes argv[0] to src/webui.py; restart through the
        # root entry so repository tools remain importable after re-exec.
        os.execl(python, python, str(ROOT / 'webui.py'), *sys.argv[1:])
    except Exception as e:
        logger.error(traceback.format_exc())
        return {"code": -1, "msg": f"重启失败！{e}"}


def factory(config, src_path='config.json.bak', dst_path='config.json', type="webui"):
    """用备份配置覆盖当前配置并重启。"""

    try:
        with open(src_path, 'r', encoding="utf-8") as source:
            with open(dst_path, 'w', encoding="utf-8") as destination:
                destination.write(source.read())
        logger.info("恢复出厂配置成功！")
        if type == "webui":
            ui.notify(position="top", type="positive", message=f"恢复出厂配置成功！")

        # 重启
        restart_application(config)

        return {"code": 200, "msg": "恢复出厂配置成功！"}
    except Exception as e:
        logger.error(f"恢复出厂配置失败！\n{e}")
        if type == "webui":
            ui.notify(position="top", type="negative", message=f"恢复出厂配置失败！\n{e}")

        return {"code": -1, "msg": f"恢复出厂配置失败！\n{e}"}


def scroll_to_top():
    """页面平滑滑到顶部"""
    # 平滑滚动到页面顶部
    ui.run_javascript("window.scrollTo({top: 0, behavior: 'smooth'});")


try:
    recover_programs()
except RuntimeError as error:
    # A bad record must block launch, but must not prevent opening the panel.
    logger.error(str(error))
