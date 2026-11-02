"""Small local public-content gate; private rules never enter model prompts."""
from dataclasses import dataclass
from functools import lru_cache
import json
import ipaddress
import logging
from pathlib import Path
import re
import unicodedata

from project_paths import ROOT

DEFAULT_RULES = ROOT / 'configs/broadcast_rules.json'
_FIELDS = ('private_terms', 'blocked_terms', 'allowed_terms')
_LOG = logging.getLogger(__name__)
_MAX_CHARS = 65536
_URL_AUTHORITY = re.compile(r'https?://([^\s/?#]+)', re.I)
_PRIVATE_V4 = tuple(ipaddress.ip_network(value) for value in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_PRIVATE_V6 = tuple(ipaddress.ip_network(value) for value in ('fc00::/7', 'fe80::/10'))


def _private_endpoint(text):
    """Classify literal hosts only; never resolve DNS or access the network."""
    for match in _URL_AUTHORITY.finditer(text):
        authority = match[1].rsplit('@', 1)[-1]
        if authority.startswith('['):
            if ']' not in authority:
                continue
            host = authority[1:authority.index(']')].split('%', 1)[0]
        else:
            host = authority.split(':', 1)[0].rstrip('.,;!)]}。，；！）》」』、')
        if host.casefold() == 'localhost':
            return True
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            continue
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        networks = _PRIVATE_V4 if isinstance(address, ipaddress.IPv4Address) else _PRIVATE_V6
        if (address.is_loopback or address.is_link_local or address.is_unspecified
                or any(address in network for network in networks)):
            return True
    return False


def _normalize(text):
    # Also joins split aliases such as Deep Seek—ＣＨＡＮ and zero-width variants.
    return ''.join(char for char in unicodedata.normalize('NFKC', text).casefold()
                   if char.isalnum())


def _terms(value):
    if not isinstance(value, list) or len(value) > 4096:
        raise ValueError('invalid term array')
    if any(not isinstance(word, str) or not word.strip() or len(word) > 512
           or not _normalize(word) for word in value):
        raise ValueError('invalid term')
    return tuple(dict.fromkeys(_normalize(word) for word in value))


@lru_cache(maxsize=1)
def _default_library():
    value = json.loads(DEFAULT_RULES.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('schema_version') != 1:
        raise ValueError('invalid policy version')
    return tuple(_terms(value.get(key)) for key in _FIELDS)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


class BroadcastGuard:
    """Hard privacy rules run before soft exceptions. No cloud moderation calls."""
    _patterns = (
        ('credential', re.compile(r'(?<![A-Za-z0-9_])(?:sk|fk|app)-[A-Za-z0-9_-]{12,}', re.I)),
        ('personal_data', re.compile(r'(?<!\d)1[3-9](?:[\s-]*\d){9}(?!\d)')),
        ('personal_data', re.compile(r'(?<!\d)[1-9]\d{16}[\dXx](?!\d)')),
        ('personal_data', re.compile(r'(?<![A-Za-z0-9_])[A-Z0-9._%+-]{1,64}@[A-Z0-9.-]{1,253}\.[A-Z]{2,63}(?![A-Za-z0-9_])', re.I)),
        ('private_path', re.compile(r'(?:(?:/home/[^\s/]+|/root)(?:/|\s|$)|~[\\/]|[A-Z]:[\\/]users[\\/])', re.I)),
        ('private_endpoint', re.compile(
            r'https?://(?:localhost|127(?:\.\d+){3}|10(?:\.\d+){3}|192\.168\.\d+\.\d+)', re.I)),
        ('private_endpoint', re.compile(r'https?://[^\s/]+/(?:v\d+|api)(?:[/\s]|$)', re.I)),
    )

    def __init__(self, settings=None, *, rules_path=None):
        self.ready = False
        self._private = self._blocked = self._allowed = ()
        try:
            settings = {} if settings is None else settings
            if not isinstance(settings, dict):
                raise ValueError('invalid content settings')
            if rules_path is None:
                library = _default_library()
            else:
                value = json.loads(Path(rules_path).read_text(encoding='utf-8'))
                if not isinstance(value, dict) or value.get('schema_version') != 1:
                    raise ValueError('invalid policy version')
                library = tuple(_terms(value.get(key)) for key in _FIELDS)
            combined = [tuple(dict.fromkeys(base + _terms(settings.get(key, []))))
                        for key, base in zip(_FIELDS, library)]
            self._private, self._blocked, allowed = combined
            self._allowed = tuple(sorted(allowed, key=len, reverse=True))
            self.ready = True
        except (OSError, ValueError, TypeError, UnicodeError):
            # Deliberately omit file paths, terms and exception payloads.
            _LOG.error('broadcast_guard reason=policy_unavailable')

    @classmethod
    def from_config(cls, config):
        return cls(config.get('content_safety') if config is not None else None)

    def check(self, text):
        if not self.ready:
            return Decision(False, 'policy_unavailable')
        if not isinstance(text, str):
            return Decision(False, 'invalid_text')
        if len(text) > _MAX_CHARS:
            return Decision(False, 'text_too_long')
        normal = _normalize(text)
        if any(term in normal for term in self._private):
            return Decision(False, 'private_term')
        raw = ''.join(char for char in unicodedata.normalize('NFKC', text)
                      if unicodedata.category(char) != 'Cf')
        for reason, pattern in self._patterns:
            if pattern.search(raw):
                return Decision(False, reason)
        if _private_endpoint(raw):
            return Decision(False, 'private_endpoint')
        # Remove only approved spans, never waive every occurrence in the message.
        for term in self._allowed:
            if any(blocked in term for blocked in self._blocked):
                normal = normal.replace(term, '')
        if any(term in normal for term in self._blocked):
            return Decision(False, 'sensitive_term')
        return Decision(True, 'allowed')

    def filter(self, text):
        decision = self.check(text)
        if decision.allowed:
            return text
        _LOG.warning('broadcast_guard reason=%s length=%s', decision.reason,
                     len(text) if isinstance(text, str) else 0)
        return None
