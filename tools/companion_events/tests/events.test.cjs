'use strict';
const {test}=require('node:test');const assert=require('node:assert/strict');
const {project,roomKey}=require('../projection.cjs');const {createQueue}=require('../queue.cjs');const {forward}=require('../renderer.cjs');
const token='a'.repeat(64),now=1800000000000;
const chat=(id='msg-1',content='你好')=>({method:'WebcastChatMessage',msgIdStrV2:id,payload:{content,common:{roomId:'42'},user:{id_str:'9007199254740993',nickname:'同名观众',secret:'DO_NOT_COPY'},cookie:'DO_NOT_COPY'}});
function setup(){let time=now,snapshot={status:2,roomId:'42'};const wc={isDestroyed:()=>false,mainFrame:{}},home={webContents:wc};const q=createQueue({token,getHome:()=>home,getSnapshot:async()=>snapshot,clock:()=>time,instance:'test-instance'});return {q,wc,event:{sender:wc,senderFrame:wc.mainFrame},setTime:v=>time=v,setSnapshot:v=>snapshot=v};}
function packet(events){return {protocol:1,room_id:'42',events,degraded:false};}
const p=(id='msg-1')=>project(chat(id),'42',1800000000);

test('only public Chat/Gift/enter methods project; no credentials or raw identity copies',()=>{
 const e=p();assert.deepEqual(Object.keys(e).sort(),['event_id','kind','quantity','received_at','text','username','viewer_key']);assert.equal(e.text,'你好');assert.match(e.viewer_key,/^[a-f0-9]{64}$/);assert.ok(!JSON.stringify(e).includes('DO_NOT_COPY'));assert.ok(!JSON.stringify(e).includes('9007199254740993'));
 assert.equal(project({...chat(),method:'PrivateChatMessage'},'42'),null);
 assert.equal(project({method:'WebcastMemberMessage',msgIdStr:'2',payload:{action:2,common:{roomId:'42'},user:{nickname:'甲'}}},'42'),null);
 assert.equal(project({method:'WebcastMemberMessage',msgIdStr:'2',payload:{action:'1',common:{roomId:'42'},user:{nickname:'甲'}}},'42').kind,'entrance');
});
test('full text/name reach downstream guard; oversize is rejected rather than truncated',()=>{
 assert.equal(project(chat('1','a'.repeat(4000)),'42').text.length,4000);
 assert.equal(project(chat('1','a'.repeat(4001)),'42'),null);
 const m=chat();m.payload.user.nickname='名'.repeat(81);assert.equal(project(m,'42'),null);
 assert.equal(project(chat('1','x\0y'),'42'),null);
});
test('stable IDs preserve protobuf Long precision and never use a name as user identity',()=>{
 const a=chat('1');delete a.payload.user.id_str;a.payload.user.id={low:1,high:2097152,unsigned:true};assert.equal(project(a,'42').viewer_key,p().viewer_key);
 delete a.payload.user.id;assert.equal(project(a,'42').viewer_key,undefined);
 a.payload.user.id=9007199254740992;assert.equal(project(a,'42').viewer_key,undefined);
 assert.notEqual(roomKey('42'),roomKey('43'));assert.equal(roomKey('invalid'),null);
 assert.equal(project({...chat(),msgIdStrV2:''},'42'),null);
});
test('message identity includes method before official V2 decoration',()=>{
 const common={roomId:'42',msgId:'7'},user={id:'9',nickname:'合成观众'};
 const comment=project({method:'WebcastChatMessage',payload:{common,user,content:'合成留言'}},'42',1800000000);
 const entrance=project({method:'WebcastMemberMessage',payload:{common,user,action:1}},'42',1800000000);
 assert.notEqual(comment.event_id,entrance.event_id);
 for(const event of [comment,entrance])assert.match(event.event_id,/^[a-f0-9]{64}$/);
});
test('raw and official V2 identity forms are equivalent for each public method',()=>{
 for(const method of ['WebcastChatMessage','WebcastMemberMessage','WebcastGiftMessage']) {
  const base={method,payload:{common:{roomId:'42',msgId:'7'},user:{id:'9',nickname:'甲'},content:'留言',action:1,giftId:'8',groupId:'9',groupCount:1,comboCount:2}};
  const before=project(base,'42',1800000000);
  const plain=project({...base,msgIdStr:'7'},'42',1800000000);
  const after=project({...base,msgIdStr:'ignored',msgIdStrV2:'7_'+method},'42',1800000000);
  assert.equal(before.event_id,plain.event_id);assert.equal(before.event_id,after.event_id);
 }
});
test('opaque V2 is not confused with an undecorated ID containing a method suffix',()=>{
 const base=chat();delete base.msgIdStrV2;
 const decorated=project({...base,msgIdStrV2:'7_WebcastChatMessage'},'42',1800000000);
 const plainWithSuffix=project({...base,msgIdStr:'7_WebcastChatMessage'},'42',1800000000);
 const opaque=project({...base,msgIdStrV2:'7'},'42',1800000000);
 const plain=project({...base,msgIdStr:'7'},'42',1800000000);
 assert.notEqual(decorated.event_id,plainWithSuffix.event_id);assert.notEqual(opaque.event_id,plain.event_id);
 const entrance=project({method:'WebcastMemberMessage',msgIdStrV2:'7',payload:{common:{roomId:'42'},action:1}},'42',1800000000);
 assert.notEqual(opaque.event_id,entrance.event_id);
});
test('queue keeps same raw ID across methods and deduplicates pre/post V2 retries',async()=>{
 const s=setup(),f=publicWindow(s),common={roomId:'42',msgId:'7'},user={id:'9',nickname:'甲'};
 const input=[{method:'WebcastChatMessage',payload:{common,user,content:'留言'}},{method:'WebcastMemberMessage',payload:{common,user,action:1}}];
 assert.equal(forward(input,f.looper,'legacy-public-fetch-v1',f.w),true);
 assert.equal(forward(input.map(m=>({...m,msgIdStr:'7',msgIdStrV2:'7_'+m.method})),f.looper,'legacy-public-fetch-v1',f.w),true);
 const batch=await s.q.poll(token);assert.deepEqual(batch.events.map(e=>e.kind),['comment','entrance']);
 assert.deepEqual((await s.q.poll(token)).events,batch.events);
 assert.equal(s.q.ack(token,batch.batch_id).acknowledged,true);assert.deepEqual((await s.q.poll(token)).events,[]);
});
test('gift cumulative counts and stable combo identity retained for transactional Rust dedupe',()=>{
 const m={method:'WebcastGiftMessage',msgIdStr:'g1',payload:{common:{roomId:'42'},giftId:'8',groupId:'9',groupCount:'2',comboCount:'3',repeatEnd:false,user:{id:'7',nickname:'甲'},gift:{name:'小心心'}}};
 const a=project(m,'42');assert.equal(a.quantity,6);assert.match(a.combo_key,/^[a-f0-9]{64}$/);
 m.payload.repeatEnd=true;assert.equal(project(m,'42').combo_key,a.combo_key);assert.equal(project(m,'42').quantity,6);
 m.payload.comboCount='4';assert.equal(project(m,'42').quantity,8);assert.notEqual(project(m,'42').event_id,a.event_id);
 assert.equal(project(m,'42').event_id,project(m,'42').event_id);
 m.payload.common.roomId='43';assert.notEqual(project(m,'43').combo_key,a.combo_key);m.payload.common.roomId='42';
 m.payload.comboCount='10001';assert.equal(project(m,'42'),null);
 delete m.payload.user.id;m.payload.comboCount='1';assert.equal(project(m,'42'),null);
});
test('attached pipe is never live: snapshot + matching room + fresh source heartbeat required',async()=>{
 const s=setup();assert.equal((await s.q.poll(token)).connection,'attached');
 s.q.receive(s.event,packet([p()]));s.setSnapshot(null);assert.equal((await s.q.poll(token)).connection,'attached');
 s.setSnapshot({status:4,roomId:'42'});assert.equal((await s.q.poll(token)).connection,'waiting_live');
 s.setSnapshot({status:2,roomId:'43'});assert.equal((await s.q.poll(token)).connection,'waiting_live');
 s.setSnapshot({status:2,roomId:'42'});assert.equal((await s.q.poll(token)).connection,'live');
 s.setTime(now+5001);const stale=await s.q.poll(token);assert.equal(stale.connection,'disconnected');assert.deepEqual(stale.events,[]);assert.equal(stale.batch_id,'');
});
test('peek is retry-safe until exact ACK, wrong ACK does not remove facts',async()=>{
 const s=setup();s.q.receive(s.event,packet([p()]));const first=await s.q.poll(token);const second=await s.q.poll(token);assert.deepEqual(second,first);assert.equal(s.q.ack(token,'wrong').acknowledged,false);assert.equal((await s.q.poll(token)).events.length,1);
 assert.equal(s.q.ack(token,first.batch_id).acknowledged,true);const empty=await s.q.poll(token);assert.equal(empty.batch_id,'');assert.deepEqual(empty.events,[]);assert.equal(s.q.ack(token,first.batch_id).acknowledged,false);
});
test('pending batch stays stable while more events arrive and counts progress',async()=>{
 const s=setup();s.q.receive(s.event,packet([p()]));const first=await s.q.poll(token);s.q.receive(s.event,packet([p(),p('msg-2')]));assert.deepEqual((await s.q.poll(token)).events,first.events);s.q.ack(token,first.batch_id);assert.equal((await s.q.poll(token)).events[0].event_id,p('msg-2').event_id);
});
test('sender/main-frame, owner token, schema and close boundaries fail closed',async()=>{
 const s=setup();assert.equal(s.q.receive({sender:s.wc,senderFrame:{}},packet([p()])),false);assert.equal(s.q.receive({sender:{},senderFrame:s.wc.mainFrame},packet([p()])),false);
 assert.equal(s.q.receive(s.event,packet([{...p(),cookie:'secret'}])),false);
 await assert.rejects(s.q.poll('b'.repeat(64)),/owner_rejected/);assert.throws(()=>s.q.ack('bad','x'),/owner_rejected/);
 s.q.close();assert.equal(s.q.receive(s.event,packet([p()])),false);await assert.rejects(s.q.poll(token),/owner_rejected/);
});
test('queue overflow is explicit degraded and never presented as real live',async()=>{
 const s=setup();for(let b=0;b<5;b++)s.q.receive(s.event,packet(Array.from({length:128},(_,i)=>p('m'+(b*128+i)))));
 const r=await s.q.poll(token);assert.equal(r.degraded,true);assert.equal(r.connection,'waiting_live');assert.deepEqual(r.events,[]);
});
test('room change with unacknowledged facts is degraded, never clears or recasts them',async()=>{
 const s=setup();s.q.receive(s.event,packet([p()]));const first=await s.q.poll(token);
 assert.equal(s.q.receive(s.event,{...packet([p('new')]),room_id:'43'}),false);assert.equal((await s.q.poll(token)).degraded,true);assert.equal(s.q.ack(token,first.batch_id).acknowledged,true);
});
test('app wrapper probe is credential-free and poll/ack errors never reveal token or raw IM',async()=>{
 const fs=require('fs'),os=require('os'),path=require('path');const {install}=require('../app-main.cjs');
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'public-im-app-'));const owner=path.join(dir,'owner.json');fs.writeFileSync(owner,JSON.stringify({protocol:1,token}),{mode:0o600});
 const listeners=new Map();const ipc={on:(k,f)=>listeners.set(k,f),removeListener:k=>listeners.delete(k)};const wc={isDestroyed:()=>false,mainFrame:{}};
 const app=install({ipcMain:ipc,ownerFile:owner,getHome:()=>({webContents:wc}),getSnapshot:async()=>({status:2,roomId:'42'})});
 try {
  assert.deepEqual(await app.dispatch('DFY_PUBLIC_EVENTS_PROBE',[]),{protocol:1,adapter:'deepseek-public-im-v1'});
  await assert.rejects(app.dispatch('DFY_PUBLIC_EVENTS_POLL',[{token:'bad',extra:'DO_NOT_COPY'}]),e=>e.message==='public_events_unavailable');
  listeners.get('DFY_PUBLIC_EVENTS_FROM_HOME')({sender:wc,senderFrame:wc.mainFrame},packet([p()]));
  const r=await app.dispatch('DFY_PUBLIC_EVENTS_POLL',[{token}]);assert.equal(r.events.length,1);assert.ok(!JSON.stringify(r).includes(token));
  assert.deepEqual(await app.dispatch('DFY_PUBLIC_EVENTS_ACK',[{token,batch_id:r.batch_id}]),{acknowledged:true});
  await assert.rejects(app.dispatch('STORE_GET',[]),/public_events_unavailable/);
 } finally {app.close();fs.rmSync(dir,{recursive:true});}
 assert.equal(listeners.size,0);
});

test('UTF8 batch bytes stay below fixed native response limit without losing remaining facts',async()=>{
 const s=setup();const original=Array.from({length:32},(_,i)=>project(chat('long-'+i,'字'.repeat(4000)),'42',1800000000));
 for(const event of original)s.q.receive(s.event,packet([event]));
 const seen=[];for(let n=0;n<10;n++) {const r=await s.q.poll(token);if(!r.events.length)break;assert.ok(Buffer.byteLength(JSON.stringify(r),'utf8')<196608);seen.push(...r.events.map(e=>e.event_id));s.q.ack(token,r.batch_id);}
 assert.deepEqual(seen,original.map(e=>e.event_id));
});

function publicWindow(s,source='legacy-public-fetch-v1') {
 const packets=[],looper={config:{identity:'anchor'},roomId:'42',alive:true,workerProxy:{}};
 const w={__STORE__:{roomStore:{settings:{id_str:'42'}},appStore:{isGuestMode:false}},require:name=>{assert.equal(name,'electron');return {ipcRenderer:{send:(channel,p)=>{assert.equal(channel,'DFY_PUBLIC_EVENTS_FROM_HOME');packets.push(p);s.q.receive(s.event,p);}}};}};
 w.top=w;w[source==='legacy-public-fetch-v1'?'__msg_looper_instance__':'__msg_looper_next_instance__']=looper;
 return {w,looper,packets};
}
test('all three public methods require same common.roomId including Long',()=>{
 for(const method of ['WebcastChatMessage','WebcastGiftMessage','WebcastMemberMessage']) {
  const m={...chat(),method,payload:{...chat().payload,action:1,giftId:'8',groupCount:1,comboCount:1}};
  assert.ok(project(m,'42'));m.payload.common={roomId:'43'};assert.equal(project(m,'42'),null);
  delete m.payload.common;assert.equal(project(m,'42'),null);m.payload.common={roomId:{low:42,high:0,unsigned:true}};assert.ok(project(m,'42'));
 }
});
for(const source of ['legacy-public-fetch-v1','next-public-receive-v1'])test('only exact active public anchor looper can renew heartbeat '+source,async()=>{
 const s=setup(),f=publicWindow(s,source);
 assert.equal(forward([],f.looper,source,f.w),true);assert.equal((await s.q.poll(token)).connection,'live');
 s.setTime(now+5001);assert.equal((await s.q.poll(token)).connection,'disconnected');
 assert.equal(forward([chat()],f.looper,'secretChatChannel',f.w),false);
 assert.equal(forward([chat()],{...f.looper},source,f.w),false);
 f.looper.config.identity='audience';assert.equal(forward([chat()],f.looper,source,f.w),false);f.looper.config.identity='anchor';
 f.w.__STORE__.appStore.isGuestMode=true;assert.equal(forward([chat()],f.looper,source,f.w),false);f.w.__STORE__.appStore.isGuestMode=false;
 f.w.__STORE__.roomStore.settings.id_str='43';assert.equal(forward([chat()],f.looper,source,f.w),false);f.w.__STORE__.roomStore.settings.id_str='42';
 if(source==='legacy-public-fetch-v1')f.looper.alive=false;else f.looper.workerProxy=null;
 assert.equal(forward([chat()],f.looper,source,f.w),false);assert.equal(f.packets.length,1);
});
test('secret source with same room and public-looking method is not read or forwarded',()=>{
 const s=setup(),f=publicWindow(s);const secret={method:'WebcastChatMessage',get payload(){throw Error('must not read secret payload');}};
 assert.equal(forward([secret],f.looper,'secretChatChannel',f.w),false);assert.equal(f.packets.length,0);
});
test('32 long Chinese comments split into bounded IPC frames and reach queue without truncation',async()=>{
 const s=setup(),f=publicWindow(s),input=Array.from({length:32},(_,i)=>chat('burst-'+i,'字'.repeat(4000)));
 assert.equal(forward(input,f.looper,'legacy-public-fetch-v1',f.w),true);assert.ok(f.packets.length>1);
 assert.ok(f.packets.every(p=>Buffer.byteLength(JSON.stringify(p),'utf8')<=65536));
 const seen=[];for(let i=0;i<10;i++){const r=await s.q.poll(token);assert.equal(r.degraded,false);if(!r.events.length)break;for(const e of r.events){assert.equal(e.text.length,4000);seen.push(e.event_id);}s.q.ack(token,r.batch_id);}
 assert.deepEqual(seen,input.map(e=>project(e,'42',1800000000).event_id));
});
test('oversized packet from trusted home is explicit degraded, never silently keeps live',async()=>{
 const s=setup();s.q.receive(s.event,packet([]));assert.equal((await s.q.poll(token)).connection,'live');
 assert.equal(s.q.receive(s.event,packet(Array.from({length:32},(_,i)=>project(chat('huge-'+i,'字'.repeat(4000)),'42',1800000000)))),false);
 s.q.receive(s.event,packet([]));const r=await s.q.poll(token);assert.equal(r.degraded,true);assert.notEqual(r.connection,'live');
});

test('160 short comments split by count as well as bytes without losing events',async()=>{
 const s=setup(),f=publicWindow(s),input=Array.from({length:160},(_,i)=>chat('short-'+i));
 assert.equal(forward(input,f.looper,'legacy-public-fetch-v1',f.w),true);assert.ok(f.packets.length>1);assert.ok(f.packets.every(p=>p.events.length<=128));
 const seen=[];for(let i=0;i<10;i++){const r=await s.q.poll(token);assert.equal(r.degraded,false);if(!r.events.length)break;seen.push(...r.events.map(e=>e.event_id));s.q.ack(token,r.batch_id);}
 assert.deepEqual(seen,input.map(e=>project(e,'42',1800000000).event_id));
});

test('gift unit price uses diamondCount only and retains unknown prices without guessing',async()=>{
 const m={method:'WebcastGiftMessage',msgIdStr:'priced',payload:{common:{roomId:'42'},giftId:'8',groupCount:1,comboCount:1,user:{id:'7',nickname:'甲'},gift:{name:'合成礼物',diamondCount:12}}};
 const e=project(m,'42',1800000000);assert.equal(e.gift_unit_price,12);
 const s=setup();assert.equal(s.q.receive(s.event,packet([e])),true);assert.equal((await s.q.poll(token)).events[0].gift_unit_price,12);
 for(const value of [undefined,0,-1,1.5,1000000001,'wrong']) {
  m.payload.gift.diamondCount=value;assert.equal(project(m,'42',1800000000).gift_unit_price,undefined);
 }
 m.payload.gift={name:'合成礼物',diamond_count:12,price:12};assert.equal(project(m,'42',1800000000).gift_unit_price,undefined);
 const chatPrice={...p(),gift_unit_price:12},s2=setup();assert.equal(s2.q.receive(s2.event,packet([chatPrice])),false);
});
