const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const DAY=new Date(1800000000000+8*3600000).toISOString().slice(0,10);
const payload=(change={})=>({code:200,data:{date:DAY,timezone:'Asia/Shanghai',connection:'disconnected',source_state:change.connection==='connected'?'live':'disconnected',fish_food_basis:'platform_diamond',
  today:{fish_food:0,entries:0},simulation:{fish_food:0,entries:0},rules:[
    {kind:'gift',label:'礼物互动',description:'1钻=1鱼干，未标价待确认',enabled:true},
    {kind:'entrance',label:'进场欢迎',description:'按事件人次统计',enabled:true},
    {kind:'comment',label:'聊天互动',description:'根据收到的评论安排回复',enabled:true}],recent:[],...change}});
function mount(fetcher,search='',options={}) {
  const h=harness({dom:true,search,fetch:fetcher,...options});
  const root=h.scope.document.createElement('aside');root.id='broadcast-hud';h.nodes.get('stage').append(root);
  h.nodes.get('corner-pet').contentWindow={};
  h.run('broadcast-hud');return h;
}
const response=v=>({ok:true,text:async()=>JSON.stringify(v)});

test('internal notice instructions stay off the public cards without changing counters',async()=>{
  const row=text=>({kind:'comment',username:':',text,status:'received',simulated:false,source:'official_companion',channel:'public_live'});
  const h=mount(async()=>response(payload({today:{fish_food:0,entries:0},recent:[
    row('公开礼物提示（数量未确认，仅表达感谢，不报数量金额）：测试送礼 x1'),
    row('公开互动提示：测试 来了'),row('今天想听点轻松的歌'),row('有人提到公开互动提示这个词')]})));
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-event-text').map(n=>n.textContent),['今天想听点轻松的歌','有人提到公开互动提示这个词']);
  assert.deepEqual(root.querySelectorAll('.bh-event-name').map(n=>n.textContent),['观众','观众']);
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['0','0']);
  h.event('pagehide');
});

test('daily Token total is independent of live receipts and exposes no model or usage breakdown',async()=>{
 let current=payload({source_state:'waiting_live',today:{tokens:1367,tokens_partial:false,
   model:'private-model',input_tokens:999,output_tokens:368,api_key:'private-key'}});
 const h=mount(async()=>response(current));await flush();const root=h.nodes.get('broadcast-hud');
 assert.equal(root.querySelector('.bh-token-value').textContent,'1,367');
 assert.equal(root.querySelector('.bh-token-title').textContent,'今日消耗Token');
 current=payload({today:{tokens:1367,tokens_partial:true}});await h.clock.advance(3000);
 assert.equal(root.querySelector('.bh-token-value').textContent,'≥ 1,367');
 for(const value of [null,undefined,true,-1,1.5,Number.MAX_SAFE_INTEGER+1]) {
  current=payload({today:{tokens:value,tokens_partial:true}});await h.clock.advance(3000);
  assert.equal(root.querySelector('.bh-token-value').textContent,'—');
 }
 const strings=[];function collect(node){strings.push(node.textContent);node.children.forEach(collect);}collect(root);
 assert.equal(strings.some(value=>/private-model|private-key|input_tokens|output_tokens/.test(value)),false);
 h.event('pagehide');
});

test('explicit demo mode keeps persisted daily facts and rehearsal receipts separate',async()=>{
  const h=mount(async()=>response(payload({today:{fish_food:987,entries:654},simulation:{fish_food:7,entries:3},
    recent:[{kind:'gift',username:'模拟观众',text:'测试小心心',status:'received',simulated:true},
      {kind:'gift',username:'不可展示',text:'unverified real event',status:'triggered',simulated:false,source:'official_companion',channel:'public_live'}]})),'?hud_demo=1');
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['987','654']);
  assert.deepEqual(root.querySelectorAll('.bh-simulation').map(n=>n.textContent),['演练 7','演练 3']);
  assert.equal(root.querySelectorAll('.bh-event').length,2);
  assert.equal(root.querySelector('.bh-event-state').textContent,'演练 · 收到啦');
  assert.equal(root.querySelector('.bh-simulation-note').hidden,false);
  assert.equal(root.querySelector('.bh-day').textContent,`${DAY.slice(5).replace('-','/')} · 今天的小热闹`);h.event('pagehide');
});

test('connected receipts have factual statuses and untrusted text never becomes HTML',async()=>{
  let current=payload({connection:'connected',today:{fish_food:12,entries:83},recent:[
    {kind:'gift',username:'<img src=x>',text:'<script>unsafe()</script>',status:'triggered',simulated:false,source:'official_companion',channel:'public_live'},
    {kind:'entrance',username:'乙',text:'欢迎回执',status:'cooldown',simulated:false,source:'official_companion',channel:'public_live'},
    {kind:'comment',username:'丙',text:'聊天回执',status:'failed',simulated:false,source:'official_companion',channel:'public_live'}]});
  const h=mount(async()=>response(current));
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['12','83']);
  assert.equal(root.querySelector('.bh-connection').textContent,'开场啦');
  assert.deepEqual(root.querySelectorAll('.bh-event-state').map(n=>n.textContent),['收到啦','先留在这里']);
  const content=root.querySelector('.bh-event-text');assert.equal(content.textContent,'<script>unsafe()</script>');
  assert.equal(content.children.length,0);assert.equal(root.querySelector('.bh-event-name').textContent,'<img src=x>');
  assert.equal(root.querySelector('.bh-simulation-note').hidden,true);
  current.data.recent=[current.data.recent[2]];await h.clock.advance(3000);
  assert.equal(root.querySelector('.bh-event-state').textContent,'刚才没接住');h.event('pagehide');
});

test('single bounded poll uses validated loopback URL and backs off after errors',async()=>{
  const calls=[];let failed=false;
  const h=mount(async(url,options)=>{calls.push({url,options});if(failed)throw Error('offline');return response(payload());},'?core_port=https://remote.invalid');
  await flush();assert.equal(calls.length,1);assert.equal(calls[0].url,'http://127.0.0.1:8082/broadcast/status');
  assert.equal(calls[0].options.credentials,'omit');assert.equal(calls[0].options.redirect,'error');
  failed=true;await h.clock.advance(3000);assert.equal(calls.length,2);
  await h.clock.advance(5999);assert.equal(calls.length,2);
  await h.clock.advance(1);assert.equal(calls.length,3);
  h.event('pagehide');await h.clock.advance(60000);assert.equal(calls.length,3);
});

test('visibility and page lifecycle abort stale results without duplicate polls',async()=>{
  let release,count=0,oldSignal;
  const h=mount(async(url,options)=>{count++;if(count===1){oldSignal=options.signal;return new Promise(r=>release=r);}return response(payload({connection:'connected',today:{fish_food:9,entries:4}}));});
  await flush();h.scope.document.visibilityState='hidden';h.event('visibilitychange');assert.equal(oldSignal.aborted,true);
  h.scope.document.visibilityState='visible';h.event('visibilitychange');h.event('pageshow');await flush();assert.equal(count,2);
  release(response(payload({connection:'connected',today:{fish_food:999,entries:999}})));await flush();
  assert.equal(h.nodes.get('broadcast-hud').querySelector('.bh-value').textContent,'9');
  await h.clock.advance(3000);assert.equal(count,3);h.event('pagehide');
});

test('oversized or invalid data is pending and unknown statuses never imply success',async()=>{
  const h=mount(async()=>response(payload({connection:'connected',today:{fish_food:-1,entries:1.5},recent:[
    {kind:'comment',username:'甲',text:'message',status:'constructor',simulated:false,source:'official_companion',channel:'public_live'},
    {kind:'gift',username:'不能当真实',text:'missing simulation flag',status:'received'}]})));
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['—','—']);
  assert.equal(root.querySelector('.bh-event-state').textContent,'确认中');h.event('pagehide');
  assert.equal(root.querySelectorAll('.bh-event').length,1);
  const tooBig=mount(async()=>({ok:true,text:async()=>' '.repeat(32769)}));await flush();
  assert.equal(tooBig.nodes.get('broadcast-hud').querySelector('.bh-value').textContent,'—');tooBig.event('pagehide');
});


test('persisted daily facts stay visible through source freshness changes without pretending live',async()=>{
  let current=payload({source_state:'attached',today:{fish_food:99,entries:88}});
  const h=mount(async()=>response(current));await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['99','88']);
  assert.doesNotMatch(root.querySelector('.bh-connection').textContent,/等开场/);
  assert.match(root.querySelector('.bh-empty').textContent,/收不到留言/);
  current=payload({source_state:'waiting_live'});await h.clock.advance(3000);
  assert.equal(root.querySelector('.bh-connection').textContent,'等开场');
  current=payload({connection:'connected',source_state:'live',today:{fish_food:2,entries:3}});await h.clock.advance(3000);
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['2','3']);
  current=payload({source_state:'disconnected',today:{fish_food:2,entries:3}});await h.clock.advance(3000);
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['2','3']);h.event('pagehide');
});

test('gift receipts show verified platform unit price and unknown prices separately',async()=>{
 const h=mount(async()=>response(payload({connection:'connected',recent:[
  {kind:'gift',username:'甲',text:'合成礼物',status:'received',simulated:false,source:'official_companion',channel:'public_live',gift:{unit:'douyin_diamond',unit_price:12,quantity:2,total:24,tier:'starlight',tier_label:'星光心意'}},
  {kind:'gift',username:'乙',text:'未知礼物',status:'received',simulated:false,source:'official_companion',channel:'public_live',gift:{unit:'douyin_diamond',unit_price:null,quantity:1,total:null,tier:'unknown',tier_label:'未标价'}}]})));
 await flush();const root=h.nodes.get('broadcast-hud');
 assert.deepEqual(root.querySelectorAll('.bh-gift-tier').map(n=>n.textContent),['星光心意','未标价']);
 assert.deepEqual(root.querySelectorAll('.bh-gift-value').map(n=>n.textContent),['12钻 ×2','价格未提供']);
 h.event('pagehide');
});


test('fish food is verified platform value and unpriced gifts stay pending',async()=>{
 let current=payload({connection:'connected',today:{fish_food:31,entries:2,unpriced_gifts:9},simulation:{fish_food:0,entries:0,unpriced_gifts:5}});
 const h=mount(async()=>response(current),'?hud_demo=1');await flush();const root=h.nodes.get('broadcast-hud');
 assert.equal(root.querySelector('.bh-value').textContent,'31');
 assert.equal(root.querySelector('.bh-pending').textContent,'9份礼物待确认');
 assert.equal(root.querySelector('.bh-pending').hidden,false);
 assert.equal(root.querySelector('.bh-simulation').textContent,'演练心意 5份 · 价格待确认');
 delete current.data.fish_food_basis;await h.clock.advance(3000);
 assert.equal(root.querySelector('.bh-value').textContent,'待确认');
 current=payload({source_state:'disconnected',today:{fish_food:31,entries:2,unpriced_gifts:9}});await h.clock.advance(3000);
 assert.equal(root.querySelector('.bh-pending').hidden,false);h.event('pagehide');
});

test('audience empty state does not expose operator rules or pretend a disconnected source is live',async()=>{
 const h=mount(async()=>response(payload({rules:[{kind:'gift',label:'内部规则',description:'后台配置与桥接诊断不应进入直播',enabled:false}]})));
 await flush();const root=h.nodes.get('broadcast-hud');
 assert.equal(root.querySelectorAll('.bh-rule').length,0);
 assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['0','0']);
  assert.match(root.querySelector('.bh-connection').textContent,/延迟/);
 assert.equal(root.querySelector('.bh-moments').dataset.connection,'disconnected');
  assert.match(root.querySelector('.bh-empty').textContent,/暂时收不到留言/);
 h.event('pagehide');
});

test('offline persisted receipts remain factual while rehearsal and private contents stay hidden',async()=>{
 const data=payload({today:{fish_food:88,entries:99},simulation:{fish_food:7,entries:3,unpriced_gifts:5},recent:[
  {kind:'gift',username:'旧演练用户',text:'主人你好',status:'received',simulated:true},
  {kind:'comment',username:'无效演练标志',text:'不应漏出',status:'simulated',simulated:false,source:'official_companion',channel:'public_live'},
  {kind:'comment',username:'未连接真实用户',text:'不应显示断开后的真实事件',status:'received',simulated:false,source:'official_companion',channel:'public_live'}]});
 for(const search of ['', '?hud_demo=0', '?hud_demo=true']) {
  const h=mount(async()=>response(data),search);await flush();const root=h.nodes.get('broadcast-hud');
  assert.equal(root.querySelectorAll('.bh-event').length,1);
  assert.equal(root.querySelector('.bh-event-name').textContent,'未连接真实用户');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['88','99']);
  assert.deepEqual(root.querySelectorAll('.bh-simulation').map(n=>[n.hidden,n.textContent]),[[true,''],[true,'']]);
  assert.equal(root.querySelector('.bh-simulation-note').hidden,true);
  assert.equal(root.querySelector('.bh-simulation-note').textContent,'');
  h.event('pagehide');
 }
});

test('hidden rehearsal history cannot crowd real live receipts out of the two audience slots',async()=>{
 const h=mount(async()=>response(payload({connection:'connected',recent:[
  {kind:'gift',username:'演练一',text:'旧模拟',status:'received',simulated:true},
  {kind:'gift',username:'演练二',text:'旧模拟',status:'received',simulated:true},
  {kind:'comment',username:'真实甲',text:'第一条真实留言',status:'received',simulated:false,source:'official_companion',channel:'public_live'},
  {kind:'entrance',username:'真实乙',text:'第二条真实互动',status:'received',simulated:false,source:'official_companion',channel:'public_live'},
  {kind:'comment',username:'真实丙',text:'仍只展示两条',status:'received',simulated:false,source:'official_companion',channel:'public_live'}]})));
 await flush();const root=h.nodes.get('broadcast-hud');
 assert.deepEqual(root.querySelectorAll('.bh-event-name').map(n=>n.textContent),['真实甲','真实乙']);
 assert.equal(root.querySelector('.bh-simulation-note').hidden,true);h.event('pagehide');
});

test('public receipts require exact companion provenance and never infer it from a viewer name',async()=>{
 const h=mount(async()=>response(payload({connection:'connected',recent:[
  {kind:'comment',username:'正常观众名',text:'无来源的面板消息',status:'received',simulated:false},
  {kind:'comment',username:'另一个观众名',text:'QQ私聊',status:'received',simulated:false,source:'qq',channel:'private_qq'},
  {kind:'comment',username:'看似官方',text:'错误频道',status:'received',simulated:false,source:'official_companion',channel:'private_qq'},
  {kind:'comment',username:'看似公开',text:'错误来源',status:'received',simulated:false,source:'manual',channel:'public_live'},
  {kind:'comment',username:'主人',text:'真实伴侣观众同名也应展示',status:'received',simulated:false,source:'official_companion',channel:'public_live'}]})));
 await flush();const root=h.nodes.get('broadcast-hud');
 assert.equal(root.querySelectorAll('.bh-event').length,1);
 assert.equal(root.querySelector('.bh-event-name').textContent,'主人');
 assert.equal(root.querySelector('.bh-event-text').textContent,'真实伴侣观众同名也应展示');h.event('pagehide');
});

const publicReceipt=(id,at,kind='comment',patch={})=>({id,at,kind,username:'观众',text:'公开回执',status:'received',
  simulated:false,source:'official_companion',channel:'public_live',...patch});

test('identical polls and source flaps reuse received cards and never clear verified daily facts',async()=>{
 const event=publicReceipt(7,1800000000,'gift');
 let current=payload({connection:'connected',recent:[event],today:{fish_food:4,entries:2}});
 const h=mount(async()=>response(current));await flush();const root=h.nodes.get('broadcast-hud');
 const row=root.querySelector('.bh-event'),list=root.querySelector('.bh-recent');
 const writes=list.writes.length,valueWrites=root.querySelector('.bh-value').writes.length;
 for(const source of ['live','attached','disconnected','live']) {
  current=payload({connection:source==='live'?'connected':'disconnected',source_state:source,recent:[event],today:{fish_food:4,entries:2}});
  await h.clock.advance(3000);
  assert.equal(root.querySelector('.bh-event'),row);
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['4','2']);
  if(source!=='live')assert.match(root.querySelector('.bh-connection').textContent,/延迟/);
 }
 assert.equal(list.writes.length,writes);assert.equal(root.querySelector('.bh-value').writes.length,valueWrites);
 h.event('pagehide');
});

test('a connected flag without a live source cannot claim live or replay receipt gestures',async()=>{
 const h=mount(async()=>response(payload({connection:'connected',source_state:'attached',recent:[publicReceipt(1,1800000000)],today:{fish_food:4,entries:2}})));
 h.scope.__stageReactionsEnabled=true;await flush();const root=h.nodes.get('broadcast-hud');
 assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['4','2']);
 assert.equal(root.querySelector('.bh-moments').dataset.connection,'disconnected');
 assert.match(root.querySelector('.bh-connection').textContent,/延迟/);
 assert.equal(h.nodes.get('corner-pet').contentWindow.__songroomGesture,undefined);h.event('pagehide');
});

test('network errors retain audited facts for 60 seconds, then expire to unknown rather than zero',async()=>{
 let failed=false;
 const h=mount(async()=>{if(failed)throw Error('offline');return response(payload({connection:'connected',recent:[publicReceipt(1,1800000000)],today:{fish_food:4,entries:2}}));});
 await flush();const root=h.nodes.get('broadcast-hud'),row=root.querySelector('.bh-event');
 failed=true;await h.clock.advance(59999);
 assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['4','2']);
 assert.equal(root.querySelector('.bh-event'),row);assert.match(root.querySelector('.bh-connection').textContent,/延迟/);
 await h.clock.advance(1);
 assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['—','—']);
 assert.equal(root.querySelectorAll('.bh-event').length,0);
 failed=false;await h.clock.advance(15000);
 assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['4','2']);h.event('pagehide');
});

test('Shanghai midnight removes the old day before another poll and rejects stale or foreign dated data',async()=>{
 const midnight=Date.parse(DAY+'T16:00:00Z');
 let current=payload({connection:'connected',recent:[publicReceipt(1,1800000000)],today:{fish_food:8,entries:3}});
 const h=mount(async()=>response(current),'',{startAt:midnight-1000});await flush();const root=h.nodes.get('broadcast-hud');
 assert.equal(root.querySelector('.bh-value').textContent,'8');
 await h.clock.advance(1000);
 assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['—','—']);
 assert.equal(root.querySelectorAll('.bh-event').length,0);
 await h.clock.advance(2000);assert.equal(root.querySelector('.bh-value').textContent,'—');
 current=payload({date:new Date(midnight+8*3600000).toISOString().slice(0,10),source_state:'waiting_live'});
 await h.clock.advance(3000);assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['0','0']);
 h.event('pagehide');
 const foreign=mount(async()=>response(payload({timezone:'UTC',today:{fish_food:99,entries:88}})));await flush();
 assert.deepEqual(foreign.nodes.get('broadcast-hud').querySelectorAll('.bh-value').map(n=>n.textContent),['—','—']);foreign.event('pagehide');
});

test('receipt ids preserve unaffected rows and order while changed or newly private data is replaced',async()=>{
 const first=publicReceipt(1,1800000000),second=publicReceipt(2,1800000000,'entrance');
 let current=payload({connection:'connected',recent:[first,second]});
 const h=mount(async()=>response(current));await flush();const root=h.nodes.get('broadcast-hud');
 const [one,two]=root.querySelectorAll('.bh-event');
 current=payload({connection:'connected',recent:[second,first]});await h.clock.advance(3000);
 assert.deepEqual(root.querySelectorAll('.bh-event'),[two,one]);
 current=payload({connection:'connected',recent:[second,{...first,text:'新的已审核公开文字'}]});await h.clock.advance(3000);
 assert.equal(root.querySelectorAll('.bh-event')[0],two);
 assert.equal(root.querySelectorAll('.bh-event-text')[1].textContent,'新的已审核公开文字');
 current=payload({source_state:'attached',recent:[{...second,source:'qq',channel:'private_qq'},{...first,simulated:true}]});await h.clock.advance(3000);
 assert.equal(root.querySelectorAll('.bh-event').length,0);h.event('pagehide');
});

test('fresh public receipt acknowledges visually before speech without replaying the first frame',async()=>{
 let current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(1,1800000000)]});
 const h=mount(async()=>response(current));h.scope.__stageReactionsEnabled=true;
 await flush();const pet=h.nodes.get('corner-pet').contentWindow;
 assert.equal(pet.__songroomGesture,undefined);
 current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(2,1800000003)]});
 await h.clock.advance(3000);
 assert.equal(pet.__songroomGesture.name,'look');assert.equal(pet.__songroomGesture.automatic,true);
 assert.equal(pet.__songroomGesture.at,h.clock.now);
 assert.equal(h.nodes.get('main-frame').contentWindow.__songroomGesture,undefined);
 const at=pet.__songroomGesture.at;await h.clock.advance(3000);
 assert.equal(pet.__songroomGesture.at,at);h.event('pagehide');
});

test('immediate receipt gestures require exact public provenance, fresh id and enabled reactions',async()=>{
 let current=payload({connection:'connected',source_state:'live'});
 const h=mount(async()=>response(current));h.scope.__stageReactionsEnabled=true;await flush();
 const pet=h.nodes.get('corner-pet').contentWindow;
 current=payload({connection:'connected',source_state:'live',recent:[
  publicReceipt(1,1800000003,'gift',{simulated:true}),publicReceipt(2,1800000003,'gift',{source:'qq'}),
  publicReceipt(3,1800000003,'gift',{channel:'private_qq'}),publicReceipt(4,1799999900),
  publicReceipt(5,1800000003,'gift',{status:'simulated'}),publicReceipt(null,1800000003)]});
 await h.clock.advance(3000);assert.equal(pet.__songroomGesture,undefined);
 h.scope.__stageReactionsEnabled=false;
 current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(6,1800000006,'gift')]});
 await h.clock.advance(3000);assert.equal(pet.__songroomGesture,undefined);
 h.scope.__stageReactionsEnabled=true;await h.clock.advance(3000);
 assert.equal(pet.__songroomGesture,undefined);h.event('pagehide');
});

test('receipt reconnect baseline and manual gesture remain untouched',async()=>{
 let current=payload({connection:'connected',source_state:'live'});
 const h=mount(async()=>response(current));h.scope.__stageReactionsEnabled=true;await flush();
 const pet=h.nodes.get('corner-pet').contentWindow;
 current=payload({source_state:'disconnected'});await h.clock.advance(3000);
 current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(1,1800000006,'gift')]});
 await h.clock.advance(3000);assert.equal(pet.__songroomGesture,undefined);
 pet.__songroomGesture={name:'shake',at:1800000009000};
 current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(2,1800000009,'gift')]});
 await h.clock.advance(3000);assert.equal(pet.__songroomGesture.name,'shake');h.event('pagehide');
});

test('one genuine gift acknowledgment respects the selected cast and page resume baseline',async()=>{
 let current=payload({connection:'connected',source_state:'live'});
 const h=mount(async()=>response(current));h.scope.__stageReactionsEnabled=true;
 h.nodes.get('stage').dataset.cast='pet';h.nodes.get('corner-pet').contentWindow={};await flush();
 current=payload({connection:'connected',source_state:'live',recent:[
  publicReceipt(3,1800000003),publicReceipt(2,1800000003,'gift'),publicReceipt(1,1800000003,'entrance')]});
 await h.clock.advance(3000);
 assert.equal(h.nodes.get('main-frame').contentWindow.__songroomGesture,undefined);
 const pet=h.nodes.get('corner-pet').contentWindow;assert.equal(pet.__songroomGesture.name,'nod');
 const at=pet.__songroomGesture.at;h.event('pagehide');
 current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(4,1800000003,'gift')]});
 h.event('pageshow');await flush();assert.equal(pet.__songroomGesture.at,at);h.event('pagehide');
});

test('main-only cast receives public acknowledgment when the chat companion is hidden',async()=>{
 let current=payload({connection:'connected',source_state:'live'});
 const h=mount(async()=>response(current));h.scope.__stageReactionsEnabled=true;
 h.nodes.get('stage').dataset.cast='main';await flush();
 current=payload({connection:'connected',source_state:'live',recent:[publicReceipt(1,1800000003,'entrance')]});
 await h.clock.advance(3000);
 assert.equal(h.nodes.get('main-frame').contentWindow.__songroomGesture.name,'nod');
 assert.equal(h.nodes.get('corner-pet').contentWindow.__songroomGesture,undefined);h.event('pagehide');
});
