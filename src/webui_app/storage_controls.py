"""Local SQLite overview and explicit preview/confirm cleanup."""
import json
import sqlite3
from pathlib import Path
import uuid

from nicegui import run, ui

from utils.memory_transfer import export_memories
from utils.runtime_store import get_store
from webui_app.chat_log import chat_log
from webui_app.state import state

LABELS = {'log': '运行日志', 'chat': '后台聊天记录', 'exchange': '问答原文',
          'speech': '生成的临时语音及索引', 'archive': '历史日志归档（原文件保留）'}


def build_storage_controls(card_css, *, config_path=None, dirty_guard=None):
    store = get_store()
    if store is None:
        return
    plan = None
    confirmed_plan = None
    with ui.card().style(card_css):
        ui.label('本地记录与媒体管理').style('font-size:16px;font-weight:600;')
        ui.label(f'数据库：{store.db_file}').classes('text-caption break-all')
        ui.label('记录统一入库，媒体保留文件索引。只手动清理；积分、礼物、歌曲、视频作品和模型受保护。')
        summary = ui.label('正在读取统计…').style('white-space:pre-wrap;')

        async def refresh():
            stats = await run.io_bound(store.stats)
            record_text = '；'.join(f'{LABELS[kind]} {count} 条' for kind, count in stats['records'].items()) or '暂无记录'
            media_text = '；'.join(f"{'受保护素材' if protected else '临时语音'} {count} 个（{size/1048576:.1f} MiB）"
                                   for protected, count, size in stats['media']) or '暂无索引'
            summary.set_text(f"数据库：{stats['database_bytes']/1024:.1f} KiB\n"
                             f"{record_text}\n{media_text}\n历史归档：{stats['archives']} 份；原始业务表受保护。")
            counts = await run.io_bound(store.memory_counts)
            memory_summary.set_text('已保存的记忆轮次：' + ('；'.join(
                f"{'大鲸鱼' if role == 'main' else '小鲸鱼' if role == 'pet' else role} / {channel}：{count}"
                for role, channel, count in counts) or '暂无；完成对话后写入。'))

        memory_summary = ui.label('正在读取记忆统计…')

        async def backup():
            target = Path.home() / '.config/dafeiyu/backups' / f'events-{uuid.uuid4().hex}.db'
            try:
                await run.io_bound(store.backup, target)
                ui.notify(f'数据库快照已保存：{target}')
            except (OSError, sqlite3.Error) as error:
                ui.notify(f'备份失败：{type(error).__name__}，原数据保留。', type='negative')

        async def export_memory():
            if dirty_guard is not None and dirty_guard.count():
                ui.notify('请先保存人设与记忆配置，再导出记忆包。', type='warning')
                return
            if state.running_flag:
                ui.notify('请先停止主播核心，再导出同一时间点的记忆包。', type='warning')
                return
            export_button.disable()
            target = Path.home() / '.local/share/dafeiyu/memory-backups' / f'memories-{uuid.uuid4().hex}.zip'
            try:
                await run.io_bound(export_memories, config_path, target)
                ui.notify(f'两角色记忆包已保存：{target}', timeout=15000)
            except (OSError, ValueError, sqlite3.Error) as error:
                ui.notify(f'记忆导出失败：{type(error).__name__}，原数据保留。', type='negative')
            finally:
                if not export_button.is_deleted:
                    export_button.enable()

        async def collect():
            scan_button.disable()
            try:
                await run.io_bound(store.collect)
                await refresh()
                ui.notify('登记和归档完成，原文件未删除')
            except (OSError, sqlite3.Error) as error:
                ui.notify(f'扫描失败：{type(error).__name__}，原文件未删除', type='negative')
            finally:
                if not scan_button.is_deleted:
                    scan_button.enable()

        with ui.row():
            ui.button('刷新数据统计', on_click=refresh).props('outline')
            ui.button('备份数据库', on_click=backup).props('outline')
            export_button = ui.button('导出两角色记忆包', on_click=export_memory).props('outline')
            export_button.set_enabled(config_path is not None)
            scan_button = ui.button('登记媒体与归档旧日志', on_click=collect).props('outline')
        ui.label('记忆包包含已保存的人设、词库和完整数据库，不含原媒体及当前接口配置。历史记录可能含私人内容，请私下保管。').classes('text-caption')
        with ui.row().classes('items-center'):
            category = ui.select(LABELS, value='log', label='清理类型').style('min-width:260px;')
            days = ui.number('保留最近天数（0 为全部旧记录）', value=30, min=0, step=1).style('min-width:280px;')
            category.is_config_field = days.is_config_field = False
        details = ui.code('请先预览。不会自动删除。', language='json').style('max-height:320px;overflow:auto;width:100%;')

        with ui.dialog() as dialog, ui.card().style('max-width:560px;'):
            ui.label('确认删除所预览的数据？').style('font-weight:600;')
            warning = ui.label()
            ui.label('这是不可恢复的删除。临时语音会同时删除文件；历史归档的原件不会跟随删除。')
            with ui.row():
                ui.button('取消清理', on_click=dialog.close).props('flat')

                async def remove():
                    nonlocal plan, confirmed_plan
                    if state.running_flag:
                        ui.notify('请先停止主播核心', type='warning'); dialog.close(); return
                    confirm.disable()
                    try:
                        if confirmed_plan is None:
                            raise ValueError('请重新预览')
                        result = await run.io_bound(store.clean, confirmed_plan)
                        if confirmed_plan['category'] == 'chat':
                            chat_log.reload_history()
                        ui.notify(f"已清理 {result['deleted']} 条，未扩大到预览后的新记录")
                        await refresh()
                    except (ValueError, OSError, sqlite3.Error) as error:
                        ui.notify(f'清理未完成：{error}。请重新预览核对；文件操作失败时可能已完成部分删除。', type='negative')
                    finally:
                        plan = None
                        confirmed_plan = None
                        dialog.close()
                        confirm.enable()

                confirm = ui.button('确认删除预览范围', on_click=remove, color='negative')

        async def preview():
            nonlocal plan
            try:
                if days.value is None or int(days.value) != days.value:
                    raise ValueError('请输入整数天数')
                plan = await run.io_bound(store.preview, category.value, int(days.value))
                details.content = json.dumps({'类型': LABELS[plan['category']], '数量': plan['count'],
                                              '样例（最多20条）': plan['samples'], '有效期': '10分钟'}, ensure_ascii=False, indent=2)
                delete_button.set_enabled(bool(plan['count']))
            except (ValueError, OSError, sqlite3.Error) as error:
                plan = None
                delete_button.disable()
                ui.notify(str(error), type='negative')

        def ask():
            nonlocal confirmed_plan
            if plan is None:
                return
            if state.running_flag:
                ui.notify('请先停止主播核心', type='warning'); return
            confirmed_plan = dict(plan)
            warning.set_text(f"{LABELS[plan['category']]}：{plan['count']} 条。仅限刚才的预览范围。")
            dialog.open()

        with ui.row():
            ui.button('预览清理范围', on_click=preview)
            delete_button = ui.button('删除所预览的数据…', on_click=ask, color='negative')
            delete_button.disable()
        ui.timer(0.1, refresh, once=True)
