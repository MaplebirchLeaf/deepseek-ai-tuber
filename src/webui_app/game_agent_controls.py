"""Human controls for the running core, inside the existing chat page."""
import httpx
from nicegui import ui


def build_game_agent_controls(config):
    if not config.get('game_agent', 'enable'):
        return
    if config.get('api_ip') != '127.0.0.1':
        ui.label('游戏控制要求核心仅监听 127.0.0.1。')
        return
    endpoint = f"http://127.0.0.1:{int(config.get('api_port'))}"
    with ui.card().classes('w-full').style('padding:10px 16px;gap:6px'):
        ui.label('主播游戏工具 · Mock 本地验证').classes('text-weight-medium')
        status = ui.label('核心未连接；启动后默认为人工接管。').classes('text-caption')
        async def refresh():
            try:
                async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
                    reply = await client.get(endpoint + '/game/status')
                    reply.raise_for_status()
                    data = reply.json()['data']
                modes = {'manual': '人工接管', 'auto': '自主', 'paused': '暂停', 'estopped': '急停锁定'}
                status.set_text(f"{modes[data['mode']]} · 模拟作战预算 {data['runs_used']}/{data['session_run_limit']}"
                                f" · 模型请求 {data['model_requests']}/{data['model_request_limit']}"
                                + (' · 正在处理' if data['busy'] else ' · 待命'))
            except (httpx.HTTPError, ValueError, KeyError):
                status.set_text('核心未连接；请先使用原「一键运行」。')

        async def control(action):
            try:
                async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                    reply = await client.post(endpoint + '/game/control', json={'action': action},
                                              headers={'X-Dafeiyu-Operator': '1'})
                if reply.status_code != 200:
                    ui.notify(reply.json().get('detail', '操作失败'), type='warning')
                await refresh()
            except (httpx.HTTPError, ValueError):
                ui.notify('核心未连接，控制未发送。', type='negative')

        with ui.row().classes('items-center gap-2'):
            for text, action in [('恢复自主', 'resume'), ('暂停', 'pause'), ('人工接管', 'takeover'),
                                 ('游戏急停', 'estop'), ('解除急停（保持接管）', 'reset')]:
                ui.button(text, on_click=lambda a=action: control(a),
                          color='negative' if action == 'estop' else 'primary').props('dense outline')
        ui.label('只有人工能恢复自主；模拟结果不是真实战绩。人工输入仍可用原「直接复读」。').classes('text-caption')
        ui.timer(2, refresh)
