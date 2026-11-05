"""Bounded official-companion connector port; disabled by default, no HTTP ingress."""
import re
import threading

from .executor import CapabilityRejected

FIELDS = {'connection', 'source_instance', 'room_key', 'heartbeat_at', 'degraded', 'batch_id', 'events'}
EVENT = {'event_id', 'kind', 'username', 'text', 'quantity', 'received_at'}


def disconnected():
    return dict(connection='disconnected', source_instance='', room_key=None,
                heartbeat_at=0, degraded=False, batch_id='', events=[])


def text(value, limit, empty=False, multiline=False):
    return (type(value) is str and len(value) <= limit and (empty or bool(value.strip()))
            and not any(ord(c)<32 and not (multiline and c in '\n\t') or ord(c)==127 for c in value))


def digest(value):
    return value is None or type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def validate(value):
    if (type(value) is not dict or set(value)!=FIELDS
            or value['connection'] not in ('disconnected','attached','waiting_live','live')
            or not text(value['source_instance'],96,True) or not digest(value['room_key'])
            or type(value['heartbeat_at']) is not int or not 0<=value['heartbeat_at']<2**63
            or type(value['degraded']) is not bool or not text(value['batch_id'],96,True)
            or type(value['events']) is not list or len(value['events'])>32
            or bool(value['batch_id'])!=bool(value['events'])):
        raise CapabilityRejected('invalid_broadcast_feed')
    for event in value['events']:
        if (type(event) is not dict or not EVENT<=set(event) or set(event)-EVENT-{'viewer_key','combo_key','gift_unit_price'}
                or event['kind'] not in ('comment','gift','entrance')
                or not text(event['event_id'],128) or not text(event['username'],80)
                or not text(event['text'],4000,True,True)
                or type(event['quantity']) is not int or not 1<=event['quantity']<=10000
                or type(event['received_at']) is not int or not 0<event['received_at']<2**63
                or not digest(event.get('viewer_key')) or not digest(event.get('combo_key'))
                or 'gift_unit_price' in event and (type(event['gift_unit_price']) is not int or not 1<=event['gift_unit_price']<=1_000_000_000)
                or event['kind']!='gift' and (event['quantity']!=1 or event.get('combo_key') is not None or 'gift_unit_price' in event)):
            raise CapabilityRejected('invalid_broadcast_feed')
    return value


class BroadcastAdapter:
    def __init__(self, root, config=None, *, connector=None):
        self._source, self._closed, self._unavailable = connector, False, False
        self._lock = threading.Lock()
        if connector is None and config is not None:
            settings = config.get('companion_events') or {}
            if type(settings) is dict and settings.get('enabled') is True:
                try:
                    backend = settings.get('backend','visible_ui')
                    if backend == 'visible_ui':
                        from tools.companion_events.visible_native import NativeSnapshot
                        from tools.companion_events.visible_feed import VisibleFeed
                        self._source = VisibleFeed(NativeSnapshot(root,settings.get('reader_manifest')))
                    elif backend == 'legacy_13_2_3':
                        from tools.companion_events.connector import CompanionEvents
                        self._source = CompanionEvents(root, config)
                    else:
                        raise ValueError('unsupported_companion_backend')
                except Exception:
                    self._unavailable = True

    def _call(self, method, *args):
        if self._closed: raise CapabilityRejected('broadcast_source_closed')
        if self._unavailable: raise CapabilityRejected('broadcast_source_unavailable')
        if not self._lock.acquire(blocking=False): raise CapabilityRejected('broadcast_busy')
        try:
            if self._source is None:
                return disconnected() if method=='poll' else {'acknowledged':False}
            result = getattr(self._source, method)(*args)
            if self._closed: raise CapabilityRejected('cancelled')
            if method=='poll': return validate(result)
            if type(result) is not dict or set(result)!={'acknowledged'} or type(result['acknowledged']) is not bool:
                raise CapabilityRejected('invalid_broadcast_feed')
            return result
        except CapabilityRejected:
            raise
        except Exception:
            raise CapabilityRejected('broadcast_source_unavailable') from None
        finally:
            self._lock.release()

    def poll(self): return self._call('poll')

    def ack(self, batch_id):
        if not text(batch_id,96): raise CapabilityRejected('invalid_broadcast_batch')
        return self._call('ack',batch_id)

    def close(self):
        self._closed = True
        if self._source is not None:
            try: self._source.close()
            except Exception: pass
