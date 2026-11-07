"""Revisioned configuration edits retain secrets and unknown provider settings."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading
import unicodedata
from urllib.parse import urlsplit

from utils.character_memory import memory_settings
from utils.config_write import write_config
from utils.broadcast_guard import BroadcastGuard

KEEP_SECRET = '__DAFEIYU_KEEP_SECRET__'
_SECRET_KEYS = {'key', 'apikey', 'password', 'passwd', 'secret', 'secretkey', 'appsecret',
                'cookie', 'cookies', 'token', 'accesstoken', 'refreshtoken', 'authorization',
                'musicu', 'clientsecret', 'accesskey', 'accesskeyid', 'secretid',
                'appkey', 'subscriptionkey', 'sendkey'}


class ConfigConflict(ValueError):
    pass


def secret_key(key):
    normalized = str(key).lower().replace('_', '').replace('-', '')
    return normalized in _SECRET_KEYS or normalized.endswith(('apikey', 'apikeys', 'password', 'secret', 'token', 'subscriptionkey', 'authcode'))


def _mask(value):
    if isinstance(value, list):
        return [KEEP_SECRET for _ in value]
    return KEEP_SECRET if value else deepcopy(value)


def redact(value):
    if isinstance(value, dict):
        return {key: _mask(item) if secret_key(key) else redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        try:
            parsed = urlsplit(value)
            if parsed.scheme in ('http', 'https', 'socks5') and (parsed.username or parsed.password or parsed.query):
                return KEEP_SECRET
        except ValueError:
            pass
    return deepcopy(value)


def merge_saved(old, incoming):
    if incoming == KEEP_SECRET or (isinstance(incoming, list) and incoming and all(x == KEEP_SECRET for x in incoming)):
        if old is None:
            raise ValueError('新字段不能使用已有密钥占位符。')
        return deepcopy(old)
    if isinstance(old, dict) and isinstance(incoming, dict):
        result = deepcopy(old)
        for key, value in incoming.items():
            result[key] = merge_saved(old.get(key), value)
        return result
    if isinstance(incoming, list):
        previous = old if isinstance(old, list) else []
        return [merge_saved(previous[index] if index < len(previous) else None, value)
                for index, value in enumerate(incoming)]
    return deepcopy(incoming)


def _provider_url(value):
    try:
        if not isinstance(value, str) or not value.strip() or len(value) > 2048 or value != value.strip():
            raise ValueError
        url = urlsplit(value)
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password
                or (url.scheme == 'http' and url.hostname not in ('127.0.0.1', 'localhost', '::1'))
                or url.query or url.fragment
                or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError
        _ = url.port
    except (TypeError, ValueError):
        raise ValueError('模型接口地址须为不含凭据、查询参数的 HTTPS 地址；HTTP 仅允许本机。') from None


def validate(config):
    if not isinstance(config, dict):
        raise ValueError('配置必须是 JSON 对象。')
    try:
        json.dumps(config, allow_nan=False)
    except (ValueError, TypeError):
        raise ValueError('配置只能包含有限数值和有效 JSON 数据。') from None
    safety = config.get('content_safety', {})
    if not isinstance(safety, dict):
        raise ValueError('content_safety 必须是对象。')
    for key in ('private_terms', 'blocked_terms', 'allowed_terms'):
        terms = safety.get(key, [])
        if (not isinstance(terms, list) or len(terms) > 4096
                or any(not isinstance(term, str) or not term.strip() or len(term) > 512
                       or not any(char.isalnum() for char in unicodedata.normalize('NFKC', term)) for term in terms)):
            raise ValueError(f'content_safety.{key} 必须是最多 4096 条字符串的数组，每条需含文字或数字且不超过 512 字符。')
    for section in ('chatgpt', 'small_character'):
        values = config.get(section, {})
        if not isinstance(values, dict):
            raise ValueError('角色配置必须是对象。')
        if 'preset' in values and not isinstance(values['preset'], str):
            raise ValueError('角色人设必须是文本。')
        for key in ('name', 'character_id', 'channel'):
            if key in values and not isinstance(values[key], str):
                raise ValueError('角色名称、身份和渠道必须是文本。')
        memory = values.get('memory')
        if memory is not None and not isinstance(memory, dict):
            raise ValueError('角色记忆配置必须是对象。')
        memory_settings(memory)
        if isinstance(memory, dict):
            for key in ('enabled', 'persist'):
                if key in memory and type(memory[key]) is not bool:
                    raise ValueError('记忆开关必须是布尔值。')
            if 'max_turns' in memory and type(memory['max_turns']) is not int:
                raise ValueError('记忆上下文轮数必须是整数。')
            if 'facts' in memory and not isinstance(memory['facts'], str):
                raise ValueError('长期记忆词库必须是文本。')
        if section == 'chatgpt':
            for key, minimum, maximum in [('max_tokens', 1, 32768), ('request_limit', 0, 1000)]:
                if key in values and (type(values[key]) is not int or not minimum <= values[key] <= maximum):
                    raise ValueError('模型 token 与请求限额必须在面板允许的整数范围内。')
    database = config.get('database', {})
    for section in ('game_agent', 'small_character'):
        autonomy = (config.get(section) or {}).get('autonomy', {})
        if not isinstance(autonomy, dict):
            raise ValueError('自主设置必须是对象。')
        if 'enabled' in autonomy and type(autonomy['enabled']) is not bool:
            raise ValueError('自主开关必须是布尔值。')
        if 'interval_seconds' in autonomy and (type(autonomy['interval_seconds']) is not int
                or not 1 <= autonomy['interval_seconds'] <= 300):
            raise ValueError('自主间隔须为1–300秒的整数。')
        if 'goal' in autonomy and (not isinstance(autonomy['goal'], str) or len(autonomy['goal']) > 2000):
            raise ValueError('自主目标最多2000字符。')
    live_tools = (config.get('game_agent') or {}).get('broadcast_tools', {})
    if not isinstance(live_tools, dict) or ('enable' in live_tools and type(live_tools['enable']) is not bool):
        raise ValueError('直播工具开关必须是布尔值。')
    initial_mix = live_tools.get('initial_mix', {})
    if not isinstance(initial_mix, dict) or any(type(v) is not int or not 0 <= v <= 100 for v in initial_mix.values()):
        raise ValueError('直播初始音量须为0–100的整数。')
    if not isinstance(database, dict) or not isinstance(database.get('path'), str) or not database['path'].strip():
        raise ValueError('需要保留有效的数据库路径。')
    stage = config.get('stage') or {}
    if not isinstance(stage, dict) or stage.get('cast', 'both') not in ('main', 'pet', 'both'):
        raise ValueError('出镜角色必须是 main、pet 或 both。')
    if len(str(stage.get('announcement', ''))) > 120:
        raise ValueError('直播公告最多 120 字符。')
    if not BroadcastGuard.from_config(config).check(str(stage.get('announcement', ''))).allowed:
        raise ValueError('直播公告含不公开内容，请先清空或修改公告。')
    if 'reactions' in stage and type(stage['reactions']) is not bool:
        raise ValueError('自动表情开关必须是布尔值。')
    values = config.get('openai') or {}
    if not isinstance(values, dict):
        raise ValueError('模型接口配置必须是对象。')
    if 'api_key' in values and (not isinstance(values['api_key'], list)
            or not all(isinstance(key, str) for key in values['api_key'])):
        raise ValueError('模型密钥须为文本列表。')
    if 'api' in values and not isinstance(values['api'], str):
        raise ValueError('模型接口地址必须是文本。')
    if values.get('api'):
        _provider_url(values['api'])
    backup = config.get('llm_failover', {})
    if (not isinstance(backup, dict) or backup.keys() - {'mode', 'api', 'api_key', 'model'}
            or backup.get('mode', 'off') not in ('off', 'auto', 'backup')):
        raise ValueError('模型备用模式须为 off、auto 或 backup。')
    if 'api' in backup:
        _provider_url(backup['api'])
    if 'model' in backup and (not isinstance(backup['model'], str) or not backup['model'].strip()
                              or len(backup['model']) > 160
                              or any(ord(char) < 32 or ord(char) == 127 for char in backup['model'])):
        raise ValueError('备用模型 ID 须为非空文本，最多 160 字符且不含控制字符。')
    if 'api_key' in backup and (not isinstance(backup['api_key'], str) or len(backup['api_key']) > 8192
                              or any(ord(char) < 32 or ord(char) == 127 for char in backup['api_key'])):
        raise ValueError('备用模型密钥须为文本，最多 8192 字符且不含控制字符。')
    webui = config.get('webui') or {}
    if not isinstance(webui, dict):
        raise ValueError('管理界面配置必须是对象。')
    if config.get('api_ip', '127.0.0.1') not in ('127.0.0.1', 'localhost') or webui.get('ip', '127.0.0.1') not in ('127.0.0.1', 'localhost'):
        raise ValueError('新主控与原核心当前仅允许本机绑定。')
    api_port, ui_port = config.get('api_port', 8082), webui.get('port', 8081)
    if any(type(port) is not int or not 1 <= port <= 65535 for port in (api_port, ui_port)) or api_port == ui_port:
        raise ValueError('核心和管理端口须为有效且不同的整数。')
    login = config.get('login') or {}
    if (not isinstance(login, dict) or ('enable' in login and type(login['enable']) is not bool)
            or login.get('enable')):
        raise ValueError('当前新主控是本机模式；启用旧 UMS 登录的配置请继续使用旧后台。')


class ConfigService:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.lock = threading.RLock()
        self.private()  # Never bypass a selected legacy login profile.

    def private(self):
        value = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('配置必须是 JSON 对象。')
        validate(value)  # Recheck externally edited profiles before each capability uses them.
        return value

    def _revision(self):
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def public(self):
        with self.lock:
            raw = self.path.read_bytes()
            value = json.loads(raw)
            return {'revision': hashlib.sha256(raw).hexdigest(), 'config': redact(value)}

    def update(self, revision, incoming):
        with self.lock:
            if revision != self._revision():
                raise ConfigConflict('配置已被其他页面修改，请重新载入后再保存。')
            if not isinstance(incoming, dict):
                raise ValueError('配置必须是 JSON 对象。')
            previous = self.private()
            merged = merge_saved(previous, incoming)
            validate(merged)
            if merged.get('database', {}).get('path') != previous.get('database', {}).get('path'):
                raise ValueError('当前配置不能直接切换数据库；请恢复到新目录后通过启动参数选择恢复配置。')
            write_config(self.path, merged)
            return self.public()

    def scrub(self, value):
        """Prevent current configuration secrets from reappearing in old log text."""
        secrets = []

        def gather(item, sensitive=False):
            if isinstance(item, dict):
                for key, part in item.items():
                    gather(part, sensitive or secret_key(key))
            elif isinstance(item, list):
                for part in item:
                    gather(part, sensitive)
            elif sensitive and isinstance(item, str) and len(item) >= 4:
                secrets.append(item)
            elif isinstance(item, str):
                try:
                    parsed = urlsplit(item)
                    if parsed.scheme in ('http', 'https', 'socks5') and (parsed.username or parsed.password or parsed.query):
                        secrets.append(item)
                except ValueError:
                    pass

        gather(self.private())

        def clean(item):
            if isinstance(item, str):
                for secret in sorted(secrets, key=len, reverse=True):
                    item = item.replace(secret, '[已隐藏凭据]')
                return item
            if isinstance(item, list):
                return [clean(part) for part in item]
            if isinstance(item, dict):
                return {key: _mask(part) if secret_key(key) else clean(part) for key, part in item.items()}
            return item

        return clean(value)
