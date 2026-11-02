"""Operator controls are separate from viewer comments and model tool definitions."""
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict

from utils.local_api import operator_request


class GameControl(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['resume', 'pause', 'takeover', 'estop', 'reset']


def register_game_agent_api(app, handle):
    @app.get('/game/status')
    def game_status(request: Request):
        operator_request(request)
        state = dict(handle.game_agent.status())
        activity = getattr(handle, '_autonomy_state', {})
        state['autonomy'] = {key: activity.get(key) for key in ('turns', 'last_reason', 'last_actor')}
        state['autonomy']['small_brain_ready'] = getattr(handle, 'small_chatgpt', None) is not None
        config = getattr(handle, 'config', None)
        state['autonomy']['cast'] = config.get('stage', 'cast') if config is not None else None
        live_tools = getattr(handle.game_agent, 'live_tools', None)
        if live_tools is not None:
            state['broadcast'] = live_tools.status()
        return {'code': 200, 'data': state}

    @app.post('/game/control')
    def game_control(request: Request, control: GameControl):
        operator_request(request, write=True)
        try:
            state = handle.game_agent.control(control.action)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        if control.action != 'resume':
            handle.clear_queue('message_queue')
            handle.clear_queue('voice_tmp_path_queue')
            handle.stop_audio()
        return {'code': 200, 'data': state}
