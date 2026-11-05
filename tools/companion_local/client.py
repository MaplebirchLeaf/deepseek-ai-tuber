#!/usr/bin/env python3
# Part of dafeiyu-ai-vtuber; see ../../LICENSE (GPL-3.0).
"""One allowlisted local companion call. --validate-only never launches Wine."""
import argparse
import json
import math
import ntpath
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
UDP = 'udp://127.0.0.1:17532?localaddr=127.0.0.1&fifo_size=65536&overrun_nonfatal=1'
CHANNEL = 'MEDIASDK_CALL_FROM_RENDERER_ASYNC'
ENCODERS = {'x264','ByteVC0','ByteVC1','H264_QSV','HEVC_QSV','H264_QSV_EX','HEVC_QSV_EX',
            'H264_NVENC','HEVC_NVENC','H264_NVENC_EX','HEVC_NVENC_EX','H264_AMF','HEVC_AMF',
            'H264_AMF_EX','HEVC_AMF_EX','HEVC_INTEL'}

def require(test, message):
    if not test:
        raise ValueError(message)

def source_id(value):
    require(isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F-]{36}', value), 'Source ID must be a UUID.')
    uuid.UUID(value)

def loopback_payload(value):
    expected = {'url':UDP,'hardwareDecode':False,'bufferSize':2,'timeout':10,
                'activeRestartPlay':False,'playEndNoDisplay':False,'linearAlpha':False,
                'ffmpegOptions':'','colorRange':3}
    require(isinstance(value, dict) and set(value) == set(expected)
            and all(type(value[key]) is type(wanted) and value[key] == wanted
                    for key, wanted in expected.items()),
            'Source payload must equal the fixed loopback test preset.')

def manual_tuning_patch(value, resolution):
    message = 'Manual tuning must contain exactly the matching 1080p resolution and integer 30 fps.'
    require(isinstance(value, str), message)
    def unique_fields(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), message)
        return result
    try:
        patch = json.loads(value, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise ValueError(message) from None
    require(isinstance(patch, dict) and set(patch) == {'resolution','fps'}
            and isinstance(patch['resolution'], list)
            and all(type(v) is int for v in patch['resolution'])
            and patch['resolution'] == resolution
            and type(patch['fps']) is int and patch['fps'] == 30, message)

def validate(value):
    require(isinstance(value, dict) and set(value) == {'method','args'}, 'Use exactly method and args.')
    method, args = value['method'], value['args']
    require(isinstance(method, str) and isinstance(args, list), 'Invalid method/args types.')
    if method in ('getVideoFormats','stopRecord'):
        require(args == [], 'This method takes no arguments.')
    elif method in ('getSourceData','getAudioData','setCurrentActiveSource'):
        require(len(args) == (2 if method == 'setCurrentActiveSource' else 1), 'Invalid source arguments.')
        source_id(args[0])
        if method == 'setCurrentActiveSource':
            require(type(args[1]) is int and args[1] == 0, 'Only canvas 0 is allowed.')
    elif method == 'updateSourceAudio':
        require(len(args) == 3 and args[2] is True, 'Only source audio may change.')
        source_id(args[0])
        patch = args[1]
        require(isinstance(patch, dict), 'One finite source audio patch is required.')
        output_only = (set(patch) == {'monitorType'} and type(patch['monitorType']) is int
                       and patch['monitorType'] == 1)
        bounded_delay = (set(patch) == {'syncOffset'} and type(patch['syncOffset']) is int
                         and 0 <= patch['syncOffset'] <= 900)
        require(output_only or bounded_delay,
                'Use output-only monitoring or an integer source delay of 0–900 ms, separately.')
    elif method == 'updateSource':
        require(len(args) == 3 and args[0] == 'onlineMedia', 'Only onlineMedia reload is allowed.')
        source_id(args[1])
        loopback_payload(args[2])
    elif method == 'addSource':
        require(len(args) == 1 and isinstance(args[0], dict), 'One source object required.')
        item = args[0]
        require(set(item) == {'name','type','viewIndex','secondSource','liveScene','payload'}, 'Unexpected source fields.')
        require(isinstance(item['name'], str) and 0 < len(item['name']) <= 80 and not any(ord(c)<32 for c in item['name']), 'Invalid source name.')
        require(item['type'] == 'onlineMedia' and type(item['viewIndex']) is int and item['viewIndex'] == 0
                and item['secondSource'] is False and item['liveScene'] == '', 'Only primary local onlineMedia is allowed.')
        loopback_payload(item['payload'])
    elif method == 'CANVAS_CALL':
        require(len(args) == 1 and isinstance(args[0], dict), 'One canvas call required.')
        call = args[0]
        require(set(call) == {'type','index','path','argArray'} and call['type'] == 'APPLY'
                and type(call['index']) is int and call['index'] == 0, 'Only read-only APPLY on canvas 0 is allowed.')
        path, values = call['path'], call['argArray']
        require(isinstance(path, list) and len(path) == 1 and isinstance(values, list), 'Invalid canvas path.')
        allowed = {'getSettings': [[]], 'getVideoEncoders': [[True]],
                   'getStreamId': [['DEFAULT'], ['RECORD']], 'getStreamInfo': [['RECORD']]}
        require(isinstance(path[0], str) and path[0] in allowed and values in allowed[path[0]], 'Canvas operation is not allowlisted.')
        if path[0] == 'getVideoEncoders':
            require(len(values) == 1 and values[0] is True, 'Encoder argument must be true.')
    elif method == 'startRecord':
        require(len(args) == 1 and isinstance(args[0], dict) and set(args[0]) == {'videoEnc','params','vpaasConfig'}, 'Invalid recording arguments.')
        item = args[0]
        require(item['params'] == {} and item['vpaasConfig'] == '{}', 'Recording may not carry push parameters.')
        enc = item['videoEnc']
        require(isinstance(enc, dict) and enc.get('name') in ENCODERS, 'Use a source-verified encoder name.')
        require(set(enc) <= {'name','codec','hardware','deviceName','adapterName','adapterLuid','activeLuid','index'}, 'Unexpected encoder fields.')
        require(all(isinstance(v, (str,int,bool)) and len(str(v)) <= 256 for v in enc.values()), 'Invalid encoder values.')
        if 'index' in enc:
            require(type(enc['index']) is int and 0 <= enc['index'] <= 0xffffffff, 'Encoder index must be a nonnegative uint32 integer.')
    elif method == 'updateSettings':
        require(len(args) == 1 and isinstance(args[0], dict) and bool(args[0]), 'One nonempty settings object required.')
        changes = args[0]
        require(set(changes) <= {'resolution','fps','recordFolder','videoSaveFormat','smartRecommendTuningPatchJson'}, 'Only local video/record settings may change.')
        if 'resolution' in changes:
            require(changes['resolution'] in ([1920,1080],[1080,1920]) and all(type(v) is int for v in changes['resolution']), 'Only 1080p canvas dimensions are allowed.')
        if 'fps' in changes:
            require(type(changes['fps']) is int and changes['fps'] == 30, 'Only 30 fps is allowed.')
        if 'smartRecommendTuningPatchJson' in changes:
            require('resolution' in changes and 'fps' in changes,
                    'Manual tuning requires resolution and fps in the same patch.')
            manual_tuning_patch(changes['smartRecommendTuningPatchJson'], changes['resolution'])
        if 'videoSaveFormat' in changes:
            require(changes['videoSaveFormat'] == 'mkv', 'Only local MKV recording is allowed.')
        if 'recordFolder' in changes:
            folder = changes['recordFolder']
            require(isinstance(folder,str) and len(folder) <= 1024 and not any(ord(c)<32 for c in folder), 'Invalid local record folder.')
            drive, tail = ntpath.splitdrive(folder)
            require(drive.lower() in ('c:','z:') and tail.startswith(('\\','/')) and not tail.startswith(('\\\\','//'))
                    and ':' not in tail and not any(part == '..' for part in re.split(r'[\\/]',tail)), 'Recording requires an absolute local C: or Z: folder.')
    else:
        raise ValueError('Method is not allowlisted.')
    return method, args

def app_running(prefix):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            lead = ' '.join(x.decode(errors='replace').lower().replace('\\','/')
                            for x in (proc/'cmdline').read_bytes().split(b'\0')[:2])
            if '/webcast_mate/' not in lead or '.exe' not in lead:
                continue
            env = dict(x.split(b'=',1) for x in (proc/'environ').read_bytes().split(b'\0') if b'=' in x)
            if env.get(b'WINEPREFIX', b'').decode() == prefix:
                return True
        except OSError:
            continue
    return False


def display_environment(prefix, *, proc_root=Path('/proc')):
    """Use the unique current main application's display, never a saved boot cookie."""
    require(isinstance(prefix, str) and Path(prefix).is_absolute(), 'Invalid companion prefix.')
    matches = []
    def started(process):
        fields = (process / 'stat').read_text().rsplit(')', 1)[1].split()
        require(len(fields) > 19 and fields[0] not in ('Z', 'X') and fields[19].isdigit(),
                'Companion process identity unavailable.')
        return fields[19]
    for process in Path(proc_root).iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            raw_args = (process / 'cmdline').read_bytes()
            args = [value.decode() for value in raw_args.split(b'\0') if value]
            if not args or any(value.startswith('--type=') for value in args):
                continue
            paths = [value.replace('\\', '/').casefold().removeprefix('z:') for value in args[:2]]
            if not any(re.fullmatch(r'/[^\x00-\x1f\x7f]*/webcast_mate/[0-9]+(?:\.[0-9]+){1,4}/直播伴侣\.exe', value) for value in paths):
                continue
            before = started(process)
            raw_env = dict(value.split(b'=', 1) for value in
                           (process / 'environ').read_bytes().split(b'\0') if b'=' in value)
            if raw_env.get(b'WINEPREFIX', b'').decode() != prefix:
                continue
            require(started(process) == before and process.stat().st_uid == os.getuid(),
                    'Companion process changed during display lookup.')
            display = {key: raw_env[key.encode()].decode() for key in
                       ('DISPLAY', 'XAUTHORITY', 'WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR')
                       if raw_env.get(key.encode())}
            matches.append((process, before, raw_args, display))
        except (OSError, UnicodeError, IndexError):
            continue
    require(len(matches) == 1, 'Exactly one owned companion main process is required; no Wine process started.')
    process, before, raw_args, display = matches[0]
    require(all(len(value) <= 4096 and not any(ord(c) < 32 or ord(c) == 127 for c in value)
                for value in display.values()), 'Invalid companion display environment.')
    require('DISPLAY' not in display or re.fullmatch(r':[0-9]{1,5}(?:\.[0-9]{1,3})?', display['DISPLAY']),
            'Only a local companion display is allowed.')
    require('WAYLAND_DISPLAY' not in display or re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}', display['WAYLAND_DISPLAY']),
            'Invalid local Wayland display.')
    require(all(key not in display or Path(display[key]).is_absolute()
                for key in ('XAUTHORITY', 'XDG_RUNTIME_DIR')), 'Invalid companion display path.')
    require(bool(display.get('DISPLAY')) or bool(display.get('WAYLAND_DISPLAY') and display.get('XDG_RUNTIME_DIR')),
            'Companion has no usable display; no Wine process started.')
    require(started(process) == before and process.stat().st_uid == os.getuid()
            and (process / 'cmdline').read_bytes() == raw_args,
            'Companion process changed during display lookup.')
    return display

def audio_settings(data):
    require(isinstance(data, dict), 'Audio properties must be an object.')
    result = {}
    for key in ('volume','balancing','monitorType','syncOffset','isDownmixMono'):
        if key not in data:
            continue
        value = data[key]
        valid = type(value) in (int, float) and math.isfinite(value)
        if key == 'monitorType':
            valid = type(value) is int and 0 <= value <= 3
        elif key == 'isDownmixMono':
            valid = type(value) is bool
        require(valid, 'Invalid public audio property.')
        result[key] = value
    return result

def filtered(method, args, data):
    if method == 'getAudioData':
        if data is None:
            return None
        result = audio_settings(data)
        if 'setting' in data:
            result['setting'] = audio_settings(data['setting'])
        return result
    if method == 'getSourceData' and isinstance(data, str):
        item = json.loads(data)
        require(isinstance(item, dict), 'Source reply is not an object.')
        payload = item.get('payload', {})
        result = {k:item[k] for k in ('type','name','viewIndex','secondSource','liveScene','transform','clip') if k in item}
        result['payload'] = {k:payload[k] for k in ('hardwareDecode','bufferSize','timeout','activeRestartPlay','playEndNoDisplay','linearAlpha','colorRange') if k in payload}
        result['loopback_url_matches'] = payload.get('url') == UDP
        result['audio_setting'] = audio_settings(payload.get('audio',{}).get('setting',{}))
        return result
    if method == 'CANVAS_CALL':
        kind = args[0]['path'][0]
        if kind == 'getSettings' and isinstance(data, dict):
            return {k:data[k] for k in ('recordFolder','videoSaveFormat','useFMP4','fps','resolution','bitrate','videoEnc','newVideoEnc','encoderCore','encDeviceName') if k in data}
        if kind == 'getStreamInfo' and isinstance(data, dict):
            return {'file':data.get('file'), 'type':data.get('streamInfo',{}).get('type'), 'id':data.get('id')}
    return data

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-env', type=Path, help='Use the running companion\'s exact Wine environment JSON.')
    parser.add_argument('--transport', type=Path, default=HERE/'pipe_client.exe',
                        help='Existing private Winelib transport executable (default: next to this script).')
    parser.add_argument('--timeout-ms', type=int, default=15000)
    parser.add_argument('--validate-only', action='store_true')
    options = parser.parse_args()
    require(500 <= options.timeout_ms <= 30000, 'Timeout must be 500–30000 ms.')
    raw = sys.stdin.buffer.read(16385)
    require(len(raw) <= 16384, 'Request exceeds 16 KiB.')
    method, args = validate(json.loads(raw))
    if options.validate_only:
        print(json.dumps({'ok':True,'validated':method,'api_calls':0}, ensure_ascii=False))
        return 0
    require(options.runtime_env is not None, '--runtime-env is required; validation is available without it.')
    transport = options.transport.expanduser().resolve()
    require(transport.is_file(), 'Compile the private transport first, then provide --transport.')
    settings = json.loads(options.runtime_env.read_text())
    prefix = settings.get('WINEPREFIX')
    require(isinstance(prefix, str) and Path(prefix).is_absolute() and app_running(prefix), 'No running companion in the selected prefix; no Wine process started.')
    require(all(isinstance(settings.get(k),str) and Path(settings[k]).is_absolute() and Path(settings[k]).is_file()
                for k in ('WINELOADER','WINESERVER')), 'Exact existing WINELOADER/WINESERVER paths required.')
    env = {key: os.environ[key] for key in ('PATH','HOME','USER','LOGNAME','LANG','LC_ALL','TMPDIR','DBUS_SESSION_BUS_ADDRESS') if key in os.environ}
    for key in ('WINEPREFIX','WINEARCH','WINELOADER','WINESERVER','WINEDLLPATH','LD_LIBRARY_PATH','PULSE_SINK','PULSE_SOURCE'):
        if key in settings:
            require(isinstance(settings[key],str), 'Runtime environment values must be strings.')
            env[key] = settings[key]
    env.update(display_environment(prefix))
    env['WINEDEBUG'] = '-all'
    if method == 'updateSettings' and 'recordFolder' in args[0]:
        drive, tail = ntpath.splitdrive(args[0]['recordFolder'])
        parts = [part for part in re.split(r'[\\/]',tail) if part]
        folder = (Path(prefix)/'drive_c').joinpath(*parts) if drive.lower() == 'c:' else Path('/').joinpath(*parts)
        require(folder.is_dir(), 'Local recording directory must already exist; client does not create it.')
    call_id = str(uuid.uuid4())
    request = {'type':'invoke','channel':CHANNEL,'data':[method,args],'callId':call_id}
    run = subprocess.run([str(transport), str(options.timeout_ms)],
                         input=json.dumps(request,ensure_ascii=True,separators=(',',':')).encode(),
                         stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=options.timeout_ms/1000+5)
    require(len(run.stdout) <= 262145, 'Reply exceeds output limit.')
    reply = json.loads(run.stdout)
    if run.returncode:
        print(json.dumps({'ok':False,'method':method,'transport':reply,'automatic_retries':0}))
        return 1
    require(reply.get('type') == 'invoke-res' and reply.get('callId') == call_id and reply.get('channel') == CHANNEL, 'Response identity mismatch.')
    print(json.dumps({'ok':True,'method':method,'call_id':call_id,'data':filtered(method,args,reply.get('data')),
                      'automatic_retries':0},ensure_ascii=False))
    return 0

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError,TypeError,KeyError,OSError,subprocess.TimeoutExpired) as error:
        # Do not echo untrusted request bodies, credentials or child stderr.
        print(json.dumps({'ok':False,'error_type':type(error).__name__,
                          'message':str(error) if isinstance(error,ValueError) and not isinstance(error,json.JSONDecodeError) else 'Local client failed; no automatic retry.'},ensure_ascii=False))
        raise SystemExit(1)
