"""Shared loopback and browser-origin checks for local broadcaster controls."""
from fastapi import HTTPException, Request
from starlette.middleware.cors import CORSMiddleware


LOOPBACK_HOSTS = ('127.0.0.1', '::1')


def control_origins(config):
    origins = set()
    for host, port in ((config.get('webui', 'ip'), config.get('webui', 'port')),
                       (config.get('api_ip'), config.get('api_port'))):
        if host in ('0.0.0.0', '::', '', None):
            host = '127.0.0.1'
        if host not in (*LOOPBACK_HOSTS, 'localhost') or type(port) is not int or not 1 <= port <= 65535:
            continue
        host = f'[{host}]' if host == '::1' else host
        origins.add(f'http://{host}' + (f':{port}' if port != 80 else ''))
    return sorted(origins)


def stage_origins(config):
    port = config.get('live2d', 'port')
    if type(port) is not int or not 1 <= port <= 65535:
        return []
    suffix = f':{port}' if port != 80 else ''
    return [f'http://{host}{suffix}' for host in ('127.0.0.1', 'localhost', '[::1]')]


class CoreCORSMiddleware:
    """The configured stage receives only the music-status GET permission."""
    def __init__(self, app, config):
        controls = control_origins(config)
        self.controls = CORSMiddleware(app, allow_origins=controls, allow_credentials=False,
            allow_methods=['GET', 'POST'], allow_headers=['Content-Type', 'X-Dafeiyu-Operator'])
        self.status = CORSMiddleware(app, allow_origins=controls + stage_origins(config),
            allow_credentials=False, allow_methods=['GET'])

    async def __call__(self, scope, receive, send):
        cors = self.status if scope.get('path') == '/music/status' else self.controls
        await cors(scope, receive, send)


def configure_socket_origins(config, engineio_server):
    origins = control_origins(config)
    # Engine.IO treats [] as "disable origin validation", not an empty allowlist.
    engineio_server.cors_allowed_origins = origins if origins else lambda origin: False


def operator_request(request, *, write=False, allowed_origins=None):
    if not request.client or request.client.host not in LOOPBACK_HOSTS:
        raise HTTPException(403, '本地控制仅允许本机请求。')
    if not write:
        return
    origin = request.headers.get('Origin')
    if allowed_origins is None:
        # Runtime/music/game controls keep their server-side operator contract.
        denied = origin is not None or request.headers.get('X-Dafeiyu-Operator') != '1'
    else:
        # Existing server-side NiceGUI calls have no Origin header. Browser
        # origins come only from configured loopback endpoints, never Host or
        # forwarded headers supplied by the caller. "null" is not an origin.
        denied = origin is not None and origin not in allowed_origins
    if denied:
        raise HTTPException(403, '请通过本机管理面板操作。')


def local_api_dependency(config):
    def check(request: Request):
        if (request.method == 'GET' and request.url.path == '/music/status'
                and request.headers.get('Origin') in stage_origins(config)):
            operator_request(request)
            return
        operator_request(request, write=True, allowed_origins=control_origins(config))
    return check
