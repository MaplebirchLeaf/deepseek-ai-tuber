"""Authenticated Python capabilities behind the Go controller."""
import hmac
from pathlib import Path
import sqlite3
from typing import Literal

from fastapi import Depends, FastAPI, Header, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from starlette.exceptions import HTTPException

from project_paths import ROOT
from .config_service import ConfigConflict, ConfigService
from .local_tools import LocalTools
from .storage_service import PreviewConflict, StorageService


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ConfigUpdate(Input):
    revision: str = Field(min_length=1, max_length=128)
    config: dict


class Archive(Input):
    archive_path: str = Field(min_length=1, max_length=4096)


class Restore(Archive):
    destination: str = Field(min_length=1, max_length=4096)


class Preview(Input):
    category: Literal['log', 'chat', 'exchange', 'speech', 'archive']
    days: StrictInt = Field(ge=0, le=36500)


class Clean(Input):
    token: str = Field(min_length=1, max_length=128)
    confirm: StrictBool


class StageControl(Input):
    actor: Literal['main', 'pet']
    kind: Literal['expression', 'clear', 'motion', 'performance', 'reset']
    name: str = Field(default='', max_length=256)


class AudioControl(Input):
    action: Literal['quiet', 'restore']


class ObsPreview(Input):
    enabled: StrictBool


class OpenFilmControl(Input):
    action: Literal['open', 'stop']


class Credential(Input):
    value: str = Field(min_length=1, max_length=16384)


def create_app(config_path, token, *, root=ROOT, state_dir=None, tools=None):
    if not isinstance(token, str) or len(token) < 16:
        raise ValueError('能力服务需要独立环境令牌。')
    config = ConfigService(config_path)
    storage = StorageService(config, root, state_dir or Path.home() / '.local/share/dafeiyu')
    local = tools or LocalTools(config)

    def authorize(x_dafeiyu_worker_token: str = Header(default='')):
        if not hmac.compare_digest(x_dafeiyu_worker_token.encode(), token.encode()):
            raise HTTPException(403, '能力服务认证失败。')

    app = FastAPI(title='Dafeiyu Python capabilities', docs_url=None, redoc_url=None,
                  openapi_url=None, dependencies=[Depends(authorize)])
    app.state.config_service, app.state.storage_service, app.state.local_tools = config, storage, local

    def ok(data):
        return {'code': 200, 'data': data}

    @app.exception_handler(HTTPException)
    async def http_error(_request, error):
        return JSONResponse({'code': error.status_code, 'message': str(error.detail)}, status_code=error.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        return JSONResponse({'code': 422, 'message': '请求字段或类型无效。'}, status_code=422)

    @app.exception_handler(Exception)
    async def failed(_request, error):
        if isinstance(error, (ConfigConflict, PreviewConflict, FileExistsError)):
            code, message = 409, str(error)
        elif isinstance(error, FileNotFoundError):
            code, message = 404, '所选本机文件或能力尚未准备好。'
        elif isinstance(error, ValueError):
            code, message = 400, str(error)
        elif isinstance(error, (OSError, sqlite3.Error, RuntimeError)):
            code, message = 503, '本机能力暂不可用，请检查对应服务和依赖。'
        else:
            code, message = 500, '能力服务内部错误，原数据保留。'
        try:
            message = config.scrub(message)
        except (OSError, ValueError, TypeError):
            message = '当前配置不可读取，请检查已保存的配置文件；原数据保留。'
        return JSONResponse({'code': code, 'message': message}, status_code=code)

    # Known failures should not propagate through ServerErrorMiddleware in tests
    # or be logged by ASGI servers with request payloads.
    for error_type in (ValueError, OSError, sqlite3.Error, RuntimeError):
        app.add_exception_handler(error_type, failed)

    @app.get('/api/health')
    def health():
        return ok({'service': 'dafeiyu-python-worker', 'status': 'ok'})

    @app.get('/api/config')
    def get_config():
        return ok(config.public())

    @app.put('/api/config')
    def put_config(body: ConfigUpdate):
        return ok(config.update(body.revision, body.config))

    @app.get('/api/records')
    def records(kind: Literal['chat', 'exchange', 'log'] = 'chat', limit: int = Query(default=100, ge=1, le=400)):
        return ok(storage.records(kind, limit))

    @app.post('/callback')
    def callback(body: dict):
        return ok(storage.callback(body))

    @app.get('/api/memory')
    def memory():
        return ok(storage.status())

    @app.post('/api/memory/backup')
    def backup():
        return ok(storage.backup())

    @app.post('/api/memory/export')
    def export():
        return ok(storage.export())

    @app.post('/api/memory/inspect')
    def inspect(body: Archive):
        return ok(storage.inspect(body.archive_path))

    @app.post('/api/memory/restore')
    def restore(body: Restore):
        return ok(storage.restore(body.archive_path, body.destination))

    @app.post('/api/storage/collect')
    def collect():
        return ok(storage.collect())

    @app.post('/api/storage/preview')
    def preview(body: Preview):
        return ok(storage.preview(body.category, body.days))

    @app.post('/api/storage/clean')
    def clean(body: Clean):
        return ok(storage.clean(body.token, body.confirm))

    @app.get('/api/models/catalog')
    def catalog():
        return ok(local.catalog())

    @app.post('/api/stage/control')
    def stage(body: StageControl):
        return ok(local.stage_control(body.actor, body.kind, body.name))

    @app.get('/api/audio/status')
    def audio_status():
        return ok(local.audio_status())

    @app.post('/api/audio/control')
    async def audio_control(body: AudioControl):
        return ok(await local.audio_control(body.action))

    @app.get('/api/obs/status')
    async def obs_status():
        return ok(await local.obs_status())

    @app.post('/api/obs/preview')
    async def obs_preview(body: ObsPreview):
        return ok(await local.obs_preview(body.enabled))

    @app.post('/api/openfilm/control')
    def openfilm(body: OpenFilmControl):
        return ok(local.openfilm(body.action))

    @app.get('/api/music/credential')
    def credential_status():
        return ok(local.credential_status())

    @app.put('/api/music/credential')
    def save_credential(body: Credential):
        return ok(local.save_credential(body.value))

    @app.post('/api/providers/models')
    def provider_models():
        return ok(local.provider_models())

    return app
