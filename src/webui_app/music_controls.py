"""Music account and operator controls in the existing voice workspace."""
from pathlib import Path

import httpx
from nicegui import run, ui

from utils.netease_music import NeteaseError, credential_status, save_music_u
from webui_app.pages import PageConfig


def build_music_controls(config):
    cfg = config.get('choose_song') or {}
    with ui.card().classes('w-full'):
        ui.label('网易云点歌与切歌').classes('text-h6')
        ui.label('歌曲走独立通道；切歌和停止歌曲不影响聊天语音。当前仅本地测试。')
        with ui.expansion('点歌设置', icon='tune').classes('w-full'):
            enabled = ui.switch('启用网易云点歌', value=bool(cfg.get('enable')))
            autonomous = ui.switch('允许大鲸鱼调用音乐工具', value=bool((config.get('music_agent') or {}).get('enable')))
            ui.label('需模型接口支持工具调用；一次带工具的回复最多使用两次模型请求，计入原额度。').classes('text-caption')
            with ui.element('div').classes('dfy-grid w-full'):
                limit = ui.number('歌曲队列上限', value=cfg.get('queue_limit', 5), min=1, max=20, step=1).props('outlined')
                cooldown = ui.number('点歌间隔（秒）', value=cfg.get('request_cooldown', 2), min=0, max=60, step=1).props('outlined')
                volume = ui.number('音乐音量（0–1）', value=cfg.get('volume', .35), min=0, max=1, step=.05).props('outlined')
                duck = ui.number('说话时音乐音量比例（0–1）', value=cfg.get('duck_ratio', .25), min=0, max=1, step=.05).props('outlined')
            ui.label('设置随底部「保存配置」保存，重新运行核心后生效。音量只影响音乐。').classes('text-caption')
        try:
            configured = credential_status()['configured']
        except NeteaseError:
            configured = False
        with ui.expansion('会员登录态（仅本机保存）', icon='key', value=not configured).classes('w-full'):
            account = ui.label('已保存登录态；实际播放权限尚需点歌验证。' if configured else '尚未保存网易云登录态。')
            ui.link('打开网易云官网，自行登录会员账号', 'https://music.163.com/', new_tab=True)
            secret = ui.input('MUSIC_U 登录凭据', password=True, password_toggle_button=True).props('outlined autocomplete=off').classes('w-full')
            secret.is_secret = True
            secret.is_config_field = False
            ui.label('官网登录后，在浏览器开发者工具 → 应用/存储 → Cookie 中找到 MUSIC_U，复制其值到这里。它相当于登录钥匙，不要发送到聊天。').classes('text-caption')
            async def save_account():
                try:
                    await run.io_bound(save_music_u, secret.value)
                    secret.value = ''
                    account.set_text('已保存登录态；实际播放权限尚需点歌验证。')
                    ui.notify('会员登录态已保存在本机受保护配置，无需重启核心。')
                except (NeteaseError, OSError, ValueError):
                    ui.notify('保存失败，请检查 MUSIC_U 与本机配置目录。', type='negative')
            ui.button('保存会员登录态', on_click=save_account).props('outline')
        ui.label('目前旧歌名搜索接口返回格式已变化，请优先粘贴官方歌曲链接或歌曲编号。').classes('text-caption')
        keyword = ui.input('歌曲链接 / 编号 / 歌名', placeholder='例如：https://music.163.com/#/song?id=…').props('outlined maxlength=120').classes('w-full')
        keyword.is_config_field = False
        playback = ui.label('正在连接本地核心…').props('role=status')
        queue = ui.label('歌曲队列：空').classes('whitespace-pre-line')
        error = ui.label('').classes('text-negative')

        async def call(method, action='', query=''):
            host = config.get('api_ip')
            host = '127.0.0.1' if host in ('0.0.0.0', '', None) else host
            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                url = f'http://{host}:{config.get("api_port")}/music/'
                response = (await client.get(url + 'status') if method == 'GET' else
                    await client.post(url + 'control', headers={'X-Dafeiyu-Operator': '1'},
                                      json={'action': action, 'keyword': query}))
                body = response.json()
                if response.status_code != 200:
                    detail = body.get('detail')
                    raise ValueError(detail if isinstance(detail, str) else '歌曲操作参数无效。')
                return body['data']

        async def refresh():
            try:
                value = await call('GET')
                title = value.get('current_title')
                playback.set_text(f'正在播放：{title}' if title else
                    f'正在获取：{value["resolving"]}' if value.get('resolving') else
                    '已取消歌曲，正在等待当前网络请求结束。' if value.get('cancelling') else '当前没有播放歌曲。')
                waiting = value.get('queued_titles', []) + value.get('pending_requests', [])
                queue.set_text('歌曲队列：\n' + '\n'.join(f'{i+1}. {s}' for i, s in enumerate(waiting)) if waiting else '歌曲队列：空')
                error.set_text(value.get('last_error', ''))
            except (httpx.HTTPError, ValueError, KeyError):
                playback.set_text('核心未连接，请先一键运行；已有音乐设置仍保留。')

        async def control(action):
            try:
                await call('POST', action, keyword.value if action == 'request' else '')
                if action == 'request':
                    keyword.value = ''
                await refresh()
            except (httpx.HTTPError, ValueError, KeyError) as failure:
                ui.notify(str(failure) if isinstance(failure, ValueError) else '核心未连接。', type='warning')
        with ui.row().classes('flex-wrap'):
            ui.button('加入歌曲队列', on_click=lambda: control('request'))
            ui.button('下一首', on_click=lambda: control('skip')).props('outline')
            ui.button('停止歌曲并清空歌曲队列', on_click=lambda: control('stop')).props('outline')
            ui.button('刷新歌曲状态', on_click=refresh).props('outline')
        ui.label('模拟弹幕可发送「点歌 歌曲链接或编号」。开启音乐工具后，普通对话也可交由大鲸鱼决定歌曲操作，面板随时接管。夜间请保持「夜间直播音频」启用。').classes('text-caption')
        ui.timer(2, refresh)

    def save(data):
        if limit.value is None or int(limit.value) != limit.value or not 1 <= limit.value <= 20:
            raise ValueError('歌曲队列上限需为 1–20 的整数。')
        if cooldown.value is None or not 0 <= cooldown.value <= 60:
            raise ValueError('点歌间隔需为 0–60 秒。')
        if any(widget.value is None or not 0 <= widget.value <= 1 for widget in (volume, duck)):
            raise ValueError('音乐音量与说话比例需为 0–1。')
        data.setdefault('choose_song', {}).update(enable=enabled.value, provider='netease',
            overlap_speech=True, queue_limit=int(limit.value), request_cooldown=cooldown.value,
            volume=volume.value, duck_ratio=duck.value, max_play_seconds=0, resume_after_cut=False,
            show_lyrics=False, song_path=str(Path.home() / '.local/share/dafeiyu/music'))
        data.setdefault('music_agent', {})['enable'] = autonomous.value

    return PageConfig(on_save=save)
