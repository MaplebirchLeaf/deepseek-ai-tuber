"""Owned public UI observations over the existing poll/ACK port, no HTTP ingress."""
import hashlib
import json
import logging
import math
import threading
import time
from .visible_reader import VisibleReader

MAX_SUSPEND_SECONDS = 45
LOGGER = logging.getLogger(__name__)


def digest(*parts):
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()


def disconnected():
    return dict(connection='disconnected', source_instance='', room_key=None,
                heartbeat_at=0, degraded=False, batch_id='', events=[])


class VisibleFeed:
    def __init__(self, snapshotter, *, clock=time.time, background=True):
        self.snapshotter, self.clock, self.background = snapshotter, clock, background
        self.reader = VisibleReader()
        self._lock, self._stop = threading.Lock(), threading.Event()
        self._thread = None
        self._boundary = None
        self._connection, self._heartbeat = 'disconnected', 0
        self._completed_at = None
        self._room, self._sequence = None, 0
        self._queue, self._pending, self._degraded = [], None, False
        self._lost_rows = False
        self._gift_tracks = {}
        self._suspended_at = None
        self._last_read_error = None
        self._read_failures = 0
        self._last_snapshot_log = None

    @staticmethod
    def _gift_signature(row):
        identity = 'rtf:'+row['gift_identity'] if 'gift_identity' in row else 'body:'+row['text']
        return row['nickname'].strip(' :：\t\r\n'), identity

    @staticmethod
    def _same_gift_signature(track, signature, viewer):
        return (track['signature']==signature or viewer is not None and viewer==track.get('viewer_key')
            and track['signature'][1]==signature[1])

    @classmethod
    def _gift_track(cls, row, count, generation=0):
        return {'base':count,'last':count,'generation':generation,
            'signature':cls._gift_signature(row),'viewer_key':row.get('viewer_key'),
            'body_hash':digest(row['text'])}

    def _disconnect(self):
        # Caller holds _lock. A hard identity/protocol failure, explicit offline
        # boundary or expired uncertainty invalidates the old observation.
        self.reader.reset()
        self._boundary, self._room = None, None
        self._connection, self._heartbeat = 'disconnected', 0
        self._completed_at = None
        self._queue.clear()
        self._gift_tracks.clear()
        self._pending, self._degraded = None, False
        self._lost_rows = False
        self._suspended_at = None

    def accept(self, snapshot):
        """Only the owned native adapter calls this; not a public event endpoint."""
        with self._lock:
            if self._stop.is_set():
                return
            try:
                self.reader._validate(snapshot)
                now = self.clock()
                if not math.isfinite(now):
                    raise ValueError('invalid_observation_clock')
                if (self._suspended_at is not None
                        and not 0<=now-self._suspended_at<=MAX_SUSPEND_SECONDS):
                    self._disconnect()
                if (snapshot['live_state']=='unknown' and self._boundary is not None
                        and self._boundary==(snapshot['identity'],'live')):
                    if self._suspended_at is None:
                        self._suspended_at = now
                    if 0<=now-self._suspended_at<=MAX_SUSPEND_SECONDS:
                        # This is still the same verified public panel, but
                        # not current Live proof. Hold unacknowledged facts and
                        # the last known baseline; no delivery or new heartbeat.
                        self._connection = 'attached'
                        return
                projected = self.reader.observe(snapshot)
            except ValueError:
                self._disconnect()
                raise
            self._suspended_at = None
            boundary = (snapshot['identity'], snapshot['live_state'])
            if boundary != self._boundary:
                self._queue.clear()
                self._pending = None
                self._lost_rows = False
                self._gift_tracks = {row['row_id']:self._gift_track(row,row['quantity'])
                    for row in snapshot['rows'] if row['kind']=='gift'}
                self._room = digest('companion-visible-session-v1', self.reader.observer_session,
                                    snapshot['identity'], str(self._sequence))
                self._sequence += 1
            self._boundary, self._heartbeat = boundary, int(now)
            self._completed_at = now
            self._connection = {'live':'live', 'offline':'waiting_live', 'unknown':'attached'}[snapshot['live_state']]
            self._degraded = self._lost_rows
            for row in projected['events']:
                if row['self'] is True:
                    continue
                name = row['nickname'].strip() or ('直播间提示' if row['kind']=='notice' else '观众')
                text = row['text'].replace('\r\n','\n').replace('\r','\n')
                if (len(name)>80 or len(text)>4000 or any(ord(c)<32 or ord(c)==127 for c in name)
                        or any(ord(c)<32 and c not in '\n\t' or ord(c)==127 for c in text)):
                    self._degraded = True
                    continue  # Never truncate away a suffix before the Rust content guard.
                event = dict(event_id=row['local_id'], kind=row['kind'], username=name,
                             text=text, quantity=1, received_at=self._heartbeat)
                if 'viewer_key' in row:
                    event['viewer_key']=row['viewer_key']
                if row['kind']=='notice':
                    # Shared public rich-text rows are not proof of an entry,
                    # gift or price. They can still be heard by the host.
                    event['kind'] = 'comment'
                    event['text'] = '公开互动提示：'+text
                    if len(event['text'])>4000:
                        self._degraded = True
                        continue
                if row['kind'] == 'gift':
                    quantity = row['quantity']
                    body_hash=digest(row['text'])
                    if quantity is None:
                        track=self._gift_tracks.get(row['row_id'])
                        signature=self._gift_signature(row)
                        if track is None:
                            if len(self._gift_tracks)<4096:
                                self._gift_tracks[row['row_id']]=self._gift_track(row,None)
                        else:
                            viewer=row.get('viewer_key')
                            different_viewer=viewer and track.get('viewer_key') and viewer!=track['viewer_key']
                            same_body=track['body_hash']==body_hash
                            same_sender=(track['signature'][0]==signature[0]
                                or viewer and viewer==track.get('viewer_key'))
                            same_signature=self._same_gift_signature(track,signature,viewer)
                            if different_viewer or not same_signature and not (same_body and same_sender):
                                self._gift_tracks[row['row_id']]=self._gift_track(row,None,track['generation']+1)
                            elif same_body and same_sender:
                                continue  # Missing metadata is not a second gift or thank-you.
                            else:
                                track['body_hash']=body_hash
                        # This is a visible gift notice, not a known number of gift units.
                        # Route a thank-you without creating gift/price ledger facts.
                        event['kind'] = 'comment'
                        event['text'] = '公开礼物提示（数量未确认，仅表达感谢，不报数量金额）：'+text
                        if len(event['text'])>4000:
                            self._degraded = True
                            continue
                    elif quantity>10000:
                        self._degraded = True
                        continue
                    else:
                        track = self._gift_tracks.get(row['row_id'])
                        if track is None:
                            if len(self._gift_tracks)>=4096:
                                self._degraded = True
                                continue
                            track = self._gift_tracks[row['row_id']] = self._gift_track(row,0)
                        signature = self._gift_signature(row)
                        viewer=row.get('viewer_key')
                        different_viewer=viewer and track.get('viewer_key') and viewer!=track['viewer_key']
                        if (track['last'] is not None and not different_viewer
                                and (track['body_hash']==body_hash
                                    and (track['signature'][0]==signature[0] or viewer and viewer==track.get('viewer_key'))
                                    or self._same_gift_signature(track,signature,viewer))):
                            # Same proven sender/type survives display-name
                            # changes; metadata-only revisions also keep the combo.
                            track['signature']=signature
                        if track['last'] is None:
                            # An unknown count cannot become new units merely
                            # because a later RTF snapshot proves its identity.
                            track['base'] = quantity
                            track['signature'] = signature
                        elif track['signature']!=signature or different_viewer or quantity<track['last']:
                            track['base'] = 0
                            track['generation'] += 1
                            track['signature'] = signature
                        elif quantity==track['last']:
                            track['body_hash']=body_hash
                            continue  # Representation/price metadata is not new gift units.
                        if viewer:
                            track['viewer_key']=viewer
                        if track['base'] is None:
                            track['base'] = quantity  # No known baseline: never credit its old units.
                        track['last'] = quantity
                        track['body_hash']=body_hash
                        event['quantity'] = quantity-track['base']
                        if event['quantity']<=0:
                            continue
                        event['combo_key'] = digest('companion-visible-gift-row-v1',
                            self.reader.observer_session, snapshot['identity'], row['row_id'], str(track['generation']))
                        if row['value_diamonds'] is not None and row['value_diamonds']>0:
                            event['gift_unit_price'] = row['value_diamonds']
                if len(self._queue)>=512:
                    # A later successful snapshot cannot recover rows already
                    # evicted from the public UI. Require a fresh baseline.
                    self._degraded = self._lost_rows = True
                    break
                self._queue.append(event)
            # Identity enrichment alone is deliberately not a fresh event.
            # Retain it only as same-row combo dedup evidence so a subsequent
            # proven different sender cannot inherit the anonymous combo.
            for row in snapshot['rows']:
                if row['kind']=='gift' and row.get('viewer_key'):
                    track=self._gift_tracks.get(row['row_id'])
                    if track is not None:
                        if track.get('viewer_key') and track['viewer_key']!=row['viewer_key']:
                            # A new proven sender may arrive only as metadata
                            # after an anonymous revision. Do not attach their
                            # identity to that fact or inherit the old combo.
                            self._gift_tracks[row['row_id']]=self._gift_track(
                                row,row['quantity'],track['generation']+1)
                        else:
                            track['viewer_key']=row['viewer_key']

    def _watch(self):
        while not self._stop.is_set():
            delay = 1.0
            try:
                started = time.monotonic()
                snapshot = self.snapshotter()
                elapsed = time.monotonic()-started
                self.accept(snapshot)
                self._log_snapshot(snapshot,elapsed)
                with self._lock:
                    recovered = self._last_read_error is not None
                    self._last_read_error = None
                    failures = self._read_failures
                if recovered:
                    LOGGER.warning('companion_visible_reader recovered failures=%d',failures)
                if snapshot['live_state']=='live':
                    # Do not add a full idle second to a slow, valid read.
                    # Fast reads retain the old pacing; a long read never
                    # renews proof until it has completed in full. Aim for a
                    # four-second cycle, below the unchanged five-second gate;
                    # a slower native call still expires proof normally.
                    delay = max(.05,min(1.0,4.0-elapsed))
            except Exception as error:
                self._failed_read(error)
            self._stop.wait(delay)

    def _log_snapshot(self, snapshot, elapsed):
        """Bounded operational counts only; never log a row or raw diagnostic."""
        state = snapshot.get('live_state')
        state = state if state in ('live','offline','unknown') else 'unknown'
        if state!='unknown' and elapsed<2.0:
            return
        if not self._diagnostic_slot():
            return
        diagnostic = snapshot.get('diagnostic')
        diagnostic = diagnostic if type(diagnostic) is dict else {}
        def count(key):
            value = diagnostic.get(key)
            return value if type(value) is int and 0<=value<=4096 else -1
        def milliseconds(key):
            value = diagnostic.get(key)
            return value if type(value) is int and 0<=value<=60000 else -1
        deadline = diagnostic.get('deadline_exhausted')
        deadline = int(deadline) if type(deadline) is bool else -1
        phase = diagnostic.get('phase')
        phase = phase if phase in ('initial','object','cache','discovery','public') else 'unknown'
        rows=snapshot.get('rows',[])
        rows=[row for row in rows if type(row) is dict] if type(rows) is list else []
        kinds={kind:sum(row.get('kind')==kind for row in rows)
            for kind in ('comment','gift','entrance','notice')}
        LOGGER.warning('companion_visible_reader snapshot state=%s elapsed_ms=%d deadline=%d phase=%s nodes=%d '
            'discovery_nodes=%d public_nodes=%d discovery_cuts=%d public_cuts=%d cache_hits=%d control_cache_hit=%d '
            'control_checks=%d control_ms=%d cache_ms=%d discovery_ms=%d public_ms=%d '
            'comment_rows=%d gift_rows=%d entrance_rows=%d notice_rows=%d unknown_gift_rows=%d stable_viewer_rows=%d '
            'viewer_proxy_registered=%d uid_ok=%d uid_interface_failed=%d uid_node_info_failed=%d '
            'uid_not_anchor=%d uid_attributes_failed=%d uid_missing=%d uid_invalid=%d uid_recheck_failed=%d',
            state,max(0,min(60000,int(elapsed*1000))),deadline,phase,count('nodes'),
            count('discovery_nodes'),count('public_nodes'),count('discovery_cuts'),count('public_cuts'),
            count('cache_hits'),count('control_cache_hit'),count('control_checks'),milliseconds('control_ms'),
            milliseconds('cache_ms'),milliseconds('discovery_ms'),milliseconds('public_ms'),
            kinds['comment'],kinds['gift'],kinds['entrance'],kinds['notice'],
            sum(row.get('kind')=='gift' and row.get('quantity') is None for row in rows),
            sum(type(row.get('viewer_key')) is str for row in rows),
            count('viewer_proxy_registered'),count('uid_ok'),count('uid_interface_failed'),count('uid_node_info_failed'),
            count('uid_not_anchor'),count('uid_attributes_failed'),count('uid_missing'),count('uid_invalid'),count('uid_recheck_failed'))

    def _diagnostic_slot(self):
        now = time.monotonic()
        with self._lock:
            if (self._stop.is_set() or self._last_snapshot_log is not None
                    and now-self._last_snapshot_log<10):
                return False
            self._last_snapshot_log = now
        return True

    def _failed_read(self, error):
        from .visible_native import ReadTemporarilyUnavailable
        reason = self._read_error(error)
        with self._lock:
            now = self.clock()
            soft = (isinstance(error,ReadTemporarilyUnavailable)
                    and self._boundary==(error.identity,'live'))
            if soft and self._suspended_at is None:
                self._suspended_at = now
            if soft and 0<=now-self._suspended_at<=MAX_SUSPEND_SECONDS:
                # A native timeout carries no fresh Live or row facts. Only
                # another full, same-identity snapshot may release this hold.
                self._connection = 'disconnected'
            else:
                self._disconnect()
            changed = self._last_read_error != reason
            self._last_read_error = reason
            self._read_failures += 1
            failures = self._read_failures
        detail=None
        if reason=='native_timeout':
            from .visible_native import fixed_progress, fixed_transport
            progress=fixed_progress(getattr(error,'native_progress',None))
            transport=fixed_transport(getattr(error,'native_transport',None))
            if progress is not None or transport is not None:
                progress=progress or {'phase':'unknown','step':'unknown','nodes':-1,'public_panels':-1}
                code='unknown' if transport is None else transport['returncode']
                code='running' if code is None else code
                detail=(progress['phase'],progress['step'],progress['nodes'],progress['public_panels'],
                    progress['step']=='trace_limit',code,-1 if transport is None else transport['summary_frames'])
        if changed:
            # The first failure already needs an unavailable line. Attach its
            # fixed counts even if a preceding unknown snapshot used the slot.
            if detail is not None:
                with self._lock:self._last_snapshot_log=time.monotonic()
                LOGGER.warning('companion_visible_reader unavailable reason=%s failures=%d phase=%s step=%s nodes=%d public_panels=%d trace_limited=%d helper_returncode=%s summary_frames=%d',reason,failures,*detail)
            else:
                LOGGER.warning('companion_visible_reader unavailable reason=%s failures=%d',reason,failures)
        elif detail is not None and self._diagnostic_slot():
            LOGGER.warning('companion_visible_reader timeout_progress phase=%s step=%s nodes=%d public_panels=%d trace_limited=%d helper_returncode=%s summary_frames=%d',*detail)

    @staticmethod
    def _read_error(error):
        import subprocess
        if isinstance(error,subprocess.TimeoutExpired):
            return 'native_timeout'
        safe_codes = {'desktop_locked_or_unknown','unique_companion_required','process_changed',
            'configuration_or_process_changed','target_or_helper_changed','manifest_rejected',
            'native_snapshot_failed','native_timeout','public_panel_temporarily_missing',
            'public_room_offline','reader_closed','reader_closed_or_busy','visible_snapshot_rejected'}
        value = str(error)
        return value if value in safe_codes else 'read_rejected'

    def poll(self):
        with self._lock:
            if self._stop.is_set():
                return disconnected()
            if self.background and self._thread is None:
                self._thread = threading.Thread(target=self._watch, name='companion-public-ui', daemon=True)
                self._thread.start()
            connection = self._connection
            if (not self._heartbeat or self._completed_at is None
                    or not 0<=self.clock()-self._completed_at<=5):
                connection = 'disconnected'
            if connection == 'live' and self._pending is None and self._queue:
                items, size = [], 1024
                for event in self._queue[:32]:
                    length = len(json.dumps(event,ensure_ascii=False).encode())
                    if size+length>192*1024:
                        break
                    items.append(dict(event));size+=length
                if items:
                    self._sequence += 1
                    self._pending = (self.reader.observer_session+'-'+str(self._sequence), items)
            pending = self._pending if connection == 'live' else None
            return dict(connection=connection, source_instance='ui-'+self.reader.observer_session,
                        room_key=self._room, heartbeat_at=self._heartbeat, degraded=self._degraded,
                        batch_id=pending[0] if pending else '',
                        events=[dict(event) for event in pending[1]] if pending else [])

    def ack(self, batch_id):
        with self._lock:
            if self._stop.is_set() or self._pending is None or batch_id!=self._pending[0]:
                return {'acknowledged':False}
            del self._queue[:len(self._pending[1])]
            self._pending = None
            return {'acknowledged':True}

    def close(self):
        self._stop.set()
        close = getattr(self.snapshotter,'close',None)
        if close is not None:
            close()
        if self._thread is not None:
            self._thread.join(timeout=.2)
