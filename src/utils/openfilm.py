"""Optional, pinned OpenFilm CLI; no connection to the live playback queue."""
import json
import os
import re
import shutil
import subprocess
import threading
from urllib.parse import urlsplit

from project_paths import ROOT
_operation = threading.Lock()


def cli():
    path = ROOT / '.tools/openfilm/node_modules/openfilm/bin/openfilm.mjs'
    if not path.is_file():
        raise RuntimeError('尚未安装 OpenFilm，请按 docs/OpenFilm本地素材.md 准备可选工具。')
    return path


def environment():
    return {
        **os.environ,
        'OPENFILM_HOME': str(ROOT / '.local/openfilm'),
        'OPENFILM_SHARED_HOME': str(ROOT / '.local/openfilm'),
        'OPENFILM_SKILLS': str(ROOT / '.local/openfilm/skills'),
        'OPENFILM_LIBRARY': str(ROOT / 'out/openfilm'),
        'OPENFILM_EXPORTS': str(ROOT / 'out/openfilm-exports'),
        'OPENFILM_SAVED': str(ROOT / 'out/openfilm-saved'),
        'PLAYWRIGHT_BROWSERS_PATH': str(ROOT / '.tools/openfilm/browsers'),
        'OPENFILM_NO_BROWSER': '1',
    }


def prepare_project():
    project = ROOT / 'out/openfilm/local-intro'
    project.mkdir(parents=True, exist_ok=True)
    for source in (ROOT / 'data/openfilm/local-intro').iterdir():
        if not source.is_file():
            continue
        try:
            with (project / source.name).open('xb') as target:
                target.write(source.read_bytes())
        except FileExistsError:
            pass  # Studio edits belong to the user, including an empty file.
    return project


def _run(*arguments):
    node = shutil.which('node')
    if not node:
        raise RuntimeError('OpenFilm 需要 Node.js 22.2 或更新版本。')
    command = [node, str(cli()), *arguments]
    project = prepare_project()
    if not _operation.acquire(blocking=False):
        raise RuntimeError('OpenFilm 正在处理上一项操作，请稍候。')
    try:
        result = subprocess.run(command, cwd=project, env=environment(),
                                capture_output=True, text=True, timeout=300)
        if result.returncode:
            # CLI output may contain Studio's launch credential. Never show it
            # in a notification, exception, application log or API response.
            raise RuntimeError('OpenFilm 操作失败，请检查工具安装与本机端口。')
        return result.stdout
    except subprocess.TimeoutExpired:
        raise RuntimeError('OpenFilm 操作超时，请在编辑器中检查状态。') from None
    finally:
        _operation.release()


def open_editor():
    project = prepare_project()
    output = _run('open', str(project))
    match = re.search(r'^Studio\s+(\S+)\s*$', output, re.MULTILINE)
    if match:
        try:
            url = urlsplit(match[1])
            if url.scheme == 'http' and url.hostname == '127.0.0.1' and url.port and not url.username:
                return match[1]
        except ValueError:
            pass
    raise RuntimeError('OpenFilm 未返回有效的本机编辑器地址。')


def stop_editor():
    """Use Studio's authenticated quit API; refuse to interrupt its exports."""
    import requests
    try:
        state = json.loads((ROOT / '.local/openfilm/run.json').read_text())
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        raise RuntimeError('OpenFilm 本机运行记录不可读，未发送停止请求。') from None
    origin = state.get('origin', '') if isinstance(state, dict) else ''
    if (not isinstance(origin, str) or not re.fullmatch(r'http://127\.0\.0\.1:[0-9]+', origin)
            or not isinstance(state.get('key'), str) or not state['key']):
        raise RuntimeError('OpenFilm 本机运行记录无效，未发送停止请求。')
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(origin + '/api/quit', json={'whenIdle': True},
                                    headers={'x-studio-key': state['key']}, timeout=5,
                                    allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError('编辑器正在使用或拒绝停止，请等待导出完成后重试。')
    except requests.RequestException:
        raise RuntimeError('编辑器未响应，未结束其他进程。') from None
    return True


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='OpenFilm 本地测试素材')
    parser.add_argument('action', choices=['look', 'render', 'stop'])
    action = parser.parse_args().action
    if action == 'render':
        _run('render', '--fps', '24', '--workers', '1')
        from utils.runtime_store import get_store
        store = get_store()
        if store is not None:
            store.register_media(prepare_project() / 'local-intro.mp4')
        print(prepare_project() / 'local-intro.mp4')
    elif action == 'look':
        _run('look', '--count', '4')
        print('预览已生成：out/openfilm/local-intro/.film/cache/look/')
    else:
        print('停止请求已发送。' if stop_editor() else '编辑器未运行。')
