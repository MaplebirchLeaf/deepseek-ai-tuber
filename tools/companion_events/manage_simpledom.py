"""Manage the attested SimpleDOM dependency of one running owned Companion."""
from contextlib import contextmanager
from pathlib import Path
import argparse
import fcntl
import json
import os
import re
import stat
import sys

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from tools.companion_events import visible_native as native


@contextmanager
def private_lock(manifest):
    descriptor=os.open(manifest.parent/'simpledom-management.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1):
            raise native.ReaderRejected('private_management_lock_required')
        try:fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise native.ReaderRejected('simpledom_management_busy') from None
        yield
    finally:os.close(descriptor)


def manage(manifest,action):
    if type(action) is not str or action not in ('status','install','uninstall'):
        raise native.ReaderRejected('invalid_simpledom_action')
    manifest=Path(manifest)
    config,digest=native.private_json(manifest)
    required={'schema','scope','image_path','image_sha256','prefix','runtime_env',
              'helper_path','helper_sha256','helper_so_sha256'}
    if (not required<=config.keys() or set(config)-required-{'media_transport','gift_catalog','simpledom_compat'}
            or type(config['schema']) is not int or config['schema']!=1 or config['scope']!='companion_visible_ui'
            or any(type(config[key]) is not str or not re.fullmatch('[a-f0-9]{64}',config[key])
                   for key in ('image_sha256','helper_sha256','helper_so_sha256'))
            or type(config['prefix']) is not str or not Path(config['prefix']).is_absolute()):
        raise native.ReaderRejected('manifest_rejected')
    dependencies=native.compat_files(config)
    if not dependencies:raise native.ReaderRejected('simpledom_compat_required')
    image,helper=Path(config['image_path']),Path(config['helper_path'])
    if image.name!='直播伴侣.exe' or helper.name!='visible_native.exe':
        raise native.ReaderRejected('manifest_target_rejected')
    files=[(image,config['image_sha256'],True),(helper,config['helper_sha256'],False),
           (Path(str(helper)+'.so'),config['helper_so_sha256'],False),*dependencies]
    def verify_files():
        for path,expected,external in files:
            if native.file_hash(path,image=external)!=expected:
                raise native.ReaderRejected('target_or_helper_changed')
    with private_lock(manifest):
        native.desktop_unlocked();verify_files()
        before=native.process_identity(config['prefix'],image)
        runtime,runtime_digest=native.private_json(Path(config['runtime_env']))
        if runtime.get('WINEPREFIX')!=config['prefix']:raise native.ReaderRejected('runtime_prefix_rejected')
        environment={'PATH':'/usr/bin:/bin','HOME':str(Path.home()),'LANG':'C.UTF-8','WINEDEBUG':'-all'}
        for key in ('WINEPREFIX','WINEARCH','WINELOADER','WINESERVER','WINEDLLPATH','LD_LIBRARY_PATH'):
            if key in runtime:
                if type(runtime[key]) is not str:raise native.ReaderRejected('runtime_value_rejected')
                environment[key]=runtime[key]
        environment.update(native.display_environment(config['prefix']))
        def verify_context():
            native.desktop_unlocked();verify_files()
            if (native.private_json(manifest)[1]!=digest
                    or native.private_json(Path(config['runtime_env']))[1]!=runtime_digest
                    or native.process_identity(config['prefix'],image)!=before):
                raise native.ReaderRejected('configuration_or_process_changed')
        verify_context()
        runner=native.NativeReader(manifest)
        try:
            code,raw=runner._run([config['simpledom_compat']['registry_helper_path'],action],environment,timeout=8)
        finally:
            runner.close()
            verify_context()
        if len(raw)>1024:raise native.ReaderRejected('invalid_simpledom_receipt')
        result=json.loads(raw)
        if action=='status':
            if (type(result) is not dict or set(result)!={'safe','present','installed'}
                    or any(type(result[key]) is not bool for key in ('safe','installed'))
                    or type(result['present']) is not list or len(result['present'])!=2
                    or any(type(value) is not bool for value in result['present'])
                    or result['installed'] and (not result['safe'] or not all(result['present']))
                    or code!=(0 if result['safe'] else 2)):
                raise native.ReaderRejected('invalid_simpledom_receipt')
        elif (type(result) is not dict or set(result)!={'result'} or type(result['result']) is not int
                or result['result'] not in (0,2,10,20,21,30,31,40,41,50,60,61,62,63,64,65)
                or code!=(0 if result['result']==0 else 2)):
            raise native.ReaderRejected('invalid_simpledom_receipt')
        return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',required=True,type=Path)
    parser.add_argument('action',choices=('status','install','uninstall'))
    args=parser.parse_args()
    try:
        result=manage(args.manifest,args.action)
        print(json.dumps(result))
        sys.exit(0 if result.get('safe',True) and not result.get('result',0) else 2)
    except Exception:
        print(json.dumps({'error':'simpledom_management_failed'}))
        sys.exit(2)
