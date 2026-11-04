const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const item=(h,id,kind,username,text='')=>({id,at:h.clock.now/1000,kind,username,text});

test('ready is idle; actual playing/speaker and offline determine the status',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  h.emit({thinking:false});assert.equal(h.nodes.get('stage').dataset.activity,'idle');
  h.nodes.get('corner-pet').contentWindow.__songroomLipStatus={ready:true,playing:true,speaker:'pet'};
  h.emit({thinking:false});assert.equal(h.nodes.get('stage').dataset.activity,'speaking');
  assert.match(h.nodes.get('stage-status').textContent,/小鲸鱼正在回答/);
  h.emit({},[],null,false);assert.equal(h.nodes.get('stage').dataset.activity,'offline');
  h.event('pagehide');
});

test('gift and entrance reminders are FIFO, bounded, factual, and comments expire',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  const toast=h.nodes.get('interaction-toast');
  h.emit({},[item(h,1,'comment','观众','<b>原样留言</b>'),item(h,2,'gift','甲','测试礼物'),
    item(h,3,'entrance','乙'),item(h,4,'gift','丙','另一礼物')]);
  assert.match(toast.textContent,/甲.*测试礼物/);assert.equal(h.nodes.get('recent-text').textContent,'观众：<b>原样留言</b>');
  await h.clock.advance(3800);assert.match(toast.textContent,/欢迎 乙/);
  await h.clock.advance(3000);assert.match(toast.textContent,/丙.*另一礼物/);
  await h.clock.advance(3200);assert.equal(h.nodes.get('recent-comment').hidden,true);
  await h.clock.advance(1000);
  const before=toast.writes.length;
  h.emit({},Array.from({length:12},(_,i)=>item(h,10+i,'gift',`用户${i}`,'礼物')));
  await h.clock.advance(21000);
  assert.equal(toast.writes.length-before,5);assert.equal(toast.hidden,true);
  h.event('pagehide');
});

test('disabled feedback clears queued reminders and never replays them on re-enable',async()=>{
  let enabled=true;
  const h=harness({dom:true,fetch:async()=>({ok:true,json:async()=>({cast:'both',reactions:enabled})})});
  h.run('stage-layout');await flush();
  h.emit({},[item(h,1,'gift','甲','一'),item(h,2,'gift','乙','二')]);
  enabled=false;await h.clock.advance(1500);assert.equal(h.nodes.get('interaction-toast').hidden,true);
  const count=h.nodes.get('interaction-toast').writes.length;
  h.emit({},[item(h,3,'gift','丙','三')]);
  enabled=true;await h.clock.advance(6000);
  assert.equal(h.nodes.get('interaction-toast').writes.length,count);
  h.event('pagehide');
});

test('caption text never uses HTML, all page characters survive, and pagehide clears timers',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const text=Array.from({length:80},(_,i)=>String.fromCharCode(0x4e00+i)).join('');
  h.emit({id:1,at:h.clock.now/1000,text,speaker:'pet'});
  const box=h.nodes.get('stage-caption');await h.clock.advance(7000);
  assert.equal(box.dataset.speaker,'小鲸鱼的回复');assert.equal(box.writes.includes(text.slice(0,36)),true);
  assert.equal(box.writes.includes(text.slice(36,72)),true);assert.equal(box.textContent,text.slice(72));
  assert.equal(h.scope.__stageCaption.state,'holding');
  h.emit({id:2,at:h.clock.now/1000,text:'<img src=x onerror=alert(1)>'});await h.clock.advance(2000);
  assert.equal(box.textContent,'<img src=x onerror=alert(1)>');assert.equal(box.children.length,0);
  h.event('pagehide');assert.equal(box.hidden,true);assert.equal(h.scope.__stageCaption.state,'idle');
  await h.clock.advance(15000);assert.equal(box.hidden,true);
});

test('caption demo is explicit and captions=0 remains off after page lifecycle changes',async()=>{
  const demo=harness({dom:true,search:'?caption_demo=1'});demo.run('stage-captions');await demo.clock.advance(650);
  assert.equal(demo.scope.__stageCaption.id,'DEMO_ONLY');demo.event('pagehide');
  const off=harness({dom:true,search:'?captions=0&caption_demo=1'});off.run('stage-captions');
  off.event('pagehide');off.event('pageshow');await off.clock.advance(2000);
  assert.equal(off.nodes.get('stage-caption').hidden,true);assert.equal(off.subscriberCount,0);
});

test('empty caption erases visible and diagnostic text and invalidates typewriter callbacks',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  h.emit({id:1,at:h.clock.now/1000,text:'旧字幕仍在逐字显示'});
  await h.clock.advance(120);
  h.emit({id:2,at:h.clock.now/1000,text:''});
  const box=h.nodes.get('stage-caption');
  assert.equal(box.hidden,true);assert.equal(box.textContent,'');
  assert.equal(h.scope.__stageCaption.text,undefined);
  await h.clock.advance(10000);
  assert.equal(box.hidden,true);assert.equal(box.textContent,'');
});

test('thinking bubble stays within stage margins and effects respect actor/disabled/reduced motion',async()=>{
  const h=harness({dom:true});h.scope.__stageReactionsEnabled=true;h.run('stage-overlay');
  h.emit({thinking:true,thinking_actor:'pet'});
  const layer=h.nodes.get('stage').querySelector('.so-layer'),bubble=layer.querySelector('.so-bubble');
  assert.equal(bubble.classList.contains('on'),true);
  assert.ok(parseFloat(bubble.style.left)>=24 && parseFloat(bubble.style.left)+bubble.offsetWidth<=1056);
  h.emit({},[],{name:'clap',seq:1,at:h.clock.now/1000,actor:'both'});
  assert.equal(layer.children.filter(node=>node.className==='so-clap'||node.className==='so-fx').length,8);
  assert.equal(h.nodes.get('corner-pet').contentWindow.__songroomGesture.name,'bounce');
  h.scope.__stageReactionsEnabled=false;h.event('stage-settings');
  assert.equal(layer.children.length,1);assert.equal(bubble.classList.contains('on'),false);
  const reduced=harness({dom:true,reduced:true});reduced.scope.__stageReactionsEnabled=true;reduced.run('stage-overlay');
  reduced.emit({},[],{name:'clap',seq:1,at:reduced.clock.now/1000,actor:'both'});
  assert.equal(reduced.nodes.get('stage').querySelector('.so-layer').children.length,1);
  h.event('pagehide');reduced.event('pagehide');
});

test('music card uses actual playback/queue state and hides when idle or disconnected',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  h.emitMusic({playing:true,title:'真实测试曲',queued:2,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-card').hidden,false);assert.equal(h.nodes.get('music-title').textContent,'真实测试曲');
  assert.equal(h.nodes.get('music-subtitle').textContent,'待播 2 首');
  h.emitMusic({playing:false,title:'',queued:0,pending:0,resolving:false});assert.equal(h.nodes.get('music-card').hidden,true);
  h.emitMusic(null);assert.equal(h.nodes.get('music-card').hidden,true);h.event('pagehide');
});

test('settings completion from before pagehide cannot overwrite resumed settings or start a duplicate loop',async()=>{
  let count=0,release;
  const h=harness({dom:true,fetch:async()=>({ok:true,json:async()=>{
    count++;
    if(count===1)return new Promise(resolve=>{release=resolve;});
    return {cast:'main',reactions:true};
  }})});
  h.run('stage-layout');await flush();h.event('pagehide');h.event('pageshow');await flush();
  release({cast:'pet',reactions:false});await flush();assert.equal(h.nodes.get('stage').dataset.cast,'main');
  await h.clock.advance(1500);assert.equal(count,3);h.event('pagehide');
});

test('gift gestures are typed automatic reactions for both actors and obey settings',()=>{
  const h=harness({dom:true});h.scope.__stageReactionsEnabled=true;h.run('stage-overlay');
  h.emit({},[],{name:'gift:gesture:tilt',seq:1,at:h.clock.now/1000,actor:'both'});
  for(const name of ['main-frame','corner-pet']) {
    const view=h.nodes.get(name)?.contentWindow;
    assert.ok(view);assert.equal(view.__songroomGesture.name,'tilt');assert.equal(view.__songroomGesture.automatic,true);
  }
  const pet=h.nodes.get('corner-pet').contentWindow;
  pet.__songroomGesture=null;
  h.emit({},[],{name:'gift:gesture:unsupported',seq:2,at:h.clock.now/1000,actor:'both'});
  assert.equal(pet.__songroomGesture,null);
  h.scope.__stageReactionsEnabled=false;
  h.emit({},[],{name:'gift:gesture:bounce',seq:3,at:h.clock.now/1000,actor:'both'});
  assert.equal(pet.__songroomGesture,null);h.event('pagehide');
});
