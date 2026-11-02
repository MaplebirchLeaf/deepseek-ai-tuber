"""Inventory of broadcaster runtime components; never installs Codex skills."""
from pathlib import Path
import os
import shutil
import httpx

from nicegui import run, ui
from websockets.exceptions import WebSocketException

from project_paths import ROOT


def build_runtime_controls(config, card_css):
    build_chat_runtime_controls(config, card_css)
    build_obs_preview_controls(card_css)
    from tools.stream_audio import enable, restore, status
    with ui.card().style(card_css):
        ui.label('夜间直播音频').classes('text-h6')
        ui.label('主播及默认桌面声音进入虚拟声卡供 OBS 采集，实体扬声器静音。OBS 监听关闭，避免回放。')
        audio_status = ui.label('正在检查声音路由…')

        async def refresh():
            try:
                value = await run.io_bound(status)
                ready = value['enabled'] and value['default_sink'] == 'dafeiyu_stream' and value['physical_outputs_muted']
                audio_status.set_text('夜间采集已启用 · 实体输出静音' if ready else '夜间采集未启用或路由已改变')
            except (OSError, ValueError, RuntimeError):
                audio_status.set_text('声音服务未连接，请检查 PipeWire。')

        async def change(quiet):
            try:
                await run.io_bound(enable if quiet else restore)
                if quiet:
                    os.environ['PULSE_SINK'] = 'dafeiyu_stream'
                elif os.environ.get('PULSE_SINK') == 'dafeiyu_stream':
                    os.environ.pop('PULSE_SINK')
                from tools.obs_local import OBS, sync_audio_source
                try:
                    async with OBS() as obs:
                        await sync_audio_source(obs, quiet)
                    ui.notify('声音路由和 OBS 已同步；实体输出保持静音。' if quiet else
                              '原输出已恢复并保持静音；重新运行核心应用输出变化。')
                except (OSError, RuntimeError, TimeoutError, WebSocketException):
                    ui.notify('声音路由已保存；OBS 未连接或未选 DFYLocal，请启动后配置声音源。', type='warning')
                await refresh()
            except (OSError, ValueError, RuntimeError) as error:
                ui.notify(f'声音路由未完成：{error}', type='negative')

        with ui.row():
            ui.button('启用夜间静音采集', on_click=lambda: change(True)).props('outline')
            ui.button('恢复原输出（需重启核心）', on_click=lambda: change(False)).props('outline')
            ui.button('检查声音路由', on_click=refresh).props('outline')
        ui.timer(.1, refresh, once=True)

    with ui.card().style(card_css):
        ui.label('虚拟主播装备与运行时组件').classes('text-h6')
        rows = [
            ('对话大脑', config.get('chatgpt', 'model') or '未选择模型', '人设与大脑'),
            ('语音合成', f"{config.get('audio_synthesis_type')} · 需要联网" if config.get('audio_synthesis_type') == 'edge-tts' else str(config.get('audio_synthesis_type')), '声音与表现'),
            ('大鲸鱼 Live2D', '素材就绪' if (ROOT / 'Live2D/live2d-model/DeepSeekChan/大肥鱼.model3.json').is_file() else '缺少本机模型', '声音与表现'),
            ('小鲸鱼 Live2D', '素材就绪' if (ROOT / 'Live2D/live2d-model/DSWhale/DSWhale.model3.json').is_file() else '缺少本机模型', '声音与表现'),
            ('字幕与互动反馈', '已配置' if config.get('web_captions_printer', 'enable') else '关闭', '声音与表现'),
            ('FFmpeg 转码', '已安装' if shutil.which('ffmpeg') else '未安装', '系统环境'),
            ('OBS 本地输出', '已安装' if (Path.home() / '.local/share/flatpak/app/com.obsproject.Studio').exists() else '未检测到用户 Flatpak 安装', 'bash tools/start_obs_local.sh'),
            ('游戏工具', '已配置，需人工接管检查' if config.get('game_agent', 'enable') else '已停用', '当前暂缓游戏接入'),
            ('QQ 账号私聊', '暂缓接入', '两个真实 QQ 账号，分别绑定角色与会话'),
            ('正式直播平台', '未接入', '当前仅本地预览与录制'),
        ]
        ui.table(columns=[{'name': k, 'label': title, 'field': k, 'align': 'left'}
                          for k, title in [('name', '组件'), ('status', '配置状态'), ('location', '设置位置 / 说明')]],
                 rows=[dict(zip(('name', 'status', 'location'), row)) for row in rows],
                 row_key='name').classes('w-full').props('flat wrap-cells hide-bottom')
        ui.label('这里是主播程序使用的组件；“已配置”不等于外部服务已连通，不会自动安装或启用功能。').classes('text-caption')
        ui.label('QQ 后续按两个真实账号评估适配方式，当前不会登录账号或发送消息。').classes('text-caption')


def build_obs_preview_controls(card_css):
    from tools.obs_local import OBS, set_preview
    with ui.card().style(card_css):
        ui.label('OBS 画面与节能').classes('text-h6')
        ui.label('暂停会隐藏 OBS 中的主播画面；录制或开播前请先恢复。仅在所有输出停止时可操作。').classes('text-caption')
        status = ui.label('空闲时暂停舞台绘制可降低负载，恢复后继续显示主播画面。').props('role=status')
        buttons = []

        async def change(enabled):
            for button in buttons: button.disable()
            try:
                async with OBS() as obs:
                    visible = await set_preview(obs, enabled)
                status.set_text('主播画面已恢复。' if visible else '主播画面已隐藏；录制或开播前请先恢复舞台绘制。')
            except (OSError, RuntimeError, ValueError, TimeoutError, WebSocketException) as error:
                status.set_text(f'OBS 画面操作未完成：{error}')
            finally:
                for button in buttons: button.enable()

        with ui.row():
            for enabled, label in [(False, '暂停舞台绘制'), (True, '恢复舞台绘制')]:
                buttons.append(ui.button(label, on_click=lambda value=enabled: change(value)).props('outline'))


def build_chat_runtime_controls(config, card_css):
    with ui.card().style(card_css):
        ui.label('聊天暂停与紧急停止').classes('text-h6')
        status = ui.label('正在连接本地核心…').props('role=status')
        limits = ui.label('')
        ui.label('暂停只阻止新生成；已有语音可自然结束。清队列保留当前播放和音乐；急停停止本程序的语音、歌曲、BGM 和文案，画面继续。').classes('text-caption')
        buttons = {}
        host = config.get('api_ip')
        host = '127.0.0.1' if host in ('0.0.0.0', '', None) else host
        url = f'http://{host}:{config.get("api_port")}/runtime/'

        async def call(action=None):
            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                reply = (await client.post(url + 'control', headers={'X-Dafeiyu-Operator': '1'},
                                           json={'action': action}) if action else
                         await client.get(url + 'status'))
                body = reply.json()
                if reply.status_code != 200:
                    detail = body.get('detail')
                    raise ValueError(detail if isinstance(detail, str) else '本次运行控制未完成。')
                return body['data']

        def render(value):
            mode = value['mode']
            label = {'running': '运行中', 'paused': '已暂停新生成', 'estopped': '紧急停止已锁定'}[mode]
            status.set_text(label)
            limits.set_text(f'待处理 {value["pending"]}/{value["max_pending"]} · 最小间隔 {value["min_interval_seconds"]} 秒 · 已拒绝 {value["rejected_count"]} 条')
            for action, button in buttons.items():
                allowed = {'pause': mode == 'running', 'resume': mode == 'paused',
                           'clear_chat': mode != 'estopped', 'estop': mode != 'estopped',
                           'reset': mode == 'estopped'}[action]
                button.set_enabled(allowed and bool(value.get('supported_player')))

        async def refresh():
            try:
                render(await call())
            except (httpx.HTTPError, KeyError, ValueError):
                status.set_text('核心未连接；请先一键运行。')
                for button in buttons.values():
                    button.disable()

        async def change(action):
            try:
                render(await call(action))
                if action == 'reset':
                    ui.notify('已复位到暂停；点击恢复生成后才继续。')
            except (httpx.HTTPError, KeyError, ValueError) as error:
                ui.notify(str(error) if isinstance(error, ValueError) else '核心未连接。', type='warning')
                await refresh()

        with ui.row().classes('flex-wrap'):
            for action, label in [('pause', '暂停新生成'), ('resume', '恢复生成'), ('clear_chat', '清空聊天队列')]:
                buttons[action] = ui.button(label, on_click=lambda a=action: change(a)).props('outline')
            buttons['estop'] = ui.button('紧急停止主播声音', color='negative', on_click=lambda: change('estop'))
            buttons['reset'] = ui.button('复位到暂停', on_click=lambda: change('reset')).props('outline')
            ui.button('刷新运行状态', on_click=refresh).props('outline')
        ui.label('急停后不会自动恢复；需要先复位，再人工恢复生成。请求总额度仍由「人设与大脑」单独管理。').classes('text-caption')
        ui.timer(2, refresh)
