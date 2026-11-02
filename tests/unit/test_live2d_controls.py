"""Operator controls keep effects scoped to the selected actor."""
import asyncio
from types import SimpleNamespace

import pytest
from nicegui import Client, core
from nicegui.page import page

from webui_app import live2d_controls as controls


CATALOGS = {
    'main': {'expressions': [{'name': '脸红'}], 'motions': [{'name': '举手'}]},
    'pet': {'expressions': [{'name': '开心兴奋'}], 'motions': [{'name': '自拍'}]},
}


def test_effect_commands_validate_actor_and_selected_catalog():
    assert controls._effect_payload(CATALOGS, 'pet', 'motion', '自拍') == {
        'name': 'live2d:motion:自拍', 'actor': 'pet'}
    assert controls._effect_payload(CATALOGS, 'main', 'clear', '脸红') == {
        'name': 'live2d:clear:脸红', 'actor': 'main'}
    assert controls._effect_payload(CATALOGS, 'pet', 'performance', 'welcome')['actor'] == 'pet'
    for actor, kind, name in [('main', 'motion', '自拍'), ('both', 'reset', ''),
                              ('pet', 'performance', 'unknown'), ('pet', 'clear', '脸红')]:
        with pytest.raises(ValueError):
            controls._effect_payload(CATALOGS, actor, kind, name)


def test_role_switch_updates_choices_without_config_fields(tmp_path, monkeypatch):
    monkeypatch.setenv('LUNA_LINUX_LIPSYNC', '1')
    monkeypatch.setattr(controls, 'MODEL_DIR', tmp_path)
    monkeypatch.setattr(controls, 'model_profile', lambda: {'LocalControls': CATALOGS['main']})
    monkeypatch.setattr(controls, 'whale_profile', lambda: {'LocalControls': CATALOGS['pet']})
    monkeypatch.setattr(controls.ui, 'notify', lambda *a, **kw: None)
    sent = []
    common = SimpleNamespace(notify_stage=lambda *args: sent.append(args) or True)

    async def inline(function, *args):
        return function(*args)

    monkeypatch.setattr(controls.run, 'io_bound', inline)
    client = Client(page('/live2d-controls-test'))
    try:
        with client:
            form = controls.build_local_model_controls(common)
        fields = {getattr(el, 'label', None): el for el in client.elements.values()}
        fields['控制角色'].value = 'pet'
        assert fields['本机动作'].options == ['自拍']
        assert fields['本机表情'].options == ['开心兴奋']
        for label in ('控制角色', '本机动作', '本机表情', '表演状态'):
            assert fields[label].is_config_field is False
        assert set(form.mapping) == {'stage'}
        button = next(el for el in client.elements.values() if getattr(el, 'text', '') == '播放动作')
        click = next(iter(button._event_listeners.values())).handler
        async def invoke():
            monkeypatch.setattr(core, 'loop', asyncio.get_running_loop())
            with client:
                click(None)
                await asyncio.sleep(0)

        asyncio.run(invoke())
        assert sent[-1][-1] == {'name': 'live2d:motion:自拍', 'actor': 'pet'}
    finally:
        client.delete()
