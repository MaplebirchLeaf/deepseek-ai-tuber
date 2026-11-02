const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const candidate = path.join(os.homedir(), '.bun/bin/bun');
const bun = process.env.BUN_BIN || (fs.existsSync(candidate) ? candidate : 'bun');

test('admin artifacts match source without rewriting shipped files',()=>{
  const targets=['ui/admin/assets/admin.js','ui/admin/assets/admin.css'];
  const times=targets.map(file=>fs.statSync(file).mtimeMs);
  assert.match(execFileSync(bun,['tools/build_admin.mjs','--check'],{encoding:'utf8'}),/up to date/);
  assert.deepEqual(targets.map(file=>fs.statSync(file).mtimeMs),times);
});

test('admin check rejects stale output and does not overwrite it',()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'dafeiyu-admin-build-'));
  try {
    fs.mkdirSync(path.join(root,'tools'),{recursive:true});
    fs.cpSync('ui/admin/src',path.join(root,'ui/admin/src'),{recursive:true});
    fs.copyFileSync('tools/build_admin.mjs',path.join(root,'tools/build_admin.mjs'));
    fs.mkdirSync(path.join(root,'ui/admin/assets'),{recursive:true});
    const output=path.join(root,'ui/admin/assets/admin.js');fs.writeFileSync(output,'stale\n');
    assert.throws(()=>execFileSync(bun,[path.join(root,'tools/build_admin.mjs'),'--check'],{encoding:'utf8',stdio:'pipe'}),error=>error.status===1&&/is stale/.test(error.stderr));
    assert.equal(fs.readFileSync(output,'utf8'),'stale\n');
  } finally {fs.rmSync(root,{recursive:true,force:true});}
});

test('API writes use same-origin operator headers and preserve conflict errors',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {api,ApiError} from './ui/admin/src/api.ts';
    globalThis.window={setTimeout};
    let sent;
    globalThis.fetch=async(path,options)=>{sent={path,options};return new Response(JSON.stringify({code:200,data:{saved:true}}),{status:200});};
    assert.deepEqual(await api('/api/config','PUT',{revision:'r',config:{}}),{saved:true});
    assert.equal(sent.options.headers['X-Dafeiyu-Operator'],'1');
    assert.equal(sent.options.credentials,'same-origin');
    assert.equal(sent.options.redirect,'error');
    globalThis.fetch=async()=>new Response(JSON.stringify({code:409,message:'配置版本冲突'}),{status:409});
    await assert.rejects(api('/api/config','PUT',{}),error=>error instanceof ApiError&&error.status===409&&error.message==='配置版本冲突');
    await assert.rejects(api('https://outside.example/api/config'),/不支持/);
    globalThis.fetch=async()=>{throw new Error('private upstream detail');};
    await assert.rejects(api('/api/status'),error=>error instanceof ApiError&&!error.message.includes('private'));
  `],{encoding:'utf8',stdio:'pipe'});
});

test('button completion preserves disabled state and ignores duplicate clicks while busy',async()=>{
  const {button,setDisabled}=require('../../ui/admin/src/dom.ts');
  let click;
  const node={dataset:{},isConnected:true,disabled:false,addEventListener:(event,listener)=>{if(event==='click')click=listener;}};
  global.document={createElement:()=>node};
  let release,calls=0;
  button('delete',async()=>{calls++;await new Promise(resolve=>release=resolve);setDisabled(node,true);});
  const first=click();await click();assert.equal(calls,1);
  release();await first;assert.equal(node.disabled,true);
  delete global.document;
});

test('configuration controls show effective defaults without changing saved values and have exact labels',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {bound} from './ui/admin/src/forms.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},
      append(...nodes){this.children.push(...nodes);},
      setAttribute(name,value){this.attributes[name]=value;},addEventListener(){}})};
    const draft=new ConfigDraft();draft.load({revision:'r',config:{chatgpt:{}}});
    const ctx={draft,changed(){}};
    const name=bound(ctx,'角色 ID',['chatgpt','character_id'],{fallback:'main'}).children[1];
    const enabled=bound(ctx,'启用上下文记忆',['chatgpt','memory','enabled'],{kind:'checkbox',fallback:true}).children[1];
    assert.equal(name.value,'main');assert.equal(name.attributes['aria-label'],'角色 ID');
    assert.equal(enabled.checked,true);assert.equal(draft.dirty,false);
    assert.deepEqual(draft.payload().config,{chatgpt:{}});
  `],{encoding:'utf8',stdio:'pipe'});
});

test('brain request count accepts zero while token bounds and unrelated settings stay intact',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {brainPage} from './ui/admin/src/views/settings.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    function nodes(node) {return [node,...node.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},events:{},
      append(...children){this.children.push(...children);},
      setAttribute(name,value){this.attributes[name]=value;},
      addEventListener(name,listener){this.events[name]=listener;},
      querySelector(tag){return nodes(this).find(node=>node!==this&&node.tag===tag);}})};
    const draft=new ConfigDraft();draft.load({revision:'r',config:{chatgpt:{request_limit:3,max_tokens:4096},custom:{keep:true}}});
    const ctx={draft,fieldBuffers:new Map(),invalidFields:new Set(),changed(){}};
    const page=brainPage(ctx);
    const fields=nodes(page);
    const requests=fields.find(node=>node.attributes['aria-label']==='每次启动请求上限');
    const tokens=fields.find(node=>node.attributes['aria-label']==='最大输出 token');
    assert.equal(requests.min,'0');assert.equal(requests.max,'1000');
    assert.equal(tokens.min,'1');assert.equal(tokens.max,'32768');
    assert.ok(fields.some(node=>node.textContent==='0 不设次数上限；速率与急停仍生效。'));
    requests.value='0';requests.events.input();
    assert.equal(draft.payload().config.chatgpt.request_limit,0);
    assert.equal(draft.payload().config.chatgpt.max_tokens,4096);
    assert.deepEqual(draft.payload().config.custom,{keep:true});
  `],{encoding:'utf8',stdio:'pipe'});
});
