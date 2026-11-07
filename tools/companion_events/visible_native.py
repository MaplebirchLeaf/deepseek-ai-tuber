"""One owner-bound native snapshot. Disabled calls perform no I/O or Wine launch."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.companion_local.client import display_environment
from tools.companion_events.visible_reader import VisibleReader


class ReaderRejected(ValueError):
    pass


class ReadTemporarilyUnavailable(ReaderRejected):
    """No content or Live proof: only a recently reauthenticated source identity."""
    def __init__(self, reason, identity):
        if (reason not in ('native_timeout','public_panel_temporarily_missing')
                or type(identity) is not str or not re.fullmatch('[a-f0-9]{64}',identity)):
            raise ReaderRejected('invalid_transient_read')
        super().__init__(reason)
        self.identity = identity


def private_json(path):
    path = Path(path)
    parent = path.parent.stat()
    if not path.is_absolute() or parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ReaderRejected('private_directory_required')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 16384:
            raise ReaderRejected('private_file_required')
        raw = os.read(fd, 16385)
    finally:
        os.close(fd)
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ReaderRejected('duplicate_configuration_field')
            value[key] = item
        return value
    value = json.loads(raw, object_pairs_hook=unique)
    if type(value) is not dict:
        raise ReaderRejected('invalid_configuration')
    return value, hashlib.sha256(raw).hexdigest()


def file_hash(path, *, image=False):
    path = Path(path)
    if not path.is_absolute():
        raise ReaderRejected('absolute_file_required')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        # The existing Data mount reports the official PE as 0777. It is only
        # read/hash checked here, never executed. Our own helpers forbid 022.
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (not image and info.st_mode & 0o022):
            raise ReaderRejected('file_identity_rejected')
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(128 * 1024), b''):
            digest.update(chunk)
        return digest.hexdigest()


def process_identity(prefix, image, *, proc_root=Path('/proc')):
    matches = {}
    expected = str(image).replace('\\', '/').casefold()
    for process in Path(proc_root).iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            args = [item.decode() for item in (process / 'cmdline').read_bytes().split(b'\0') if item]
            if not args or any(item.startswith('--type=') for item in args):
                continue
            if not any(item.replace('\\', '/').casefold() in (expected, 'z:' + expected) for item in args[:2]):
                continue
            first = (process / 'stat').read_text().rsplit(')', 1)[1].split()
            environment = dict(item.split(b'=', 1) for item in (process / 'environ').read_bytes().split(b'\0') if b'=' in item)
            if environment.get(b'WINEPREFIX', b'').decode() != prefix:
                continue
            if 'dafeiyu-companion.service' not in (process / 'cgroup').read_text():
                continue
            last = (process / 'stat').read_text().rsplit(')', 1)[1].split()
            if first[19] != last[19] or last[0] in ('Z', 'X') or process.stat().st_uid != os.getuid():
                raise ReaderRejected('process_changed')
            matches[int(process.name)] = last[19]
        except (OSError, UnicodeError, IndexError):
            continue
    if len(matches) != 1:
        raise ReaderRejected('unique_companion_required')
    return matches


def desktop_unlocked():
    runtime = f'/run/user/{os.getuid()}'
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'LANG': 'C.UTF-8',
           'XDG_RUNTIME_DIR': runtime, 'DBUS_SESSION_BUS_ADDRESS': f'unix:path={runtime}/bus'}
    try:
        reply = subprocess.run(['/usr/bin/gdbus', 'call', '--session', '--dest', 'org.gnome.ScreenSaver',
            '--object-path', '/org/gnome/ScreenSaver', '--method', 'org.gnome.ScreenSaver.GetActive'],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=.7)
    except subprocess.TimeoutExpired:
        raise ReaderRejected('desktop_locked_or_unknown') from None
    if reply.returncode or reply.stdout.strip() != '(false,)':
        raise ReaderRejected('desktop_locked_or_unknown')


def _canonical_gift_identity(name):
    # The feed tracks the proven sender separately. A display-name change must
    # not make the same gift type become a new cumulative counter.
    return hashlib.sha256(json.dumps(['typed-system-gift-v2',name],
        ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def _system_gift_shape(row):
    """Canonical identity of one complete native typed system gift template."""
    if row['kind']!='gift':
        return None
    value=' '.join(row['text'].split())
    match=re.fullmatch(r'(.+) x ?([1-9][0-9]{0,6})',value)
    if not match or int(match[2])>1_000_000 or match[1].count('送出 ')!=1:
        return None
    sender,_,name=match[1].partition('送出 ')
    if sender and not sender[-1].isspace():
        return None
    sender=sender.strip()
    current=row.get('nickname','').strip(' :：\t\r\n')
    if (len(sender)>80 or not (sender or current)
            or sender and current and sender!=current):
        return None
    sender=sender or current
    identity=_canonical_gift_identity(name)
    return int(match[2]),identity,sender,name


def _system_gift_template(row, prices):
    """Recover units only with the full system template AND exact catalogue."""
    shape=_system_gift_shape(row)
    price=None if shape is None else prices.get(shape[3])
    if type(price) is not int or not 1<=price<=1_000_000_000:
        return None
    return shape[0],price,shape[1],shape[2],shape[3]


def gift_values(snapshot, config, spans=None):
    """Optional public catalogue facts; keep the complete visible body intact."""
    gifts = [row for row in snapshot['rows'] if row['kind']=='gift']
    if not gifts:
        return
    prices = {}
    try:
        path = Path(config.get('gift_catalog', ''))
        prefix = Path(config['prefix'])/'drive_c/users'
        relative = path.relative_to(prefix)
        if (not path.is_absolute() or '..' in path.parts or len(relative.parts) != 6
                or relative.parts[1:] != ('AppData','Roaming','webcast_mate','WBStore','giftStore.json')):
            raise ValueError('catalogue_outside_owned_prefix')
        from tools.companion_events.gift_catalog import load_prices
        prices = load_prices(path)
    except Exception:
        pass  # A missing/stale optional price source must never disconnect chat.
    for row in gifts:
        parts = (spans or {}).get(row.get('row_id'))
        if parts is not None:
            values, invalid = set(), False
            names = set()
            identity_parts = []
            for part in parts:
                value = part['text'].strip(' \t\r\n')
                if part['kind']=='name' and value in prices:
                    names.add(value)
                match = re.fullmatch(r'x[ \t\r\n]*([0-9]+)',value)
                if match and value not in prices:
                    if match[1].startswith('0') or int(match[1])>1_000_000:
                        invalid = True
                    else:
                        values.add(int(match[1]))
                elif part['kind']=='count':
                    invalid = True
                else:
                    identity_parts.append((part['kind'],value))
            row['quantity'] = next(iter(values)) if len(values)==1 and not invalid else None
            row['value_diamonds'] = prices[next(iter(names))] if len(names)==1 else None
            if row['quantity'] is not None and identity_parts:
                # Internal structural identity excludes the separately proven
                # count. Keep the whole visible text for the content guard;
                # x1 -> x2 and cosmetic suffixes do not create a new combo.
                row['gift_identity'] = hashlib.sha256(json.dumps(identity_parts,
                    ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
            if invalid or len(values)>1 or len(names)>1:
                continue
        else:
            names=set()
            price = prices.get(row['text'])
            if type(price) is int and 1<=price<=1_000_000_000 and row['value_diamonds'] is None:
                row['value_diamonds'] = price
        shape=_system_gift_shape(row)
        if (shape is not None and row.get('quantity') in (None,shape[0])
                and (not names or shape[3] in names)):
            # The same complete template keeps its identity when AX exposes
            # or drops a count span, or the optional catalogue becomes stale.
            # This hash proves no quantity or price; unknown units stay None.
            row['gift_identity']=shape[1]
            if not row['nickname'].strip(' :：\t\r\n'):
                row['nickname']=shape[2]
        elif row.get('quantity') is not None and len(names)==1:
            # Typed count/name spans remain proof even when the UI appends
            # decorative text outside them. Keep the same canonical combo.
            sender=row.get('nickname','').strip(' :：\t\r\n')
            if sender:
                row['gift_identity']=_canonical_gift_identity(next(iter(names)))
        if row.get('quantity') is not None:
            continue
        recovered=_system_gift_template(row,prices)
        if recovered is not None and (not names or recovered[4] in names):
            row['quantity'],row['value_diamonds'],row['gift_identity'],sender,_=recovered
            if not row['nickname'].strip(' :：\t\r\n'):
                row['nickname']=sender


def _envelope(raw):
    if len(raw) > 1024 * 1024:
        raise ReaderRejected('native_output_limit')
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ReaderRejected('duplicate_native_field')
            value[key] = item
        return value
    frames = [json.loads(line, object_pairs_hook=unique) for line in raw.splitlines()]
    if not frames or any(type(frame) is not dict for frame in frames):
        raise ReaderRejected('invalid_native_frame')
    identities = [item['identity'] for item in frames if set(item) == {'identity'}]
    summaries = [item['summary'] for item in frames if set(item) == {'summary'}]
    if len(identities) != 1 or len(summaries) != 1 or frames[-1] != {'summary': summaries[0]}:
        raise ReaderRejected('incomplete_native_snapshot')
    identity, summary = identities[0], summaries[0]
    if (set(identity) != {'hwnd', 'windows_pid'} or type(identity['hwnd']) is not str
            or not re.fullmatch(r'0x[1-9a-f][0-9a-f]{0,15}', identity['hwnd'])
            or type(identity['windows_pid']) is not int or not 0 < identity['windows_pid'] < 2**32):
        raise ReaderRejected('native_identity_rejected')
    return frames, identity, summary


PROGRESS_STEPS = {'unknown','object','cache_lookup','metadata','state','role','name',
    'childcount','children','child_query','clear_children','release_child','control_before','control_after',
    'release_control','uninitialize','verify_target','summary','parent','trace_limit','viewer_id'}


def fixed_progress(value):
    """Validate diagnostic counts only; this is never a snapshot or Live proof."""
    if (type(value) is not dict or set(value) not in
            ({'phase','nodes','public_panels'},{'phase','step','nodes','public_panels'})
            or type(value.get('phase')) is not str or value['phase'] not in ('initial','object','cache','discovery','public')
            or type(value.get('step','unknown')) is not str or value.get('step','unknown') not in PROGRESS_STEPS
            or type(value.get('nodes')) is not int or not 0<=value['nodes']<=2048
            or type(value.get('public_panels')) is not int or not 0<=value['public_panels']<=2):
        return None
    return {**value,'step':value.get('step','unknown')}


def timeout_progress(stderr, stdout):
    # Prefer the step trace. Legacy stdout contributes only fixed progress,
    # never row frames, partial JSON, BSTRs, paths or unknown diagnostic fields.
    for raw, limit in ((stderr,65536),(stdout,1024*1024)):
        if type(raw) is not bytes or len(raw)>limit:
            continue
        last = None
        for line in raw.splitlines(keepends=True)[-512:]:
            if not line.endswith(b'\n') or len(line)>256 or not line.startswith(b'{"progress":'):
                continue
            try:
                frame=json.loads(line)
                item=fixed_progress(frame['progress']) if set(frame)=={'progress'} else None
                if item is not None:last=item
            except (ValueError,TypeError,KeyError):
                pass
        if last is not None:return last
    return None


UID_DIAGNOSTIC_COUNTS={'uid_ok','uid_interface_failed','uid_node_info_failed','uid_not_anchor',
    'uid_attributes_failed','uid_missing','uid_invalid','uid_recheck_failed'}


def _uid_diagnostics_valid(value):
    return (type(value) is dict
        and all(type(value[key]) is int and 0<=value[key]<=2048
            for key in UID_DIAGNOSTIC_COUNTS & value.keys())
        and ('viewer_proxy_registered' not in value
            or type(value['viewer_proxy_registered']) is int and value['viewer_proxy_registered'] in (0,1)))


def timeout_summary_count(raw):
    """Count only complete native summaries; never parse a row or infer Live."""
    if type(raw) is not bytes or len(raw)>1024*1024:return 0
    counts={'nodes','ia2_objects','attrs_objects','public_panels','private_skipped','scoped_name_reads',
        'control_groups','control_buttons','control_cache_hit','truncated','discovery_nodes','public_nodes',
        'discovery_cuts','public_cuts','incomplete_rows','tail_windows','rows_emitted','row_quota_per_panel',
        'cache_hits','main_fallback_attempted','main_fallback_nodes','control_checks',
        'control_ms','cache_ms','discovery_ms','public_ms','viewer_proxy_registered'} | UID_DIAGNOSTIC_COUNTS
    flags={'state_only','comments_empty','gifts_empty','start_button','end_button','control_verified',
        'target_verified','verified','deadline_exhausted'}
    required={'nodes','start_button','end_button','control_verified','verified','live_state_source'}
    total=0
    for line in raw.splitlines(keepends=True)[-2048:]:
        if not line.endswith(b'\n') or len(line)>4096 or not line.startswith(b'{"summary":'):continue
        try:
            frame=json.loads(line);value=frame['summary']
            if (set(frame)!={'summary'} or not _uid_diagnostics_valid(value) or not required<=set(value)
                    or set(value)-counts-flags-{'live_state_source','phase','last_step','control_group_hint'}
                    or any(type(value[k]) is not int or not 0<=value[k]<=65536 for k in counts&value.keys())
                    or any(type(value[k]) is not bool for k in flags&value.keys())
                    or value['live_state_source']!='companion_main_live_control'
                    or 'phase' in value and value['phase'] not in ('initial','object','cache','discovery','public')
                    or 'last_step' in value and (type(value['last_step']) is not str or value['last_step'] not in PROGRESS_STEPS)
                    or 'control_group_hint' in value and (type(value['control_group_hint']) is not int or not -2**31<value['control_group_hint']<=0)):
                continue
            total+=1
            if total==2:return total
        except (ValueError,TypeError,KeyError):
            pass
    return total


def fixed_transport(value):
    if (type(value) is not dict or set(value)!={'returncode','summary_frames'}
            or value['returncode'] is not None and (type(value['returncode']) is not int or not -2**31<=value['returncode']<2**31)
            or type(value['summary_frames']) is not int or not 0<=value['summary_frames']<=2):
        return None
    return dict(value)


def terminal_envelope(raw):
    """Only a completed response boundary; caller still validates every field."""
    if type(raw) is not bytes or len(raw)>1024*1024 or not raw.endswith(b'\n'):
        return False
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError('duplicate_field')
            result[key]=value
        return result
    identities=summaries=0;last_summary=False
    try:
        for line in raw.splitlines():
            frame=json.loads(line,object_pairs_hook=unique)
            if type(frame) is not dict:return False
            identities+=set(frame)=={'identity'} and type(frame['identity']) is dict
            last_summary=set(frame)=={'summary'} and type(frame['summary']) is dict
            summaries+=last_summary
        return identities==summaries==1 and last_summary
    except (ValueError,TypeError,KeyError):
        return False


def drain_exited_pipe(stream, raw):
    """Leader is gone: collect bytes already available, without waiting for EOF."""
    if stream is None or stream.closed:return raw
    os.set_blocking(stream.fileno(),False)
    parts=[raw];size=len(raw)
    while size<=1024*1024:
        try:chunk=os.read(stream.fileno(),min(32768,1024*1024+1-size))
        except BlockingIOError:break
        if not chunk:break
        parts.append(chunk);size+=len(chunk)
    return b''.join(parts)


def _control_anchor(anchor):
    if (type(anchor) is not dict or set(anchor) != {'group_id','button_id'}
            or any(type(anchor[key]) is not int or not -2**31 < anchor[key] < 0 for key in anchor)):
        raise ReaderRejected('invalid_native_control_anchor')
    return anchor


def _control_state(summary, control):
    if type(summary.get('start_button')) is not bool or type(summary.get('end_button')) is not bool:
        raise ReaderRejected('invalid_native_state')
    # Legacy helpers/SDK stream IDs cannot establish platform-visible Live.
    # Only one fixed main-window group/button, observed unchanged before and
    # after these public rows, is accepted. Transitional controls stay unknown.
    live = 'unknown'
    if summary.get('live_state_source') is None and control is not None:
        raise ReaderRejected('unproven_native_control_anchor')
    if summary.get('live_state_source') is not None:
        if (summary.get('live_state_source') != 'companion_main_live_control'
                or type(summary.get('control_verified')) is not bool
                or any(type(summary.get(key)) is not int or summary[key] not in (0,1)
                       for key in ('control_groups','control_buttons','control_cache_hit'))):
            raise ReaderRejected('invalid_native_control_state')
        if summary['control_verified']:
            if (control is None or summary['control_groups'] != 1 or summary['control_buttons'] != 1
                    or summary['start_button'] == summary['end_button']):
                raise ReaderRejected('unproven_native_control_state')
            live = 'live' if summary['end_button'] else 'offline'
        elif (control is not None or summary['control_groups'] or summary['control_buttons']
              or summary['start_button'] or summary['end_button']):
            raise ReaderRejected('inconsistent_native_control_state')
    return live


def public_native_row(value):
    """Discard the raw sender attribute before it reaches feed/memory/logging.

    C obtains this only from the immediate sender anchor in an owned, visible,
    typed public row. Neither a prehashed field nor nickname/text can supply it.
    Older helpers remain valid and simply cannot establish a durable identity.
    """
    required = {'row_id','kind','nickname','text','quantity','self','value_diamonds'}
    if type(value) is not dict or set(value)-{'viewer_uid'} != required:
        raise ReaderRejected('invalid_native_row')
    row = dict(value)
    if 'viewer_uid' in row:
        uid = row.pop('viewer_uid')
        if (row['kind'] not in ('comment','gift','entrance') or type(uid) is not str
                or not re.fullmatch('[1-9][0-9]{0,19}', uid)):
            raise ReaderRejected('invalid_native_viewer_identity')
        row['viewer_key'] = hashlib.sha256(('douyin-viewer\0'+uid).encode()).hexdigest()
    return row


def compat_files(config):
    """Attest only the optional standard COM dependency from this private build."""
    if 'simpledom_compat' not in config:
        return []
    value = config['simpledom_compat']
    fields = {'schema','proxy_path','proxy_sha256','registry_helper_path',
              'registry_helper_sha256','registry_helper_so_sha256'}
    if (type(value) is not dict or set(value) != fields or type(value['schema']) is not int
            or value['schema'] != 1
            or any(type(value[key]) is not str or not re.fullmatch('[a-f0-9]{64}', value[key])
                   for key in ('proxy_sha256','registry_helper_sha256','registry_helper_so_sha256'))):
        raise ReaderRejected('invalid_simpledom_compat')
    for key, name in (('proxy_path','visible_dom_proxy.dll.so'),
                      ('registry_helper_path','simpledom_registry.exe')):
        path = value[key]
        if type(path) is not str or not Path(path).is_absolute() or '..' in Path(path).parts or Path(path).name != name:
            raise ReaderRejected('invalid_simpledom_compat')
    return [(Path(value['proxy_path']),value['proxy_sha256'],False),
            (Path(value['registry_helper_path']),value['registry_helper_sha256'],False),
            (Path(value['registry_helper_path']+'.so'),value['registry_helper_so_sha256'],False)]


def parse_frames(raw, processes, image_sha, *, cache_out=None, gift_out=None):
    frames, identity, summary = _envelope(raw)
    if not _uid_diagnostics_valid(summary):
        raise ReaderRejected('invalid_native_uid_diagnostic')
    panels, rows, ids, gifts, control = {}, [], {}, {}, None
    for frame in frames:
        if set(frame) in ({'panel', 'bounds_valid', 'bounds'}, {'panel', 'bounds_valid', 'bounds', 'unique_id'}) and frame['bounds_valid'] is True:
            if frame['panel'] in panels:
                raise ReaderRejected('ambiguous_public_panel')
            panels[frame['panel']] = frame['bounds']
            if 'unique_id' in frame:
                if type(frame['unique_id']) is not int or not -2**31 < frame['unique_id'] < 0:
                    raise ReaderRejected('native_public_object_id_rejected')
                ids[frame['panel']] = frame['unique_id']
        elif set(frame) in ({'row','complete'}, {'row','complete','gift_spans'}) and type(frame['complete']) is bool:
            # Other-region discovery limits do not invalidate complete public
            # rows. Incomplete row bodies must never reach the event queue.
            if frame['complete']:
                rows.append(public_native_row(frame['row']))
                if 'gift_spans' in frame:
                    parts = frame['gift_spans']
                    if (frame['row'].get('kind')!='gift' or type(parts) is not list or len(parts)>16
                            or any(type(part) is not dict or set(part)!={'kind','text'}
                                   or part['kind'] not in ('name','count') or type(part['text']) is not str
                                   or len(part['text'])>511 or any(ord(c)<32 and c not in '\n\r\t' or ord(c)==127 for c in part['text']) for part in parts)):
                        raise ReaderRejected('invalid_native_gift_spans')
                    gifts[frame['row']['row_id']] = parts
        elif set(frame) == {'control_anchor'}:
            if control is not None:
                raise ReaderRejected('invalid_native_control_anchor')
            control = _control_anchor(frame['control_anchor'])
        elif set(frame) == {'progress'}:
            progress = frame['progress']
            if (type(progress) is not dict or set(progress) != {'phase','nodes','public_panels'}
                    or progress['phase'] not in ('object','cache','discovery','public')
                    or type(progress['nodes']) is not int or not 0<=progress['nodes']<=2048
                    or type(progress['public_panels']) is not int or not 0<=progress['public_panels']<=2):
                raise ReaderRejected('invalid_native_progress')
        elif set(frame) not in ({'identity'}, {'summary'}):
            raise ReaderRejected('unexpected_native_field')
    live = _control_state(summary, control)
    # A strictly selected group can still be useful next time when the public
    # traversal exhausted its deadline before the final control proof. It is
    # only an untrusted lookup hint: C revalidates it before and after new rows.
    hint = summary.get('control_group_hint', 0)
    if (type(hint) is not int or not -2**31 < hint <= 0
            or hint and summary.get('live_state_source') != 'companion_main_live_control'
            or hint and control is not None and hint != control['group_id']):
        raise ReaderRejected('invalid_native_control_hint')
    result = {'schema': 1, 'source': 'companion_visible_ui',
        'identity': hashlib.sha256(json.dumps({'processes': processes, 'root': identity['hwnd'],
            'image': image_sha, 'panels': ids}, sort_keys=True).encode()).hexdigest(),
        'live_state': live, 'panels': panels, 'rows': rows, 'diagnostic': summary}
    VisibleReader._validate(result)
    if cache_out is not None:
        cache_out.update(identity=identity, panels=ids, control_group=control['group_id'] if control else hint)
    if gift_out is not None:
        gift_out.update(gifts)
    return result


def parse_control_frames(raw, processes, image_sha, *, cache_out=None):
    """Same proof as a snapshot, but no public panel or text frames allowed."""
    frames, identity, summary = _envelope(raw)
    control = None
    for frame in frames:
        if set(frame) == {'control_anchor'}:
            if control is not None:
                raise ReaderRejected('invalid_native_control_anchor')
            control = _control_anchor(frame['control_anchor'])
        elif set(frame) == {'progress'}:
            value = frame['progress']
            if (type(value) is not dict or set(value) != {'phase','nodes','public_panels'}
                    or value['phase'] not in ('object','cache','discovery')
                    or type(value['nodes']) is not int or not 0 <= value['nodes'] <= 512
                    or type(value['public_panels']) is not int or value['public_panels'] != 0):
                raise ReaderRejected('invalid_native_state_progress')
        elif set(frame) not in ({'identity'}, {'summary'}):
            raise ReaderRejected('unexpected_native_state_field')
    if (summary.get('state_only') is not True or type(summary.get('scoped_name_reads')) is not int
            or summary['scoped_name_reads'] != 0):
        raise ReaderRejected('text_free_native_state_required')
    live = _control_state(summary, control)
    if cache_out is not None:
        cache_out.update(identity=identity, control_group=control['group_id'] if control else 0)
    return {'schema':1, 'source':'companion_visible_ui', 'live_state':live, 'diagnostic':summary,
            'identity':hashlib.sha256(json.dumps({'processes':processes,'root':identity['hwnd'],
                'image':image_sha,'control_group':control['group_id'] if control else None},sort_keys=True).encode()).hexdigest()}


def missing_public_panels(raw):
    """Exit 3 has a verified owned window but no public pane; never row facts."""
    frames, identity, summary = _envelope(raw)
    if (summary.get('target_verified') is not True or summary.get('verified') is not False
            or type(summary.get('public_panels')) is not int or summary['public_panels']!=0
            or type(summary.get('rows_emitted')) is not int or summary['rows_emitted']!=0):
        raise ReaderRejected('invalid_missing_panel_proof')
    control = None
    for frame in frames:
        if set(frame)=={'control_anchor'}:
            if control is not None:raise ReaderRejected('invalid_native_control_anchor')
            control = _control_anchor(frame['control_anchor'])
        elif set(frame)=={'progress'}:
            value=frame['progress']
            if (type(value) is not dict or set(value)!={'phase','nodes','public_panels'}
                    or value['phase'] not in ('object','cache','discovery')
                    or type(value['nodes']) is not int or not 0<=value['nodes']<=512
                    or type(value['public_panels']) is not int or value['public_panels']!=0):
                raise ReaderRejected('invalid_missing_panel_progress')
        elif set(frame) not in ({'identity'},{'summary'}):
            raise ReaderRejected('invalid_missing_panel_frame')
    return identity, _control_state(summary,control)


class NativeReader:
    def __init__(self, manifest):
        self.manifest = Path(manifest)
        self._lock = threading.Lock()
        self._child = None
        self._closed = False
        self._panel_cache = None
        self._control_cache = None
        self._public_proof = None

    def _transient(self, reason, context, native_identity=None):
        with self._lock:
            if self._closed:raise ReaderRejected('reader_closed')
            proof=self._public_proof
            if (proof is not None and proof['context']==context
                    and 0<=time.monotonic()-proof['verified_at']<=45
                    and (native_identity is None or native_identity==proof['native_identity'])):
                # Hints carry no rows, Live state or heartbeat. A subsequent C
                # lookup still proves its full public path and fresh controls.
                if reason=='native_timeout' and self._panel_cache is None:
                    self._panel_cache=proof['hint']
                raise ReadTemporarilyUnavailable(reason,proof['identity'])
        raise ReaderRejected(reason)

    def _cache_hint(self, processes, image_sha, *, state_only=False):
        if state_only:
            value = self._control_cache
            if (value is None or value['generation'] != processes or value['image'] != image_sha
                    or not value.get('control_group')):
                return None
            identity = value['identity']
            return f"{identity['hwnd']},{identity['windows_pid']},{value['control_group']}"
        value = self._panel_cache
        if value is None or value['generation'] != processes or value['image'] != image_sha or not value['panels']:
            return None
        identity, panels = value['identity'], value['panels']
        return f"{identity['hwnd']},{identity['windows_pid']},{panels.get('comments',0)},{panels.get('gifts',0)},{value.get('control_group',0)}"

    def close(self):
        with self._lock:
            self._closed = True
            self._panel_cache=self._control_cache=self._public_proof=None
            child = self._child
        if child is not None and child.poll() is None:
            try:
                # Only the fresh session created by this reader, never the
                # Companion, shared Wine server, game, or another reader.
                if os.getpgid(child.pid) == child.pid:
                    os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _run(self, command, env, *, timeout, data=None):
        # An anonymous file cannot delay communicate() waiting for a descendant
        # to close diagnostic stderr. Only bounded fixed records are read back.
        with tempfile.TemporaryFile() as trace:
            with self._lock:
                if self._closed or self._child is not None:
                    raise ReaderRejected('reader_closed_or_busy')
                child = subprocess.Popen(command, env=env, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=trace, start_new_session=True)
                self._child = child
            try:
                deadline=time.monotonic()+timeout
                first=True;exited_output=None;partial=b''
                while True:
                    with self._lock:
                        if self._closed:raise ReaderRejected('reader_closed')
                    remaining=deadline-time.monotonic()
                    if remaining<=0:
                        raise subprocess.TimeoutExpired(command,timeout,output=partial)
                    if exited_output is not None:
                        # A failed terminal boundary cannot be completed by a
                        # descendant's later writes. Keep the original deadline.
                        time.sleep(min(.05,remaining))
                        continue
                    try:
                        raw,_=child.communicate(data if first else None,timeout=min(.05,remaining))
                        break
                    except subprocess.TimeoutExpired as pending:
                        first=False;partial=pending.output or b''
                        if len(partial)>1024*1024:raise ReaderRejected('native_output_limit')
                        code=child.poll()
                        if time.monotonic()<deadline and type(code) is int:
                            exited_output=drain_exited_pipe(child.stdout,partial)
                            if len(exited_output)>1024*1024:raise ReaderRejected('native_output_limit')
                            partial=exited_output
                            if terminal_envelope(exited_output):
                                raw=exited_output
                                break
                if len(raw) > 1024 * 1024:
                    raise ReaderRejected('native_output_limit')
                with self._lock:
                    if self._closed:
                        raise ReaderRejected('reader_closed')
                return child.returncode, raw
            except subprocess.TimeoutExpired as error:
                # pread does not move the descriptor offset shared with Wine.
                trace_raw=os.pread(trace.fileno(),65536,0) if os.fstat(trace.fileno()).st_size<=65536 else None
                error.native_progress=timeout_progress(trace_raw,error.output)
                code=child.poll()
                error.native_transport={'returncode':code if type(code) is int else None,
                    'summary_frames':timeout_summary_count(error.output)}
                raise
            finally:
                if child.poll() is None:
                    try:
                        if os.getpgid(child.pid) == child.pid:
                            os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        child.wait(timeout=.2)
                    except subprocess.TimeoutExpired:
                        pass
                # EOF belongs to the whole descendant tree, not just this PID.
                # Closing our own pipe never waits for an inherited writer.
                for name in ('stdin','stdout','stderr'):
                    stream=getattr(child,name,None)
                    if stream is not None:stream.close()
                with self._lock:
                    if self._child is child:
                        self._child = None

    def snapshot(self, *, enabled=False):
        return self._snapshot(enabled=enabled, state_only=False)

    def control_state(self, *, enabled=False):
        return self._snapshot(enabled=enabled, state_only=True)

    def _snapshot(self, *, enabled, state_only):
        try:
            return self._snapshot_impl(enabled=enabled,state_only=state_only)
        except ReadTemporarilyUnavailable:
            raise  # Only the authenticated native branch may retain its proof.
        except Exception:
            with self._lock:
                self._panel_cache=self._control_cache=self._public_proof=None
            raise

    def _snapshot_impl(self, *, enabled, state_only):
        if enabled is not True:
            with self._lock:
                self._panel_cache=self._control_cache=self._public_proof=None
            if state_only:
                return {'source':'companion_visible_ui', 'live_state':'unknown'}
            return {'source': 'companion_visible_ui', 'connection': 'disconnected', 'rows': []}
        with self._lock:
            if self._closed:
                raise ReaderRejected('reader_closed')
        config, digest = private_json(self.manifest)
        required = {'schema', 'scope', 'image_path', 'image_sha256', 'prefix', 'runtime_env',
                    'helper_path', 'helper_sha256', 'helper_so_sha256'}
        if (set(config) - required - {'media_transport','gift_catalog','simpledom_compat'} or not required <= config.keys()
                or type(config['schema']) is not int or config['schema'] != 1
                or config['scope'] != 'companion_visible_ui'
                or any(type(config[key]) is not str or not re.fullmatch('[a-f0-9]{64}', config[key])
                       for key in ('image_sha256', 'helper_sha256', 'helper_so_sha256'))):
            raise ReaderRejected('manifest_rejected')
        image, helper = Path(config['image_path']), Path(config['helper_path'])
        if image.name != '直播伴侣.exe' or helper.name != 'visible_native.exe' or not Path(config['prefix']).is_absolute():
            raise ReaderRejected('manifest_target_rejected')
        dependencies = compat_files(config)
        def verify_files():
            for path, expected, external in [(image, config['image_sha256'], True),
                    (helper, config['helper_sha256'], False),
                    (Path(str(helper) + '.so'), config['helper_so_sha256'], False), *dependencies]:
                if file_hash(path, image=external) != expected:
                    raise ReaderRejected('target_or_helper_changed')
        desktop_unlocked()
        verify_files()
        before = process_identity(config['prefix'], image)
        runtime, runtime_digest = private_json(Path(config['runtime_env']))
        if runtime.get('WINEPREFIX') != config['prefix']:
            raise ReaderRejected('runtime_prefix_rejected')
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'LANG': 'C.UTF-8', 'WINEDEBUG': '-all'}
        for key in ('WINEPREFIX', 'WINEARCH', 'WINELOADER', 'WINESERVER', 'WINEDLLPATH', 'LD_LIBRARY_PATH'):
            if key in runtime:
                if type(runtime[key]) is not str:
                    raise ReaderRejected('runtime_value_rejected')
                env[key] = runtime[key]
        env.update(display_environment(config['prefix']))
        image_argument = ('Z:' + str(image).replace('/', '\\')).encode().hex()
        with self._lock:
            hint = self._cache_hint(before, config['image_sha256'], state_only=state_only)
            if state_only:
                self._control_cache = None
            else:
                self._panel_cache = None  # A failed call discards the old hint.
        command = [str(helper), 'state' if state_only else 'snapshot', str(time.time()+7), image_argument]
        if hint is not None:
            command.append(hint)
        def verify_context():
            desktop_unlocked()
            verify_files()
            if (private_json(self.manifest)[1]!=digest
                    or private_json(Path(config['runtime_env']))[1]!=runtime_digest
                    or process_identity(config['prefix'],image)!=before):
                raise ReaderRejected('configuration_or_process_changed')
        context=(before,config['image_sha256'],digest,runtime_digest)
        try:
            code, raw = self._run(command, env, timeout=8)
        except subprocess.TimeoutExpired as error:
            verify_context()  # A lock/config/process failure always wins over timeout.
            try:
                if not state_only:self._transient('native_timeout',context)
                raise ReaderRejected('native_timeout')
            except ReaderRejected as rejected:
                rejected.native_progress=fixed_progress(getattr(error,'native_progress',None))
                rejected.native_transport=fixed_transport(getattr(error,'native_transport',None))
                raise rejected from None
        verify_context()
        if code==3 and not state_only:
            native_identity, live_state = missing_public_panels(raw)
            if live_state=='offline':
                # A complete START proof is an explicit boundary even when
                # the public panes are absent. Never resume the old batch.
                raise ReaderRejected('public_room_offline')
            self._transient('public_panel_temporarily_missing',context,native_identity)
        if code:
            raise ReaderRejected('native_snapshot_failed')
        fresh_cache, fresh_gifts = {}, {}
        if state_only:
            result = parse_control_frames(raw, before, config['image_sha256'], cache_out=fresh_cache)
        else:
            result = parse_frames(raw, before, config['image_sha256'], cache_out=fresh_cache, gift_out=fresh_gifts)
        # media_transport is a tolerated legacy manifest field, never queried.
        verify_context()
        if not state_only:
            gift_values(result, config, fresh_gifts)
        with self._lock:
            if self._closed:
                raise ReaderRejected('reader_closed')
            if state_only:
                self._control_cache = {'generation':before, 'image':config['image_sha256'], **fresh_cache}
            else:
                self._panel_cache = {'generation':before, 'image':config['image_sha256'], **fresh_cache}
                self._public_proof={'context':context,'identity':result['identity'],
                    'native_identity':fresh_cache['identity'],'verified_at':time.monotonic(),
                    'hint':self._panel_cache}
        return result


class NativeSnapshot(NativeReader):
    """Callable transport expected by the existing background visible feed."""
    def __init__(self, root, manifest_path):
        if Path(root).resolve() != ROOT:
            raise ReaderRejected('project_root_mismatch')
        super().__init__(manifest_path)

    def __call__(self):
        return self.snapshot(enabled=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--enabled', action='store_true')
    options = parser.parse_args()
    try:
        print(json.dumps(NativeReader(options.manifest).snapshot(enabled=options.enabled), ensure_ascii=False))
    except Exception:
        print(json.dumps({'source': 'companion_visible_ui', 'connection': 'disconnected', 'error': 'visible_reader_unavailable'}))
        raise SystemExit(1)
