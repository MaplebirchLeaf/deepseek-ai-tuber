"""Project verified visible Companion rows; no raw platform IDs or native I/O.

The native adapter owns HWND/process/hash/lock checks and public DOM isolation.
This projector never authenticates an arbitrary JSON producer by its fields.
"""
import hashlib
import json
import re
import uuid


class VisibleReader:
    def __init__(self):
        self.observer_session = uuid.uuid4().hex
        self._boundary = None
        self._seen = {}
        self._revision = 0

    def reset(self):
        self._boundary = None
        self._seen.clear()

    @staticmethod
    def _row_key(row):
        # Optional identity metadata becoming available is not a new message.
        # Keep it separate so a transient missing field neither repeats a gift
        # nor makes a nickname an identity. Two proven different senders still
        # distinguish a recycled UI row, even when its visible text is equal.
        content = {key:value for key,value in row.items() if key!='viewer_key'}
        fingerprint = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
                                               separators=(',', ':')).encode()).hexdigest()
        return row['row_id'], (fingerprint,row.get('viewer_key'))

    @staticmethod
    def _validate(snapshot):
        required = {'schema', 'source', 'identity', 'live_state', 'panels', 'rows'}
        if (type(snapshot) is not dict or not required <= snapshot.keys()
                or set(snapshot) - required - {'diagnostic'}
                or type(snapshot['schema']) is not int or snapshot['schema'] != 1
                or snapshot['source'] != 'companion_visible_ui'
                or type(snapshot['identity']) is not str
                or not re.fullmatch('[a-f0-9]{64}', snapshot['identity'])
                or snapshot['live_state'] not in ('offline', 'live', 'unknown')):
            raise ValueError('invalid_visible_snapshot')
        panels = snapshot['panels']
        if (type(panels) is not dict or not panels or set(panels) - {'comments', 'gifts'}
                or any(type(bounds) is not list or len(bounds) != 4
                       or any(type(n) is not int or abs(n) > 1_000_000 for n in bounds)
                       or bounds[2] <= 0 or bounds[3] <= 0 for bounds in panels.values())):
            raise ValueError('public_panel_not_verified')
        rows = snapshot['rows']
        if type(rows) is not list or len(rows) > 32:
            raise ValueError('invalid_visible_rows')
        ids = set()
        for row in rows:
            if (type(row) is not dict or set(row)-{'gift_identity','viewer_key'} != {'row_id', 'kind', 'nickname', 'text', 'quantity', 'self', 'value_diamonds'}
                    or type(row['row_id']) is not str or not re.fullmatch(r'ia2:-?[1-9][0-9]{0,18}', row['row_id'])
                    or row['row_id'] in ids or row['kind'] not in ('comment', 'gift', 'entrance', 'notice')
                    or row['self'] is not None and type(row['self']) is not bool
                    or row['quantity'] is not None and (type(row['quantity']) is not int or not 1 <= row['quantity'] <= 1_000_000)
                    or row['value_diamonds'] is not None and (type(row['value_diamonds']) is not int or not 0 <= row['value_diamonds'] <= 1_000_000_000)
                    or any(type(row[key]) is not str or len(row[key]) > limit
                           or any(ord(c) < 32 and c not in '\n\r\t' for c in row[key])
                           for key, limit in (('nickname', 256), ('text', 4096)))):
                raise ValueError('invalid_visible_row')
            if ('gift_identity' in row and (row['kind']!='gift' or type(row['gift_identity']) is not str
                    or not re.fullmatch('[a-f0-9]{64}',row['gift_identity']))):
                raise ValueError('invalid_visible_gift_identity')
            if ('viewer_key' in row and (row['kind']=='notice' or type(row['viewer_key']) is not str
                    or not re.fullmatch('[a-f0-9]{64}',row['viewer_key']))):
                raise ValueError('invalid_visible_viewer_identity')
            if (row['kind'] == 'gift' and 'gifts' not in panels
                    or row['kind'] != 'gift' and 'comments' not in panels):
                raise ValueError('row_outside_verified_panel')
            ids.add(row['row_id'])

    def observe(self, snapshot, *, enabled=True):
        if enabled is not True:
            self.reset()
            return {'connection': 'disconnected', 'observer_session': self.observer_session, 'events': []}
        try:
            self._validate(snapshot)
        except (ValueError, TypeError):
            self.reset()
            raise ValueError('visible_snapshot_rejected') from None
        boundary = (snapshot['identity'], snapshot['live_state'])
        keys = dict(self._row_key(row) for row in snapshot['rows'])
        baseline = self._boundary != boundary
        if baseline:
            self._seen = dict(keys)
        events = []
        if not baseline and snapshot['live_state'] == 'live':
            for row in snapshot['rows']:
                row_id, (fingerprint,viewer) = self._row_key(row)
                previous = self._seen.get(row_id)
                same_content = previous is not None and previous[0]==fingerprint
                different_viewer = previous is not None and previous[1] and viewer and previous[1]!=viewer
                if (same_content and not different_viewer) or not row['text'].strip():
                    continue
                self._revision += 1
                local_id = hashlib.sha256((self.observer_session + '\0' + snapshot['identity']
                                           + '\0' + row_id + '\0' + str(self._revision) + '\0' + fingerprint).encode()).hexdigest()
                events.append({**row, 'source': 'companion_visible_ui', 'local_id': 'visible:' + local_id})
        self._boundary = boundary
        for row_id,(fingerprint,viewer) in keys.items():
            previous=self._seen.get(row_id)
            if not viewer and previous is not None and previous[0]==fingerprint:
                # Retain only dedup evidence. Events above always use the
                # current row and never acquire a previously observed key.
                keys[row_id]=(fingerprint,previous[1])
        self._seen.update(keys)
        if len(self._seen) > 4096:
            # Retain current visible revisions; the queue owns delivery/ACK.
            self._seen = dict(keys)
        return {'connection': 'live' if snapshot['live_state'] == 'live' else 'attached',
                'observer_session': self.observer_session, 'events': events}
