const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const payload=(change={})=>({code:200,data:{date:'2026-11-03',timezone:'Asia/Shanghai',connection:'disconnected',
  today:{fish_food:0,entries:0},simulation:{fish_food:0,entries:0},rules:[
    {kind:'gift',label:'礼物互动',description:'1份礼物=1鱼干，非金额',enabled:true},
    {kind:'entrance',label:'进场欢迎',description:'按事件人次统计',enabled:true},
    {kind:'comment',label:'聊天互动',description:'根据收到的评论安排回复',enabled:true}],recent:[],...change}});
function mount(fetcher,search='') {
  const h=harness({dom:true,search,fetch:fetcher});
  const root=h.scope.document.createElement('aside');root.id='broadcast-hud';h.nodes.get('stage').append(root);
  h.run('broadcast-hud');return h;
}
const response=v=>({ok:true,text:async()=>JSON.stringify(v)});

test('unconnected counters stay pending and simulations/received receipts are explicitly separate',async()=>{
  const h=mount(async()=>response(payload({today:{fish_food:987,entries:654},simulation:{fish_food:7,entries:3},
    recent:[{kind:'gift',username:'模拟观众',text:'测试小心心',status:'received',simulated:true},
      {kind:'gift',username:'不可展示',text:'unverified real event',status:'triggered',simulated:false}]})));
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['待接入','待接入']);
  assert.deepEqual(root.querySelectorAll('.bh-simulation').map(n=>n.textContent),['本地模拟 7','本地模拟 3']);
  assert.equal(root.querySelectorAll('.bh-event').length,1);
  assert.equal(root.querySelector('.bh-event-state').textContent,'模拟 · 已收到');
  assert.equal(root.querySelector('.bh-simulation-note').hidden,false);
  assert.equal(root.querySelector('.bh-day').textContent,'11/03 · 每日累计');h.event('pagehide');
});

test('connected receipts have factual statuses and untrusted text never becomes HTML',async()=>{
  let current=payload({connection:'connected',today:{fish_food:12,entries:83},recent:[
    {kind:'gift',username:'<img src=x>',text:'<script>unsafe()</script>',status:'triggered',simulated:false},
    {kind:'entrance',username:'乙',text:'欢迎回执',status:'cooldown',simulated:false},
    {kind:'comment',username:'丙',text:'聊天回执',status:'failed',simulated:false}]});
  const h=mount(async()=>response(current));
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['12','83']);
  assert.deepEqual(root.querySelectorAll('.bh-event-state').map(n=>n.textContent),['已触发','冷却中']);
  const content=root.querySelector('.bh-event-text');assert.equal(content.textContent,'<script>unsafe()</script>');
  assert.equal(content.children.length,0);assert.equal(root.querySelector('.bh-event-name').textContent,'<img src=x>');
  assert.equal(root.querySelector('.bh-simulation-note').hidden,true);
  current.data.recent=[current.data.recent[2]];await h.clock.advance(3000);
  assert.equal(root.querySelector('.bh-event-state').textContent,'失败');h.event('pagehide');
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
    {kind:'comment',username:'甲',text:'message',status:'constructor',simulated:false},
    {kind:'gift',username:'不能当真实',text:'missing simulation flag',status:'received'}]})));
  await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['待接入','待接入']);
  assert.equal(root.querySelector('.bh-event-state').textContent,'待确认');h.event('pagehide');
  assert.equal(root.querySelectorAll('.bh-event').length,1);
  const tooBig=mount(async()=>({ok:true,text:async()=>' '.repeat(32769)}));await flush();
  assert.equal(tooBig.nodes.get('broadcast-hud').querySelector('.bh-value').textContent,'待接入');tooBig.event('pagehide');
});


test('attached and waiting-live states do not display real counters until live and reset on disconnect',async()=>{
  let current=payload({source_state:'attached',today:{fish_food:99,entries:88}});
  const h=mount(async()=>response(current));await flush();const root=h.nodes.get('broadcast-hud');
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['待开播','待开播']);
  assert.equal(root.querySelector('.bh-connection').textContent,'已加载');
  assert.match(root.querySelector('.bh-empty').textContent,/等待公开直播事件/);
  current=payload({source_state:'waiting_live'});await h.clock.advance(3000);
  assert.equal(root.querySelector('.bh-connection').textContent,'待开播');
  current=payload({connection:'connected',source_state:'live',today:{fish_food:2,entries:3}});await h.clock.advance(3000);
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['2','3']);
  current=payload({source_state:'disconnected',today:{fish_food:2,entries:3}});await h.clock.advance(3000);
  assert.deepEqual(root.querySelectorAll('.bh-value').map(n=>n.textContent),['待接入','待接入']);h.event('pagehide');
});
