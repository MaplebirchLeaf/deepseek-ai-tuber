"""Local skin controls inside the existing Live2D card."""
import os

from nicegui import run, ui

from utils.live2d_assets import (
    MODEL_DIR, PERFORMANCES, effect_payload as _effect_payload, model_profile, whale_profile,
)
from utils.stage_settings import CAST_OPTIONS, DEFAULT_ANNOUNCEMENT
from webui_app.pages import PageConfig


def build_local_model_controls(common, config=None):
    if os.environ.get('LUNA_LINUX_LIPSYNC') != '1' or not MODEL_DIR.is_dir():
        return PageConfig()

    settings = (config.get('stage') or {}) if config else {}
    cast = settings.get('cast', 'both')
    with ui.card().classes('w-full'):
        ui.label('直播画面')
        cast_select = ui.select(CAST_OPTIONS, value=cast if cast in CAST_OPTIONS else 'both', label='出镜角色')
        announcement = ui.input(label='直播公告', value=settings.get('announcement', DEFAULT_ANNOUNCEMENT)).props('maxlength=120').classes('w-full')
        reactions = ui.switch('自动表情与状态反馈', value=settings.get('reactions', True))
        ui.label('保存配置后画面自动更新，无需重启核心；小鲸鱼始终位于右下角，公告留空可关闭。')
    page = PageConfig(mapping={'stage': {
        'cast': (cast_select, 'str'), 'announcement': (announcement, 'str'),
        'reactions': (reactions, 'bool'),
    }})
    catalogs = {}
    labels = {'main': '大鲸鱼', 'pet': '小鲸鱼'}
    for actor_id, profile in [('main', model_profile), ('pet', whale_profile)]:
        try:
            catalogs[actor_id] = profile()['LocalControls']
        except (OSError, ValueError, KeyError) as error:
            ui.label(f'{labels[actor_id]}清单不可用：{error}')
    if not catalogs:
        return page

    async def send(kind, name=''):
        try:
            payload = _effect_payload(catalogs, actor.value, kind, name)
        except ValueError as error:
            ui.notify(str(error), type='warning')
            return
        sent = await run.io_bound(common.notify_stage, 'http://127.0.0.1:5500', '/effect', payload)
        ui.notify('控制已发送，请在公皮画面查看效果' if sent else '舞台服务未连接，请先启动本机画面服务',
                  type='positive' if sent else 'negative')

    with ui.card().classes('w-full'):
        ui.label('双角色：本机动作与表情')
        ui.label('请先打开公皮画面，等左上角显示「已就绪」再操作。控制只作用于所选角色；动作播放一次。')
        ui.label('自动状态随播放、思考和互动变化；手动控制优先，「恢复模型默认」可交回自动表演。')
        ui.label('画面服务随「一键运行」启动；请先启动本地核心。')
        ui.link('打开公皮控制画面', 'http://127.0.0.1:12345/Live2D/index.html?model=DeepSeekChan', new_tab=True)
        with ui.row():
            ui.link('竖屏预览（含右下角小鲸鱼）', 'http://127.0.0.1:12345/Live2D/stage-portrait.html', new_tab=True)
            ui.link('横屏预览（含右下角小鲸鱼）', 'http://127.0.0.1:12345/Live2D/stage-landscape.html', new_tab=True)
        ui.label('大鲸鱼与小鲸鱼是两个独立角色；素材说明见下方。')
        with ui.expansion('素材来源与署名（不进入直播画面）'):
            ui.label('公开使用时，把相应模型署名复制到直播间简介或作品说明；小鲸鱼的商业使用权限仍待确认。')
            credit = ui.textarea(label='直播简介署名', value=(
                'DeepSeek-chan（显示名：大鲸鱼）：神宫凉子（原画及拆分）、霓虹猫_NeonNeko（Live2D 建模）；来源：神宫凉子免费配布模型。\n'
                '小鲸鱼 / DS 鲸鱼娘：上善无形（角色原作「溟月」）、ZipZipPipe（二次设计）、氵六青（Live2D）；'
                '来源：https://github.com/A8Chann/dsh-pet-live2d/tree/053f0837284c4997634842e77906c083b060f9d1/dsh-live2d-pet/pets/ds-whale-girl ；'
                '许可：CC BY-NC-SA 4.0 https://creativecommons.org/licenses/by-nc-sa/4.0/ 。'
                '模型内容未改动，仅调整显示布局与入口别名。'
            )).props('readonly').classes('w-full')
            credit.is_config_field = False
        first_actor = next(iter(catalogs))
        actor = ui.select({key: labels[key] for key in catalogs}, value=first_actor, label='控制角色').style('min-width:260px')
        actor.is_config_field = False
        expressions = [entry['name'] for entry in catalogs[first_actor]['expressions']]
        motions = [entry['name'] for entry in catalogs[first_actor]['motions']]
        with ui.row().classes('items-center'):
            expression = ui.select(expressions, value='脸红' if '脸红' in expressions else None, label='本机表情').style('min-width:200px')
            expression.is_config_field = False
            ui.button('应用表情', on_click=lambda: send('expression', expression.value))
            ui.button('取消该表情', on_click=lambda: send('clear', expression.value)).props('outline')
        with ui.row().classes('items-center'):
            motion = ui.select(motions, value='默认手切举手' if '默认手切举手' in motions else next(iter(motions), None), label='本机动作').style('min-width:200px')
            motion.is_config_field = False
            ui.button('播放动作', on_click=lambda: send('motion', motion.value))
        with ui.row().classes('items-center'):
            performance = ui.select(PERFORMANCES, value='welcome', label='表演状态').style('min-width:200px')
            performance.is_config_field = False
            ui.button('预览表演', on_click=lambda: send('performance', performance.value))
        ui.button('恢复模型默认', on_click=lambda: send('reset'))

        def change_actor():
            selected = catalogs[actor.value]
            for field, key in [(expression, 'expressions'), (motion, 'motions')]:
                options = [entry['name'] for entry in selected[key]]
                field.set_options(options, value=next(iter(options), None))

        actor.on_value_change(change_actor)
    return page
