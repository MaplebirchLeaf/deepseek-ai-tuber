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

test('running actor circuits remain visible and can be rearmed without bypassing emergency stop',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {overviewPage} from './ui/admin/src/views/runtime.ts';
    function nodes(n){return [n,...n.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},children:[],attributes:{},isConnected:true,
      append(...children){this.children.push(...children);},replaceChildren(...children){this.children=children;},
      setAttribute(k,v){this.attributes[k]=v;},addEventListener(){}})};
    const ctx={runtime:{mode:'running',provider_circuit_open:{main:false,pet:true},provider_retry_after_seconds:{pet:29}},status:{},refreshers:[]};
    const page=overviewPage(ctx), all=nodes(page);
    const resume=all.find(n=>n.tag==='button'&&n.textContent==='恢复生成');
    assert.equal(resume.disabled,false);
    const warning=all.find(n=>n.textContent?.includes('小鲸鱼连续模型异常'));
    assert.equal(warning.hidden,false);
    assert.match(warning.textContent,/29 秒后尝试恢复/);
    ctx.runtime={mode:'running',provider_circuit_open:{main:false,pet:false}};
    await Promise.all(ctx.refreshers.map(fn=>fn()));
    assert.equal(resume.disabled,true);assert.equal(warning.hidden,true);
    ctx.runtime={mode:'estopped',provider_circuit_open:{main:false,pet:true}};
    await Promise.all(ctx.refreshers.map(fn=>fn()));
    assert.equal(resume.disabled,true);
    assert.match(warning.textContent,/不会自动恢复生成/);
  `],{encoding:'utf8',stdio:'pipe'});
});

test('game pause explains fixed errors, hides arbitrary details and requires the existing manual resume',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {toolsPage} from './ui/admin/src/views/tools.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    function nodes(node) {return [node,...node.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},events:{},isConnected:true,
      append(...children){this.children.push(...children);},
      setAttribute(name,value){this.attributes[name]=value;},
      addEventListener(name,listener){this.events[name]=listener;}})};
    globalThis.window={setTimeout};
    let state={mode:'manual',autonomy_last_error:'rpc_provider_failed'};
    const calls=[];
    globalThis.fetch=async(path,options)=>{calls.push({path,options});
      return new Response(JSON.stringify({code:200,data:state}),{status:200});};
    const draft=new ConfigDraft();draft.load({revision:'r',config:{}});
    const ctx={draft,refreshers:[],changed(){},task:async()=>undefined};
    const page=toolsPage(ctx), all=nodes(page);
    const warning=all.find(node=>node.attributes['aria-label']==='自主游玩暂停原因');
    assert.ok(warning,'the existing game block must expose a readable failure reason');
    const refresh=ctx.refreshers[1];
    await refresh();
    assert.equal(warning.hidden,false);
    assert.match(warning.textContent,/自主游玩已暂停/);
    assert.match(warning.textContent,/模型请求/);
    assert.match(warning.textContent,/恢复游戏工具/);
    assert.ok(!calls.some(call=>call.path==='/api/game/control'),'render and refresh never resume automatically');
    state={mode:'manual',autonomy_last_error:'PRIVATE_PROVIDER_DETAIL'};
    await refresh();
    assert.match(warning.textContent,/查看运行记录/);
    assert.ok(!nodes(page).some(node=>node.textContent?.includes('PRIVATE_PROVIDER_DETAIL')));
    state={mode:'manual'};await refresh();assert.equal(warning.hidden,true);
    state={mode:'auto',autonomy_last_error:''};await refresh();assert.equal(warning.hidden,true);
    ctx.task=async work=>work();
    assert.ok(!all.some(node=>node.tag==='button'&&node.textContent==='复位'),'game controls cannot offer an unsupported reset action');
    const resume=all.find(node=>node.tag==='button'&&node.textContent==='恢复游戏工具');
    await resume.events.click();
    const controls=calls.filter(call=>call.path==='/api/game/control');
    assert.equal(controls.length,1);assert.deepEqual(JSON.parse(controls[0].options.body),{action:'resume'});
    assert.ok(controls.every(call=>JSON.parse(call.options.body).action!=='reset'));
    assert.equal(draft.dirty,false);
  `],{encoding:'utf8',stdio:'pipe'});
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

test('backup controls keep independent credentials private in drafts and preserve actor personas',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {brainPage} from './ui/admin/src/views/settings.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    function nodes(n){return [n,...n.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},events:{},
      append(...children){this.children.push(...children);},setAttribute(k,v){this.attributes[k]=v;},
      addEventListener(k,v){this.events[k]=v;},querySelector(){return null;}})};
    const original={openai:{api_key:['__DAFEIYU_KEEP_SECRET__']},chatgpt:{preset:'main'},small_character:{preset:'pet'}};
    const draft=new ConfigDraft();draft.load({revision:'r',config:original});
    const all=nodes(brainPage({draft,fieldBuffers:new Map(),invalidFields:new Set(),changed(){}}));
    const byLabel=label=>all.find(n=>n.attributes['aria-label']===label);
    assert.equal(byLabel('备用 API 地址').value,'https://api.deepseek.com');
    assert.equal(byLabel('备用模型 ID').value,'deepseek-flash');
    assert.equal(byLabel('接口切换方式').value,'off');
    assert.equal(draft.dirty,false);
    const secret=byLabel('备用 API Key');assert.equal(secret.type,'password');
    secret.value='backup-fixture';secret.events.input();
    const mode=byLabel('接口切换方式');mode.value='backup';mode.events.input();
    assert.equal(draft.value.llm_failover.api_key,undefined);
    assert.ok(!JSON.stringify(draft.value).includes('backup-fixture'));
    assert.deepEqual(draft.payload().config,{...original,llm_failover:{mode:'backup',api_key:'backup-fixture'}});
    draft.saved({revision:'r2',config:{...original,llm_failover:{mode:'backup',api_key:'__DAFEIYU_KEEP_SECRET__'}}});
    assert.equal(draft.hasPendingSecret(['llm_failover','api_key']),false);
    assert.equal(draft.dirty,false);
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

test('music tool permission displays and saves the Rust canonical field despite conflicting legacy values',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {toolsPage} from './ui/admin/src/views/tools.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    function nodes(node) {return [node,...node.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},events:{},
      append(...children){this.children.push(...children);},
      setAttribute(name,value){this.attributes[name]=value;},
      addEventListener(name,listener){this.events[name]=listener;}})};
    for (const [canonical,legacy] of [[false,true],[true,false],[undefined,true]]) {
      const draft=new ConfigDraft();
      const original={music_agent:{enable:legacy},game_agent:{broadcast_tools:canonical===undefined?{}:{enable:canonical}},
        custom_vendor:{keep:true},openai:{api_key:['__DAFEIYU_KEEP_SECRET__']}};
      draft.load({revision:'r',config:original});
      const ctx={draft,refreshers:[],changed(){},task:async()=>undefined};
      function permission() {
        const fields=nodes(toolsPage(ctx)).filter(node=>node.attributes['aria-label']==='允许主播调用音乐工具');
        assert.equal(fields.length,1);return fields[0];
      }
      const field=permission();assert.equal(field.checked,canonical===true);assert.equal(draft.dirty,false);
      field.checked=true;field.events.input();
      assert.deepEqual(draft.payload().config,{...original,game_agent:{broadcast_tools:{enable:true}}});
      draft.saved({revision:'saved',config:draft.payload().config});
      const saved=permission();assert.equal(saved.checked,true);
      saved.checked=false;saved.events.input();
      assert.equal(draft.payload().config.game_agent.broadcast_tools.enable,false);
      assert.equal(draft.payload().config.music_agent.enable,legacy);
    }
  `],{encoding:'utf8',stdio:'pipe'});
});

test('daily recommendations are explicit opt-in without rewriting unrelated account settings',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {toolsPage} from './ui/admin/src/views/tools.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    function nodes(node) {return [node,...node.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},events:{},
      append(...children){this.children.push(...children);},
      setAttribute(name,value){this.attributes[name]=value;},
      addEventListener(name,listener){this.events[name]=listener;}})};
    const draft=new ConfigDraft();
    const original={choose_song:{enable:true,volume:.4},custom_vendor:{keep:true}};
    draft.load({revision:'r',config:original});
    const page=toolsPage({draft,refreshers:[],changed(){},task:async()=>undefined});
    const all=nodes(page);
    const daily=all.find(node=>node.attributes['aria-label']==='无人点歌时自动播放');
    assert.equal(daily.checked,false);assert.equal(draft.dirty,false);
    assert.deepEqual(draft.payload().config,original);
    assert.ok(all.some(node=>node.textContent?.includes('点歌 网易云链接')));
    daily.checked=true;daily.events.input();
    assert.deepEqual(draft.payload().config,{...original,choose_song:{...original.choose_song,daily_recommendations:{enabled:true}}});
    const source=all.find(node=>node.attributes['aria-label']==='自动音乐曲单');
    source.value='popular';source.events.input();
    assert.deepEqual(draft.payload().config,{...original,choose_song:{...original.choose_song,daily_recommendations:{enabled:true,source:'popular'}}});
  `],{encoding:'utf8',stdio:'pipe'});
});

test('speech streaming switches retain separate actor voices and saved provider settings',()=>{
  execFileSync(bun,['-e',`
    import assert from 'node:assert/strict';
    import {speechSettings} from './ui/admin/src/views/settings.ts';
    import {ConfigDraft} from './ui/admin/src/state.ts';
    function nodes(node) {return [node,...node.children.flatMap(nodes)];}
    globalThis.document={createElement:tag=>({tag,dataset:{},classList:{add(){}},children:[],attributes:{},events:{},
      append(...children){this.children.push(...children);},
      setAttribute(name,value){this.attributes[name]=value;},
      addEventListener(name,listener){this.events[name]=listener;}})};
    const draft=new ConfigDraft();
    const original={audio_synthesis_type:'fish_audio',fish_audio:{api_key:'__DAFEIYU_KEEP_SECRET__',reference_id:'main-voice'},
      'edge-tts':{voice:'default-voice',rate:'+0%',volume:'+0%'},
      small_character:{speech:{provider:'edge-tts',voice:'pet-voice'}},custom_vendor:{keep:true}};
    draft.load({revision:'r',config:original});
    const all=nodes(speechSettings({draft,changed(){}}));
    const control=label=>all.find(node=>node.attributes['aria-label']===label);
    assert.equal(control('Fish 边收边播').checked,false);
    assert.equal(control('Edge 边收边播').checked,false);
    assert.equal(draft.dirty,false);
    for(const label of ['Fish 边收边播','Edge 边收边播']) {
      const input=control(label);input.checked=true;input.events.input();
    }
    const latency=control('Fish 延迟模式');latency.value='balanced';latency.events.input();
    assert.deepEqual(draft.payload().config,{...original,
      fish_audio:{...original.fish_audio,streaming:true,latency:'balanced'},
      'edge-tts':{...original['edge-tts'],streaming:true}});
  `],{encoding:'utf8',stdio:'pipe'});
});
