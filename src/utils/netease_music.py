"""网易云点歌：会员播放优先，歌曲缓存复用原播放器；不处理付费或试听限制。"""
import json
import http.client
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from utils.config_write import write_config
from utils.my_log import logger

SEARCH_COOLDOWN_SECONDS = 120
_search_blocked_until = 0.0
MIN_AUDIO_BYTES = 100_000
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
CREDENTIAL_FILE = Path.home() / '.config/dafeiyu/netease.json'
COOKIE_FILE = os.path.join('cookie', 'netease.txt')  # 兼容已有本地凭据，不回写仓库。
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com'}


class NeteaseError(RuntimeError):
    """可直接显示的错误；不包含 Cookie、签名地址或上游响应原文。"""


class NeteaseTrackUnavailable(NeteaseError):
    """One track lacks a full playable stream; other recommendations may work."""


class RecommendationDownload:
    """Cancel only the response owned by one recommendation, without waiting.

    urllib's HTTPResponse wraps its connection in fp.raw._sock. Check that
    shape before using it; never close unrelated sockets or hold the song lock
    while waiting on BufferedReader.close(). The reader closes its response.
    DNS/connect before open() returns remains subject to the original timeout.
    """
    def __init__(self):
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._response = self._socket = None

    def check(self):
        if self._stopped.is_set():
            raise NeteaseError('推荐曲下载已取消。')

    def cancel(self):
        self._stopped.set()
        with self._lock:
            owned = self._socket
        if owned is not None:
            try: owned.shutdown(socket.SHUT_RDWR)
            except OSError: pass

    def bind(self, response):
        owned = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
        if not isinstance(owned, socket.socket):
            raise NeteaseError('本机推荐下载连接暂不支持安全取消。')
        with self._lock:
            self._response, self._socket = response, owned
        if self._stopped.is_set():
            self.cancel()
            self.check()

    def release(self, response):
        with self._lock:
            if self._response is response:
                self._response = self._socket = None


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|\x00-\x1f]', '', str(name)).strip()[:120] or '未命名'


def _extract_music_u(value):
    text = str(value).strip()
    match = re.search(r'(?:^|[;\s])MUSIC_U[=\t ]+([^\s;]+)', text)
    token = match.group(1) if match else text
    if not token or len(token) > 8192 or not re.fullmatch(r'[A-Za-z0-9._~%+/=\-]+', token):
        raise NeteaseError('请填写 MUSIC_U 登录值，或包含 MUSIC_U 的 Cookie 文本。')
    return token


def _credential():
    path = Path(CREDENTIAL_FILE)
    if path.exists():
        try:
            return _extract_music_u(json.loads(path.read_text())['music_u']), 'protected'
        except (OSError, ValueError, KeyError, TypeError):
            raise NeteaseError('本机网易云登录配置无效，请重新保存。') from None
    try:
        text = Path(COOKIE_FILE).read_text(encoding='utf-8')
        # 旧文件必须明确包含 MUSIC_U；不把文件任意内容当作令牌。
        if re.search(r'(?:^|[;\s])MUSIC_U[=\t ]+', text):
            return _extract_music_u(text), 'legacy'
    except OSError:
        pass
    except UnicodeError:
        raise NeteaseError('旧网易云登录文件编码无效，请在面板重新保存。') from None
    return None, 'none'


def _read_music_u():
    return _credential()[0]


def credential_status():
    token, source = _credential()
    return {'configured': bool(token), 'source': source}


def save_music_u(value):
    token = _extract_music_u(value)
    path = Path(CREDENTIAL_FILE)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    write_config(path, {'music_u': token})
    return credential_status()


def _safe_url(url, authenticated=False):
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in str(url)):
        raise NeteaseError('网易云返回了无效播放地址。')
    try:
        value = urllib.parse.urlsplit(str(url))
    except ValueError:
        raise NeteaseError('网易云返回了无效播放地址。') from None
    host = value.hostname or ''
    allowed = host == 'music.163.com' or host == 'music.126.net' or host.endswith('.music.126.net')
    try:
        valid = value.port in (None, 443)
    except ValueError:
        valid = False
    if (value.scheme != 'https' or not allowed or not valid or value.username or value.password
            or (authenticated and host != 'music.163.com')):
        raise NeteaseError('网易云返回了不支持的播放地址，未发送登录凭据。')
    return str(url)


class _NeteaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        has_cookie = any(key.lower() == 'cookie' for key in request.headers)
        _safe_url(newurl, authenticated=has_cookie)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _http_get(url: str, headers: dict, timeout: int = 15, *, cancel=None) -> tuple[bytes, str]:
    has_cookie = any(key.lower() == 'cookie' for key in headers)
    _safe_url(url, authenticated=has_cookie)
    request = urllib.request.Request(url, headers=headers)
    try:
        if cancel is not None: cancel.check()
        with urllib.request.build_opener(_NeteaseRedirect()).open(request, timeout=timeout) as response:
            try:
                if cancel is not None: cancel.bind(response)
                length = response.headers.get('Content-Length')
                if length and int(length) > MAX_RESPONSE_BYTES:
                    raise NeteaseError('歌曲超过本地测试的大小上限。')
                if cancel is None:
                    content = response.read(MAX_RESPONSE_BYTES + 1)
                else:
                    content = bytearray()
                    while len(content) <= MAX_RESPONSE_BYTES:
                        cancel.check()
                        chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(content)))
                        cancel.check()
                        if not chunk: break
                        content.extend(chunk)
                    content = bytes(content)
                if len(content) > MAX_RESPONSE_BYTES:
                    raise NeteaseError('歌曲超过本地测试的大小上限。')
                return content, (response.headers.get('Content-Type') or '').lower()
            finally:
                if cancel is not None: cancel.release(response)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise NeteaseError('网易云拒绝访问，请重新登录或在官方客户端确认歌曲权限。') from None
        if error.code in (405, 429):
            raise NeteaseError('网易云请求受限，请稍后再试。') from None
        raise NeteaseError('网易云服务暂不可用，请稍后再试。') from None
    except (OSError, ValueError, http.client.HTTPException):
        if cancel is not None: cancel.check()
        raise NeteaseError('网易云网络请求失败，请检查连接后再试。') from None


def _head_is_audio(head: bytes) -> bool:
    return bool(head and (head.startswith(b'ID3') or
        (head[:1] == b'\xff' and len(head) > 1 and head[1] & 0xE0 == 0xE0) or
        head[:4] in (b'fLaC', b'OggS', b'RIFF') or len(head) >= 8 and head[4:8] == b'ftyp'))


def _audio_ok(content: bytes, content_type: str) -> bool:
    return 'text/html' not in content_type and len(content) >= MIN_AUDIO_BYTES and _head_is_audio(content[:16])


def is_valid_audio_file(path: str) -> bool:
    try:
        with open(path, 'rb') as handle:
            return MIN_AUDIO_BYTES <= os.path.getsize(path) <= MAX_RESPONSE_BYTES and _head_is_audio(handle.read(16))
    except OSError:
        return False


def _song_id(value):
    try:
        if isinstance(value, bool) or int(value) <= 0 or str(int(value)) != str(value):
            raise ValueError
        return int(value)
    except (ValueError, TypeError):
        raise NeteaseError('网易云歌曲编号无效。') from None


def _json_body(body):
    try:
        value = json.loads(body.decode('utf-8'))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, UnicodeError):
        raise NeteaseError('网易云响应格式无效，请稍后再试。') from None


def _account_url(song_id, headers, *, cancel=None):
    token = _read_music_u()
    if not token:
        raise NeteaseError('请先在本机保存网易云 MUSIC_U 登录凭据。')
    song_id = _song_id(song_id)
    auth_headers = {**headers, 'Cookie': f'MUSIC_U={token}; os=pc; appver=2.9.7'}
    body, _ = _http_get(f'https://music.163.com/api/song/enhance/player/url?ids=[{song_id}]&br=320000', auth_headers, 15,
                       **({'cancel': cancel} if cancel is not None else {}))
    data = _json_body(body)
    items = data.get('data') or []
    item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
    if data.get('code', 200) != 200:
        raise NeteaseError('账号没有该歌曲的完整播放权限，请在网易云确认登录和会员范围。')
    if item.get('code', 200) != 200:
        raise NeteaseTrackUnavailable('该歌曲暂时无法完整播放，请换一首歌曲。')
    if item.get('freeTrialInfo'):
        raise NeteaseTrackUnavailable('账号当前只能试听该歌曲，未加入播放队列。')
    if not item.get('url') or item.get('id', song_id) != song_id:
        raise NeteaseTrackUnavailable('账号没有该歌曲的完整播放权限，请在网易云确认登录和会员范围。')
    # 官方旧接口有时返回 HTTP CDN，仍只用同一地址的 HTTPS 传输。
    url = str(item['url'])
    if url.startswith('http://'):
        url = 'https://' + url[7:]
    return _safe_url(url)


def _download_audio(url, headers, timeout, *, cancel=None):
    # 播放 CDN 的签名地址不需要也不能携带账号 Cookie。
    content, content_type = _http_get(url, {'User-Agent': headers.get('User-Agent', HEADERS['User-Agent'])}, timeout,
                                    **({'cancel': cancel} if cancel is not None else {}))
    if not _audio_ok(content, content_type):
        raise NeteaseError('网易云未返回完整音频，未加入播放队列。')
    return content


def _account_audio(song_id, headers, timeout=30):
    return _download_audio(_account_url(song_id, headers), headers, timeout)


def _fetch_audio_bytes_logged_in(song_id, headers: dict, timeout: int = 30) -> bytes | None:
    try:
        return _account_audio(song_id, headers, timeout)
    except NeteaseError as error:
        logger.warning(f'[网易云] {error}')
        return None


def _fetch_audio_bytes(song_id, headers: dict, timeout: int = 30) -> bytes | None:
    try:
        if _read_music_u():
            return _account_audio(song_id, headers, timeout)
        return _download_audio(f'https://music.163.com/song/media/outer/url?id={_song_id(song_id)}.mp3', headers, timeout)
    except NeteaseError as error:
        logger.warning(f'[网易云] {error}')
        return None


def _search_songs(keyword: str, limit: int = 10) -> list[dict]:
    global _search_blocked_until
    keyword = str(keyword).strip()
    if not keyword or len(keyword) > 100:
        raise NeteaseError('歌名或歌手需为 1–100 个字符。')
    if time.monotonic() < _search_blocked_until:
        raise NeteaseError('网易云搜索正在冷却，请稍后再试。')
    url = ('https://music.163.com/api/search/get/web?type=1&offset=0&total=true'
           f'&limit={max(1, min(int(limit), 20))}&s={urllib.parse.quote(keyword)}')
    try:
        body, _ = _http_get(url, HEADERS, 12)
        data = _json_body(body)
        if data.get('code') in (405, 429):
            _search_blocked_until = time.monotonic() + SEARCH_COOLDOWN_SECONDS
            raise NeteaseError('网易云搜索受限，已暂停搜索两分钟。')
        if data.get('code', 200) != 200:
            raise NeteaseError('网易云搜索暂不可用，请稍后再试。')
        result = data.get('result')
        if not isinstance(result, dict):
            raise NeteaseError('网易云搜索响应格式已变化，请改用官方歌曲链接或编号。')
        songs = result.get('songs') or []
        if not isinstance(songs, list):
            raise NeteaseError('网易云搜索响应格式无效，请改用官方歌曲链接或编号。')
        return [song for song in songs if isinstance(song, dict)]
    except NeteaseError as error:
        if '请求受限' in str(error):
            _search_blocked_until = time.monotonic() + SEARCH_COOLDOWN_SECONDS
        raise


def search_netease_songs(keyword: str, limit: int = 10) -> list[dict]:
    try:
        return _search_songs(keyword, limit)
    except NeteaseError as error:
        logger.warning(f'[网易云搜索] {error}')
        return []


def _song_ids(song: dict, fallback: str = '未命名'):
    song_id = _song_id(song.get('id'))
    name = sanitize_filename(song.get('name', fallback))
    artists = song.get('artists') or song.get('ar') or []
    first_artist = artists[0] if isinstance(artists, list) and artists and isinstance(artists[0], dict) else {}
    artist = sanitize_filename(first_artist.get('name', '未知歌手'))
    return song_id, name, artist, f'{name} - {artist}'


def _download_candidate(song, save_dir, *, cancel=None):
    if cancel is not None: cancel.check()
    song_id, name, _, title = _song_ids(song)
    path = Path(save_dir).resolve() / f'{song_id}_{name}.mp3'
    account_url = _account_url(song_id, HEADERS, **({'cancel': cancel} if cancel is not None else {})) if _read_music_u() else None
    # 有账号时仍先检查完整播放权限，缓存命中不冒充会员验证。
    if is_valid_audio_file(str(path)):
        if cancel is not None: cancel.check()
        return str(path), title
    if cancel is None:
        content = (_download_audio(account_url, HEADERS, 30) if account_url else
                   _fetch_audio_bytes(song_id, HEADERS, 30))
    else:
        content = _download_audio(account_url or f'https://music.163.com/song/media/outer/url?id={song_id}.mp3',
                                  HEADERS, 30, cancel=cancel)
        cancel.check()
    if content is None:
        raise NeteaseError('该歌曲没有可用的完整播放流。')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.netease-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(content)
        if cancel is not None: cancel.check()
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return str(path), title


def download_netease_candidate(song: dict, save_dir: str):
    try:
        return _download_candidate(song, save_dir)
    except NeteaseError as error:
        logger.warning(f'[网易云下载] {error}')
        return None, None


def download_netease_song(keyword: str, save_dir: str):
    for song in search_netease_songs(keyword, limit=5):
        path, title = download_netease_candidate(song, save_dir)
        if path:
            return path, title
    return None, None


def _requested_song_id(keyword):
    text = str(keyword).strip()
    if text.isdecimal():
        if len(text) > 20:
            raise NeteaseError('网易云歌曲编号无效。')
        return _song_id(text)
    if not text.lower().startswith(('http://', 'https://')):
        return None
    _safe_url(text, authenticated=True)
    parts = urllib.parse.urlsplit(text)
    route = urllib.parse.urlsplit(parts.fragment) if parts.fragment else parts
    if route.path.rstrip('/') != '/song':
        raise NeteaseError('请填写网易云的歌曲链接，或直接填写歌曲编号。')
    values = urllib.parse.parse_qs(route.query).get('id', [])
    if len(values) != 1 or len(values[0]) > 20:
        raise NeteaseError('网易云歌曲链接缺少有效编号。')
    return _song_id(values[0])


def _song_detail(song_id):
    body, _ = _http_get(f'https://music.163.com/api/song/detail/?id={song_id}&ids=[{song_id}]', HEADERS, 12)
    data = _json_body(body)
    songs = data.get('songs')
    if isinstance(songs, list):
        for song in songs:
            if isinstance(song, dict) and song.get('id') == song_id and isinstance(song.get('name'), str) and song['name']:
                return song
    # 编号来自用户明确选择；元数据失效不改成别首歌。播放仍校验账号完整权限。
    return {'id': song_id, 'name': f'网易云 #{song_id}', 'artists': []}


def request_netease_song(keyword: str, save_dir: str, require_login=True):
    if require_login and not _read_music_u():
        raise NeteaseError('请先在本机保存网易云 MUSIC_U 登录凭据。')
    song_id = _requested_song_id(keyword)
    if song_id is not None:
        return _download_candidate(_song_detail(song_id), save_dir)
    songs = _search_songs(keyword, limit=5)
    if not songs:
        raise NeteaseError('没有找到歌曲，请加上歌手名重试。')
    # 点歌不因首选无权限而悄悄播放另一个同名版本。
    return _download_candidate(songs[0], save_dir)


def search_and_download_netease_music(keyword: str, save_dir: str = 'song'):
    try:
        return request_netease_song(keyword, save_dir, require_login=False)
    except NeteaseError as error:
        logger.warning(f'[网易云点歌] {error}')
        return None, None
