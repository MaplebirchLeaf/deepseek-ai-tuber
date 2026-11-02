#!/usr/bin/env python3
"""Prepare a version/hash-pinned local interoperability patch; never apply or restart."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import re
from datetime import datetime, timezone

EXPECTED = {'main.js': '726ddddbfc9e5572abeea74b4968120f473767c34b4d5c4364fefdcd8bd27ede',
            'resource/js/42303.3878a87e.js': '2f4db45c654fcf9f60228ed8136986ac9aaaf4722f6e256e168243c491c9f06f'}
MODULES = ['app-main.cjs', 'projection.cjs', 'queue.cjs', 'renderer.cjs']
def sha(data): return hashlib.sha256(data).hexdigest()
def private_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink(): raise ValueError('review_directory_must_not_be_symlink')
    path.chmod(0o700)
    if stat.S_IMODE(path.stat().st_mode) != 0o700: raise ValueError('review_requires_private_filesystem')
def write(path, data):
    private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally: os.close(fd)
def prepare(app, output, owner_file, transport, runtime):
    app = app.resolve(); here = Path(__file__).resolve().parent
    originals = {}
    for relative, digest in EXPECTED.items():
        path=app/relative
        if path.is_symlink() or not path.is_file(): raise ValueError('unexpected_app_file')
        data=path.read_bytes()
        if sha(data) != digest: raise ValueError('app_hash_mismatch')
        originals[relative]=data
    # All source hashes are checked before creating any owner token or review output.
    private_dir(owner_file.parent)
    if owner_file.exists():
        if owner_file.is_symlink() or stat.S_IMODE(owner_file.stat().st_mode)!=0o600 or owner_file.stat().st_uid!=os.getuid(): raise ValueError('unsafe_owner_file')
        owner=json.loads(owner_file.read_text())
        if set(owner)!={'protocol','token','transport_path','runtime_env_path'} or owner['protocol']!=1 or not isinstance(owner['token'],str) or not re.fullmatch('[a-f0-9]{64}',owner['token']): raise ValueError('unexpected_owner_file')
    else:
        owner={'protocol':1,'token':secrets.token_hex(32),'transport_path':str(transport.resolve()),'runtime_env_path':str(runtime.resolve())}
        write(owner_file, json.dumps(owner).encode())
    if output.exists(): raise ValueError('review_output_already_exists')
    private_dir(output)
    win_owner='Z:'+str(owner_file.resolve()).replace('/','\\')
    main_anchor='global.__mediasdk_ipc__=ee.instance.ipc,'
    install='global.__dfy_public_events_v1__=(()=>{try{return require(require("path").join(__dirname,"deepseek-public-events","app-main.cjs")).install({ipcMain:e.electron.ipcMain,getHome:()=>r(81216).WindowSimpleManager.getInstance().get("home"),getSnapshot:()=>r(83087).getInstance().callByNode("GET_LIVE_RUNTIME_SNAPSHOT"),ownerFile:'+json.dumps(win_owner)+'})}catch{return null}})(),'
    dispatch_anchor='ee.instance.ipc.handle("MEDIASDK_CALL_FROM_RENDERER_ASYNC",(async(e,t,r)=>{var n,i;try{let e;'
    dispatch='ee.instance.ipc.handle("MEDIASDK_CALL_FROM_RENDERER_ASYNC",(async(e,t,r)=>{if(["DFY_PUBLIC_EVENTS_PROBE","DFY_PUBLIC_EVENTS_POLL","DFY_PUBLIC_EVENTS_ACK"].includes(t)){const s=global.__dfy_public_events_v1__;if(!s)throw Error("public_events_unavailable");return s.dispatch(t,r)}var n,i;try{let e;'
    def forward(messages, source):
        return 'try{window.require(window.require("path").join(window.process.resourcesPath,"app","app.content","deepseek-public-events","renderer.cjs")).forward('+messages+',this,'+json.dumps(source)+')}catch{}'
    legacy_anchor='c.cursor&&(this.cursorRef=c.cursor),this.internalExtRef=c.internalExt;'
    legacy=legacy_anchor+'if(c&&Array.isArray(c.messages))'+forward('c.messages','legacy-public-fetch-v1')+';'
    next_anchor='for(const e of R)M=e.now,I=I.concat(e.messages);'
    next_receive=next_anchor+'if(R.length>0)'+forward('I','next-public-receive-v1')+';'
    operations=[('main.js',main_anchor,main_anchor+install),('main.js',dispatch_anchor,dispatch),('resource/js/42303.3878a87e.js',legacy_anchor,legacy),('resource/js/42303.3878a87e.js',next_anchor,next_receive)]
    staged={k:v.decode('utf-8') for k,v in originals.items()};ops=[]
    for relative,anchor,replacement in operations:
        if staged[relative].count(anchor)!=1: raise ValueError('patch_anchor_not_unique')
        staged[relative]=staged[relative].replace(anchor,replacement,1)
        ops.append({'file':relative,'anchor':anchor,'replacement':replacement})
    files=[]
    for relative,data in originals.items():
        candidate=staged[relative].encode()
        write(output/'backup'/relative,data);write(output/'staged'/relative,candidate)
        files.append({'file':relative,'before_sha256':sha(data),'after_sha256':sha(candidate),'backup':str(output/'backup'/relative),'staged':str(output/'staged'/relative)})
    modules=[]
    for name in MODULES:
        data=(here/name).read_bytes();target=output/'staged/deepseek-public-events'/name;write(target,data)
        modules.append({'file':'deepseek-public-events/'+name,'sha256':sha(data),'staged':str(target)})
    plan={'prepared_only':True,'app_not_modified':True,'app_not_restarted':True,'platform_network_calls':0,'target_version':'13.2.3.536865543','app_root':str(app),'owner_file':str(owner_file),'token_omitted':True,'files':files,'new_modules':modules,'operations':ops,
          'apply_gate':'Root reviews adapters, hashes and backups, stops the existing companion normally, verifies current hashes match before_sha256, then copies only staged files; restart via original isolated launcher. Restore uses backup files/hashes. No cookie or account-file changes.',
          'validation_boundary':'Pure fixture tests only. waiting_live until actual official public-room status2 + same-room fresh heartbeat. Real message receipt still requires later authorized public trial.'}
    write(output/'plan.json',json.dumps(plan,ensure_ascii=False,indent=2).encode())
    return plan
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-root',type=Path,required=True)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args();base=Path.home()/'.local/share/deepseek-ai-tuber/companion-events'
    output=args.output or base/('review-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    plan=prepare(args.app_root,output,base/'owner.json',Path.home()/'.local/share/dafeiyu/companion-control/pipe_client.exe',Path.home()/'.local/share/dafeiyu/wine11-wayland-trial/runtime-env.json')
    print(json.dumps({'prepared_only':True,'plan':str(output/'plan.json'),'owner_file':plan['owner_file'],'file_count':len(plan['files']),'new_module_count':len(plan['new_modules']),'token_omitted':True}))
