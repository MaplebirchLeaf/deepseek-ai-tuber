"""Small adapters around existing local tools; no model or playback instance."""
import asyncio
import os
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from utils.live2d_assets import effect_payload, model_profile, whale_profile


class LocalTools:
    def __init__(self, config):
        self.config = config

    def catalog(self):
        result = {}
        for actor, load in [('main', model_profile), ('pet', whale_profile)]:
            try:
                result[actor] = load()['LocalControls']
            except (OSError, ValueError, KeyError):
                result[actor] = {'expressions': [], 'motions': [], 'error': '本机模型清单不可用，请检查模型目录与授权记录。'}
        return result

    def stage_control(self, actor, kind, name):
        payload = effect_payload(self.catalog(), actor, kind, name)
        base = self.config.private().get('web_captions_printer', {}).get('api_ip_port') or 'http://127.0.0.1:5500'
        parsed = urlsplit(base)
        if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost')
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ('', '/')):
            raise ValueError('舞台控制地址必须是本机 HTTP 服务。')
        url = base.rstrip('/') + '/effect?' + urlencode(payload)
        try:
            with build_opener(ProxyHandler({})).open(Request(url), timeout=3) as response:
                if response.status != 200:
                    raise RuntimeError('舞台控制未成功。')
                response.read(4096)
        except OSError:
            raise RuntimeError('舞台服务未连接，请先启动本机画面。') from None
        return {'sent': True, 'actor': actor, 'kind': kind, 'name': name}

    def audio_status(self):
        from tools.stream_audio import status
        return status()

    async def audio_control(self, action):
        from tools.stream_audio import enable, restore
        from tools.obs_local import OBS, sync_audio_source
        from websockets.exceptions import WebSocketException
        result = await asyncio.to_thread({'quiet': enable, 'restore': restore}[action])
        quiet = action == 'quiet'
        if quiet:
            os.environ['PULSE_SINK'] = 'dafeiyu_stream'
        elif os.environ.get('PULSE_SINK') == 'dafeiyu_stream':
            os.environ.pop('PULSE_SINK')
        try:
            async with OBS() as obs:
                await sync_audio_source(obs, quiet)
            return {**result, 'obs_synced': True}
        except (OSError, RuntimeError, TimeoutError, WebSocketException):
            return {**result, 'obs_synced': False,
                    'warning': '声音路由已保存；OBS 未连接或未选 DFYLocal，请核对声音源。'}

    async def obs_status(self):
        from tools.obs_local import OBS
        async with OBS() as obs:
            stream = await obs.call('GetStreamStatus')
            record = await obs.call('GetRecordStatus')
            return {'connected': True, 'streaming': bool(stream.get('outputActive')),
                    'recording': bool(record.get('outputActive'))}

    async def obs_preview(self, enabled):
        from tools.obs_local import OBS, set_preview
        async with OBS() as obs:
            return {'enabled': await set_preview(obs, enabled)}

    def openfilm(self, action):
        from utils.openfilm import open_editor, stop_editor
        return {'url': open_editor()} if action == 'open' else {'stopped': stop_editor()}

    def credential_status(self):
        from utils.netease_music import credential_status
        return credential_status()

    def save_credential(self, value):
        from utils.netease_music import save_music_u
        return save_music_u(value)

    def provider_models(self):
        from utils.common import Common
        config = self.config.private()
        values = config.get('openai') or {}
        url = values.get('api') or ''
        if not url:
            raise ValueError('请先保存无凭据或查询参数的 HTTP(S) 模型地址。')
        keys = values.get('api_key') or []
        result = Common().get_openai_models(url, '\n'.join(keys))
        if result.get('code') != 200:
            raise RuntimeError('模型列表查询失败，请核对已保存的接口与密钥。')
        return {'models': result['models']}
