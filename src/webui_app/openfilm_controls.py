"""On-demand video authoring entry in the original WebUI."""
import os

from nicegui import run, ui

from utils.openfilm import open_editor, stop_editor


def build_openfilm_controls(card_css):
    if os.environ.get('LUNA_LINUX_LIPSYNC') != '1':
        return
    with ui.card().style(card_css):
        ui.label('OpenFilm 视频素材制作').style('font-size:16px;font-weight:600;')
        ui.label('制作片头、等待画面或短视频。按需启动本机编辑器，使用自制测试模板。')
        ui.label('视频素材独立保存；生成语音、音乐、图片等在线服务需另行配置，本机测试不使用。')
        entry = ui.row()

        async def launch():
            button.disable()
            try:
                destination = await run.io_bound(open_editor)
                if not entry.is_deleted:
                    entry.clear()
                    with entry:
                        ui.link('进入 OpenFilm 编辑器', destination, new_tab=True)
            except (OSError, RuntimeError) as error:
                ui.notify(str(error), type='negative')
            finally:
                if not button.is_deleted:
                    button.enable()

        button = ui.button('准备并启动 OpenFilm', on_click=launch)

        async def stop():
            stop_button.disable()
            try:
                sent = await run.io_bound(stop_editor)
                if not entry.is_deleted:
                    entry.clear()
                ui.notify('停止请求已发送' if sent else '编辑器未运行')
            except (OSError, ValueError, RuntimeError) as error:
                ui.notify(str(error), type='negative')
            finally:
                if not stop_button.is_deleted:
                    stop_button.enable()

        stop_button = ui.button('停止 OpenFilm 编辑器', on_click=stop).props('outline')
        ui.label('启动后点击「进入编辑器」，在编辑器中预览和导出视频。')
