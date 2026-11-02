"""Compact brain page: provider settings, then two independent character cards."""
import asyncio

from nicegui import ui

from utils.character_memory import memory_settings, parse_replies
from utils.stage_settings import SMALL_PERSONA
from webui_app.helpers import common_textarea_handle, textarea_data_change
from webui_app.pages import PageConfig


def build_character_controls(config, common):
    widgets = {}
    with ui.card().classes('w-full'):
        with ui.expansion('模型接口与请求额度', icon='settings_ethernet').classes('w-full'):
            ui.label('当前接口供大鲸鱼主讲使用。修改后保存，停止并重新运行核心。')
            with ui.element('div').classes('dfy-grid w-full'):
                url = ui.input('API 地址', value=config.get('openai', 'api')).props('outlined')
                key = ui.input('API 密钥', password=True, password_toggle_button=True,
                    value=textarea_data_change(config.get('openai', 'api_key'))).props('outlined')
                key.is_secret = True
                current = config.get('chatgpt', 'model') or ''
                model = ui.select({current: current} if current else {}, value=current or None,
                    label='模型 ID', with_input=True, new_value_mode='add-unique').props('outlined')
                with ui.column().classes('justify-center'):
                    async def search_models():
                        search.disable()
                        try:
                            reply = await asyncio.to_thread(common.get_openai_models, url.value, key.value)
                            if reply['code'] != 200:
                                ui.notify(reply['msg'], type='negative')
                                return
                            from webui_app.pages.llm import merge_model_options
                            model.options, model.value = merge_model_options(reply['models'], model.value)
                            model.update()
                            ui.notify(f"找到 {len(reply['models'])} 个模型，没有生成回复。")
                        finally:
                            search.enable()
                    search = ui.button('搜索模型', on_click=search_models).props('outline')
                tokens = ui.number('最大输出 token', value=config.get('chatgpt', 'max_tokens'),
                                   min=1, max=32768, step=1).props('outlined')
                limit = ui.number('每次启动的模型请求上限', value=config.get('chatgpt', 'request_limit') or 1,
                                  min=1, max=1000, step=1).props('outlined')
            ui.label('请求额度按核心启动次数计，不是跨重启的账单限额；快捷回答不消耗模型请求。').classes('text-caption')

    with ui.element('div').classes('dfy-grid w-full'):
        for section, name, fallback in [('chatgpt', '大鲸鱼', ''), ('small_character', '小鲸鱼', SMALL_PERSONA)]:
            saved = config.get(section) or {}
            memory = memory_settings(saved.get('memory'))
            with ui.card().classes('w-full min-w-0'):
                ui.label(name).classes('text-h6')
                ui.label('当前主讲角色' if section == 'chatgpt' else '独立角色；自主发言与 QQ 尚未接入').classes('text-caption')
                preset = ui.textarea(f'{name}人设', value=saved.get('preset', fallback)).props('outlined rows=5').classes('w-full')
                with ui.expansion(f'{name} · 记忆与词库', icon='psychology').classes('w-full'):
                    enabled = ui.switch(f'{name}：短期记忆', value=memory['enabled'])
                    persist = ui.switch(f'{name}：重启后恢复记忆', value=memory['persist'])
                    turns = ui.number(f'{name}：上下文轮数', value=memory['max_turns'], min=1, max=50, step=1).props('outlined').classes('w-full')
                    ui.label('只把最近这些轮次带给模型，完整已保存问答继续留档。').classes('text-caption')
                    facts = ui.textarea(f'{name}：长期记忆词库', value=memory['facts'],
                        placeholder='逐行填写已经确认的设定、偏好或词条解释。').props('outlined rows=4 maxlength=6000').classes('w-full')
                    ui.label('长期词条由你维护；不会自动把观众弹幕当成事实。').classes('text-caption')
                    replies = ui.textarea(f'{name}：快捷回答',
                        value='\n'.join(f'{q} => {a}' for q, a in memory['quick_replies'].items()),
                        placeholder='一行一条，例如：晚安 => 晚安，明天见。').props('outlined rows=4').classes('w-full')
                    ui.label('精确匹配整句，命中后不调用模型；留空即关闭。').classes('text-caption')
                    probe = ui.input(f'{name}：本地匹配测试').props('outlined').classes('w-full')
                    probe.is_config_field = False
                    answer = ui.label('此测试不会调用模型或语音。')
                    def preview(editor=replies, question=probe, output=answer):
                        try:
                            result = parse_replies(editor.value).get(question.value.strip())
                            output.set_text(result or '未命中；实际聊天会继续原模型链路。')
                        except ValueError as error:
                            ui.notify(str(error), type='warning')
                    ui.button('本地匹配预览', on_click=preview).props('outline')
            widgets[section] = (preset, enabled, persist, turns, facts, replies)

    def save(data):
        validated = {}
        for section, (preset, enabled, persist, turns, facts, replies) in widgets.items():
            if turns.value is None or int(turns.value) != turns.value:
                raise ValueError('记忆轮数必须是整数。')
            validated[section] = memory_settings({'enabled': enabled.value, 'persist': persist.value,
                'max_turns': int(turns.value), 'facts': facts.value, 'quick_replies': parse_replies(replies.value)})
        for field, minimum, maximum in [(tokens, 1, 32768), (limit, 1, 1000)]:
            if field.value is None or int(field.value) != field.value or not minimum <= field.value <= maximum:
                raise ValueError('token 与请求上限必须为范围内的整数。')
        if not common.is_url_check(url.value):
            raise ValueError('请填写有效的 API 地址。')
        data.setdefault('openai', {}).update(api=url.value.strip(), api_key=common_textarea_handle(key.value))
        data['chatgpt'].update(model=model.value or '', max_tokens=int(tokens.value), request_limit=int(limit.value))
        for section, fields in widgets.items():
            data.setdefault(section, {}).update(preset=fields[0].value, memory=validated[section])
        data['small_character']['name'] = '小鲸鱼'

    return PageConfig(on_save=save)
