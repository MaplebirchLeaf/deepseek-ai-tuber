"""Local operator music controls, separate from chat and model tools."""
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from utils.local_api import operator_request


class SongControl(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['request', 'skip', 'stop']
    keyword: str = Field(default='', max_length=120)


def register_song_api(app, handle):
    @app.get('/music/status')
    def status(request: Request):
        operator_request(request)
        return {'code': 200, 'data': handle.song_requests.status()}

    @app.post('/music/control')
    def control(request: Request, data: SongControl):
        operator_request(request, write=True)
        try:
            result = (handle.song_requests.request(data.keyword) if data.action == 'request'
                      else handle.song_requests.control(data.action))
            return {'code': 200, 'data': result}
        except (ValueError, RuntimeError) as error:
            raise HTTPException(409, str(error)) from None
