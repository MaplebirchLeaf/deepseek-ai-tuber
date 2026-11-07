const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const item=(h,id,kind,username,text='')=>({id,at:h.clock.now/1000,kind,username,text});
const captionPages=box=>box.writes.filter(Boolean);
const playA='a'.repeat(32),playB='b'.repeat(32);
const mouth=(h,id,active,extra={})=>({updated_at:h.clock.now/1000,source_pid:8,session_count:active,peak:0,speaker:'pet',playback_id:id,...extra});

test('caption page appears immediately with its actor and an unobtrusive page position',()=>{
  const h=harness({dom:true});h.nodes.get('stage').dataset.layout='clean-landscape';h.run('stage-captions');
  h.emit({captions:{pet:{id:1,at:h.clock.now/1000,text:'乙，我听见啦。',speaker:'pet'}}});
  const box=h.nodes.get('stage-caption-pet');
  assert.equal(box.textContent,'乙，我听见啦。');assert.equal(box.dataset.actor,'pet');
  assert.equal(box.dataset.speaker,'小鲸鱼');assert.equal(box.dataset.page,'');
  h.event('pagehide');
});

test('measured dual caption pages fit two real font lines without dropping wide letters or Unicode',async()=>{
  const h=harness({dom:true});h.nodes.get('stage').dataset.layout='clean-landscape';
  const measure=text=>Array.from(text).reduce((sum,char)=>sum+(/[\u0000-\u007f]/.test(char)?(char==='W'?29:14):28),0);
  const create=h.scope.document.createElement;
  h.scope.document.createElement=tag=>{const node=create(tag);if(tag==='canvas')node.getContext=()=>({measureText:text=>({width:measure(text)})});return node;};
  h.scope.getComputedStyle=()=>({width:'588px',paddingLeft:'18px',paddingRight:'18px',borderLeftWidth:'2px',borderRightWidth:'2px',
    font:'500 28px sans-serif',letterSpacing:'.3px'});
  h.run('stage-captions');
  const text='甲，你刚才说的细节我都听见了。这一局差点就过了，不过我们已经找到诀窍。WWWW WWWW WWWW WWWW，接下来换我接着讲。\n'
    +'欢迎回来🐟，坐一会儿也好；今天这段路，我们慢慢走完。';
  h.emit({captions:{main:{id:1,at:h.clock.now/1000,text,speaker:'main'}}});
  const box=h.nodes.get('stage-caption');assert.match(box.dataset.page,/^1\s*\/\s*[2-9]/);
  assert.ok(box.textContent.endsWith('这一局差点就过了，'));
  await h.clock.advance(60000);
  const pages=box.writes.filter(Boolean);
  assert.equal(pages.join('').replace(/\n/g,''),text.replace(/\n/g,''));
  for(const page of pages) {
    const lines=page.split('\n');assert.ok(lines.length<=2);
    assert.ok(lines.every(line=>measure(line)+Array.from(line).length*.3<=548));
    assert.ok(!/[A-Za-z]\n[A-Za-z]/.test(page));
  }
  assert.equal(box.dataset.page,'');h.event('pagehide');
});

test('new playback replaces every old page callback while retaining the complete new reply and tail',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  h.emit({id:1,at:h.clock.now/1000,text:'这是一段还没有显示完毕的旧回复。接下来这些旧字不应闯进新的台词。',speaker:'pet',playback_id:playA});
  h.emitMouth(mouth(h,playA,1));await h.clock.advance(500);
  const box=h.nodes.get('stage-caption'),from=box.writes.length;
  const text='乙，你的新问题我已经听见了。这里先接住你的话，再慢慢说完这一句。';
  h.emit({id:2,at:h.clock.now/1000,text,speaker:'pet',playback_id:playB});
  for(let n=0;n<15;n++){h.emitMouth(mouth(h,playB,1));await h.clock.advance(1000);}
  assert.equal(box.writes.slice(from).filter(Boolean).join('').replace(/\n/g,''),text);
  assert.equal(box.hidden,false);assert.equal(h.scope.__stageCaption.playback_id,playB);
  h.emitMouth(mouth(h,playA,0,{updated_at:(h.clock.now-1000)/1000}));assert.equal(box.hidden,false);
  h.emitMouth(mouth(h,playB,0));await h.clock.advance(1799);assert.equal(box.hidden,false);
  await h.clock.advance(1);assert.equal(box.hidden,true);assert.equal(box.dataset.page,'');h.event('pagehide');
});

test('dual captions coexist and one actor ending cannot hide the other playback',async()=>{
  const h=harness({dom:true});h.nodes.get('stage').dataset.layout='clean-landscape';h.run('stage-captions');
  const captions={main:{id:1,at:h.clock.now/1000,text:'大鲸鱼接住甲的话。',speaker:'main',playback_id:playA,order:'10'},
    pet:{id:2,at:h.clock.now/1000,text:'小鲸鱼正在回应乙。',speaker:'pet',playback_id:playB,order:'11'}};
  const tick=(main=1,pet=1)=>h.emitMouth({...mouth(h,playB,pet),actors:{
    main:mouth(h,playA,main,{speaker:'main'}),pet:mouth(h,playB,pet)}});
  h.emit({...captions.pet,captions});tick();
  for(let i=0;i<3;i++){await h.clock.advance(1000);tick();}
  const a=h.nodes.get('stage-caption'),b=h.nodes.get('stage-caption-pet');
  assert.equal(a.textContent,'大鲸鱼接住甲的话。');assert.equal(b.textContent,'小鲸鱼正在回应乙。');
  assert.equal(a.hidden,false);assert.equal(b.hidden,false);
  tick(0,1);await h.clock.advance(1000);tick(0,1);await h.clock.advance(800);
  assert.equal(a.hidden,true);assert.equal(b.hidden,false);
  captions.main={id:3,at:h.clock.now/1000,text:'',speaker:'main',order:'20'};h.emit({captions});
  assert.equal(b.hidden,false);h.event('pagehide');assert.equal(b.hidden,true);
});

test('sequential voices can leave main tail caption visible beside the new pet caption',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const main={id:1,at:h.clock.now/1000,text:'甲，我听见啦。',speaker:'main',playback_id:playA,order:'10'};
  h.emit({captions:{main}});h.emitMouth(mouth(h,playA,1,{speaker:'main'}));await h.clock.advance(1000);
  h.emitMouth(mouth(h,playA,0,{speaker:'main'}));await h.clock.advance(200);
  const pet={id:2,at:h.clock.now/1000,text:'乙，接着说呀。',speaker:'pet',playback_id:playB,order:'11'};
  h.emit({captions:{main,pet}});
  const tick=()=>h.emitMouth({...mouth(h,playB,1),actors:{main:mouth(h,playA,0,{speaker:'main'}),pet:mouth(h,playB,1)}});
  tick();await h.clock.advance(500);tick();
  const a=h.nodes.get('stage-caption'),b=h.nodes.get('stage-caption-pet');
  assert.equal(a.textContent,main.text);assert.equal(b.textContent,pet.text);
  assert.equal(a.hidden,false);assert.equal(b.hidden,false);
  await h.clock.advance(1099);assert.equal(a.hidden,false);
  await h.clock.advance(1);assert.equal(a.hidden,true);assert.equal(b.hidden,false);h.event('pagehide');
});

test('dual clears, disconnect and page lifecycle cannot replay stale actor captions',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const captions={main:{id:1,at:h.clock.now/1000,text:'甲的旧台词',speaker:'main',order:'10'},
    pet:{id:2,at:h.clock.now/1000,text:'乙的旧台词',speaker:'pet',order:'11'}};
  h.emit({captions});await h.clock.advance(500);
  const a=h.nodes.get('stage-caption'),b=h.nodes.get('stage-caption-pet');
  assert.equal(a.hidden,false);assert.equal(b.hidden,false);
  h.emit({captions},[],null,false);assert.equal(a.hidden,true);assert.equal(b.hidden,true);
  h.emit({captions});await h.clock.advance(2000);assert.equal(a.hidden,true);assert.equal(b.hidden,true);
  const clear={main:{id:3,at:h.clock.now/1000,text:'',speaker:'main',order:'20'},
    pet:{id:3,at:h.clock.now/1000,text:'',speaker:'pet',order:'20'}};
  h.emit({captions:clear});h.emit({captions});assert.equal(a.hidden,true);assert.equal(b.hidden,true);
  h.event('pagehide');h.event('pageshow');h.emit({captions:clear});h.emit({captions});
  await h.clock.advance(2000);assert.equal(a.hidden,true);assert.equal(b.hidden,true);
  h.emit({captions:{pet:{id:4,at:h.clock.now/1000,text:'新回复',speaker:'pet',order:'21'}}});
  await h.clock.advance(500);assert.equal(a.hidden,true);assert.equal(b.textContent,'新回复');
  h.event('pagehide');
});

test('narrow dual caption pages retain punctuation with its phrase',async()=>{
  const h=harness({dom:true});h.nodes.get('stage').dataset.layout='clean-landscape';h.run('stage-captions');
  h.emit({captions:{main:{id:1,at:h.clock.now/1000,text:'甲，你刚才说的那段我听见了。',speaker:'main'}}});
  await h.clock.advance(1500);
  assert.equal(h.nodes.get('stage-caption').textContent,'甲，你刚才说的那段我听见了。');h.event('pagehide');
});

test('legacy pet watermark cannot reject the independent main slot during dual migration',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const main={id:1,at:h.clock.now/1000-.1,text:'主角色仍在说话',speaker:'main',order:'10'},
    pet={id:2,at:h.clock.now/1000,text:'副角色的独立回复',speaker:'pet',order:'11'};
  h.emit(pet);await h.clock.advance(200);
  h.emit({...pet,captions:{main,pet}});await h.clock.advance(800);
  assert.equal(h.nodes.get('stage-caption').textContent,main.text);
  assert.equal(h.nodes.get('stage-caption-pet').textContent,pet.text);
  assert.equal(h.nodes.get('stage-caption').hidden,false);assert.equal(h.nodes.get('stage-caption-pet').hidden,false);
  h.event('pagehide');h.event('pageshow');h.emit({captions:{main,pet}});await h.clock.advance(1000);
  assert.equal(h.nodes.get('stage-caption').hidden,true);assert.equal(h.nodes.get('stage-caption-pet').hidden,true);
});

test('dual migration does not replay a legacy pet caption that already expired',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const pet={id:1,at:h.clock.now/1000,text:'已经播完的旧句',speaker:'pet',order:'10'};
  h.emit(pet);await h.clock.advance(9000);assert.equal(h.nodes.get('stage-caption').hidden,true);
  const main={id:2,at:h.clock.now/1000,text:'主角色新回复',speaker:'main',order:'11'};
  h.emit({captions:{main,pet}});await h.clock.advance(1000);
  assert.equal(h.nodes.get('stage-caption').textContent,main.text);
  assert.equal(h.nodes.get('stage-caption-pet').hidden,true);h.event('pagehide');
});

test('legacy fallback after dual negotiation retains actor slots and clears both on disconnect',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const captions={main:{id:1,at:h.clock.now/1000,text:'主角色当前台词',speaker:'main',order:'10'},
    pet:{id:2,at:h.clock.now/1000,text:'副角色当前台词',speaker:'pet',order:'11'}};
  h.emit({captions});await h.clock.advance(1000);
  h.emit(captions.pet);await h.clock.advance(1000);
  assert.equal(h.nodes.get('stage-caption').textContent,captions.main.text);
  assert.equal(h.nodes.get('stage-caption-pet').textContent,captions.pet.text);
  h.emit(captions.pet,[],null,false);
  assert.equal(h.nodes.get('stage-caption').hidden,true);assert.equal(h.nodes.get('stage-caption-pet').hidden,true);
  h.emit({captions});await h.clock.advance(1000);
  assert.equal(h.nodes.get('stage-caption').hidden,true);assert.equal(h.nodes.get('stage-caption-pet').hidden,true);
  h.event('pagehide');
});

test('identified caption waits through real playback activity, then gives the final page a short read',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  h.emit({id:1,at:h.clock.now/1000,text:'累了就坐一会。',speaker:'pet',playback_id:playA});
  h.emitMouth(mouth(h,playA,1));
  const box=h.nodes.get('stage-caption');
  for(let index=0;index<9;index++) {await h.clock.advance(1000);h.emitMouth(mouth(h,playA,1));assert.equal(box.hidden,false);}
  assert.equal(h.scope.__stageCaption.state,'holding');
  h.emitMouth(mouth(h,playA,0));await h.clock.advance(1000);
  h.emitMouth(mouth(h,playA,1)); // A terminal end cannot be reopened by the same id.
  await h.clock.advance(799);assert.equal(box.hidden,false);
  await h.clock.advance(1);assert.equal(box.hidden,true);
  h.event('pagehide');
});

test('previous playback and wrong actor cannot finish the next caption with the same speaker',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  h.emit({id:1,at:h.clock.now/1000,text:'上一句。',speaker:'pet',playback_id:playA});h.emitMouth(mouth(h,playA,1));
  await h.clock.advance(500);
  h.emit({id:2,at:h.clock.now/1000,text:'这一句。',speaker:'pet',playback_id:playB});
  h.emitMouth(mouth(h,playA,0)); // Old end can arrive after the new caption.
  h.emitMouth(mouth(h,playB,1));
  await h.clock.advance(500);
  h.emitMouth(mouth(h,playB,0,{speaker:'main'}));
  h.emitMouth(mouth(h,playA,0,{updated_at:(h.clock.now-600)/1000}));
  const box=h.nodes.get('stage-caption');assert.equal(box.hidden,false);assert.equal(box.textContent,'这一句。');
  for(let index=0;index<3;index++) {h.emitMouth(mouth(h,playB,1));await h.clock.advance(1000);assert.equal(box.hidden,false);}
  h.emitMouth(mouth(h,'c'.repeat(32),1));assert.equal(box.hidden,true); // A verified newer session removes the old caption.
  h.event('pagehide');
});

test('fresh end received before the caption is accepted even when its timestamp precedes state.at',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  h.emitMouth(mouth(h,playA,0));await h.clock.advance(200);
  h.emit({id:1,at:h.clock.now/1000,text:'回来啦。',speaker:'pet',playback_id:playA});
  const box=h.nodes.get('stage-caption');await h.clock.advance(500);assert.equal(box.textContent,'回来啦。');
  await h.clock.advance(1520);assert.equal(box.hidden,true);
  h.event('pagehide');
});

test('identified caption cannot be held by stale, missing, or failed mouth signals',async()=>{
  for(const mode of ['expires','stale','missing']) {
    const h=harness({dom:true});h.run('stage-captions');
    h.emit({id:1,at:h.clock.now/1000,text:'等我一下。',speaker:'pet',playback_id:playA});
    if(mode!=='missing') h.emitMouth(mouth(h,playA,1,{updated_at:(h.clock.now-(mode==='stale'?2000:0))/1000}));
    h.emitMouth(null);
    const box=h.nodes.get('stage-caption');await h.clock.advance(1499);assert.equal(box.hidden,false);
    await h.clock.advance(1);assert.equal(box.hidden,true);
    h.event('pagehide');
  }
});

test('identified speech clear, disconnect and pagehide invalidate pending end and freshness callbacks',async()=>{
  for(const cancel of ['empty','disconnect','pagehide']) {
    const h=harness({dom:true});h.run('stage-captions');
    const state={id:1,at:h.clock.now/1000,text:'还在说话。',speaker:'pet',playback_id:playA};
    h.emit(state);h.emitMouth(mouth(h,playA,1));await h.clock.advance(200);
    if(cancel==='empty')h.emit({id:2,at:h.clock.now/1000,text:''});
    else if(cancel==='disconnect')h.emit(state,[],null,false);
    else h.event('pagehide');
    h.emitMouth(mouth(h,playA,0));await h.clock.advance(2000);
    assert.equal(h.nodes.get('stage-caption').hidden,true);assert.equal(h.scope.__stageCaption.state,'idle');
    h.event('pagehide');
  }
});

test('legacy or malformed playback id retains 6500ms after its immediate final page',async()=>{
  for(const playback_id of [undefined,'INVALID']) {
    const h=harness({dom:true});h.run('stage-captions');
    h.emit({id:1,at:h.clock.now/1000,text:'累了就坐一会。',speaker:'pet',playback_id});
    h.emitMouth(mouth(h,playA,1));const box=h.nodes.get('stage-caption');
    assert.equal(box.textContent,'累了就坐一会。');
    await h.clock.advance(6499);assert.equal(box.hidden,false);
    await h.clock.advance(1);assert.equal(box.hidden,true);
    h.event('pagehide');
  }
});

test('ready is idle; actual playing/speaker and offline determine the status',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  h.emit({thinking:false});assert.equal(h.nodes.get('stage').dataset.activity,'idle');
  h.nodes.get('corner-pet').contentWindow.__songroomLipStatus={ready:true,playing:true,speaker:'pet'};
  h.emit({thinking:false});assert.equal(h.nodes.get('stage').dataset.activity,'speaking');
  assert.equal(h.nodes.get('stage-status').textContent,'小鲸鱼在说话');
  h.emit({},[],null,false);assert.equal(h.nodes.get('stage').dataset.activity,'offline');
  assert.match(h.nodes.get('stage-status').textContent,/断线/);
  h.event('pagehide');
});

test('explicit legacy rehearsal reminders are labelled, FIFO, bounded, and comments expire',async()=>{
  const h=harness({dom:true,search:'?hud_demo=1'});h.run('stage-layout');await flush();
  const toast=h.nodes.get('interaction-toast');
  h.emit({},[item(h,1,'comment','观众','<b>原样留言</b>'),item(h,2,'gift','甲','测试礼物'),
    item(h,3,'entrance','乙'),item(h,4,'gift','丙','另一礼物')]);
  assert.match(toast.textContent,/甲.*测试礼物/);assert.equal(h.nodes.get('recent-text').textContent,'演练 · 观众：<b>原样留言</b>');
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
  const h=harness({dom:true,search:'?hud_demo=1',fetch:async()=>({ok:true,json:async()=>({cast:'both',reactions:enabled})})});
  h.run('stage-layout');await flush();
  h.emit({},[item(h,1,'gift','甲','一'),item(h,2,'gift','乙','二')]);
  enabled=false;await h.clock.advance(1500);assert.equal(h.nodes.get('interaction-toast').hidden,true);
  const count=h.nodes.get('interaction-toast').writes.length;
  h.emit({},[item(h,3,'gift','丙','三')]);
  enabled=true;await h.clock.advance(6000);
  assert.equal(h.nodes.get('interaction-toast').writes.length,count);
  h.event('pagehide');
});

test('public stage hides mixed legacy comments and toasts while keeping host speaking state',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  h.nodes.get('main-frame').contentWindow.__songroomLipStatus={ready:true,playing:true,speaker:'main'};
  h.emit({text:'私聊模型输出不应当作观众留言'},[
    item(h,1,'comment','观众一样的名字','控制台或QQ私聊'),
    item(h,2,'gift','另一个名字','手工礼物'),item(h,3,'entrance','手工进场')]);
  assert.equal(h.nodes.get('recent-comment').hidden,true);
  assert.equal(h.nodes.get('recent-text').textContent,'');
  assert.equal(h.nodes.get('interaction-toast').hidden,true);
  assert.equal(h.nodes.get('interaction-toast').textContent,'');
  assert.equal(h.nodes.get('stage').dataset.activity,'speaking');
  assert.equal(h.nodes.get('stage-status').textContent,'大鲸鱼在说话');
  await h.clock.advance(10000);
  assert.equal(h.nodes.get('recent-comment').hidden,true);assert.equal(h.nodes.get('interaction-toast').hidden,true);
  h.event('pagehide');
});

test('caption text never uses HTML, all page characters survive, and pagehide clears timers',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const text=Array.from({length:80},(_,i)=>String.fromCharCode(0x4e00+i)).join('');
  h.emit({id:1,at:h.clock.now/1000,text,speaker:'pet'});
  const box=h.nodes.get('stage-caption');await h.clock.advance(30000);
  assert.equal(box.dataset.speaker,'小鲸鱼');
  assert.equal(captionPages(box).join('').replace(/\n/g,''),text);
  assert.ok(box.writes.every(page=>page.split('\n').length<=2));
  h.emit({id:2,at:h.clock.now/1000,text:'<img src=x onerror=alert(1)>'});await h.clock.advance(2000);
  assert.equal(box.textContent.replace(/\n/g,''),'<img src=x onerror=alert(1)>');assert.equal(box.children.length,0);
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

test('landscape caption pages preserve every character and explicit breaks within two lines',async()=>{
  const h=harness({dom:true});h.nodes.get('stage').dataset.layout='clean-landscape';h.run('stage-captions');
  const text='鲸'.repeat(14)+'\n'+'鱼'.repeat(70);
  h.emit({id:1,at:h.clock.now/1000,text});
  const box=h.nodes.get('stage-caption');await h.clock.advance(30000);
  assert.equal(captionPages(box).join('').replace(/\n/g,''),text.replace(/\n/g,''));
  assert.ok(box.writes.every(page=>page.split('\n').length<=2));
  h.event('pagehide');
});

test('caption pages pause at natural punctuation and remain readable before turning',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  h.emit({id:1,at:h.clock.now/1000,text:'今天见到你很开心。刚才那局差一点就过了，听你说完我再开下一局。'});
  const box=h.nodes.get('stage-caption');
  const first=box.textContent;
  assert.match(first,/。\n/);assert.match(first,/，$/);
  await h.clock.advance(2500);assert.equal(box.textContent,first);
  await h.clock.advance(1000);assert.notEqual(box.textContent,first);
  await h.clock.advance(20000);h.event('pagehide');
});

test('caption wrapping keeps ordinary English words together and plain emoji intact',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const text='Let me go, stay a little longer. 欢迎回来🐟，今天过得怎么样？';
  h.emit({id:1,at:h.clock.now/1000,text});
  const box=h.nodes.get('stage-caption');await h.clock.advance(30000);
  const pages=captionPages(box);
  assert.equal(pages.join('').replace(/\n/g,''),text);
  assert.ok(pages.every(page=>!/[A-Za-z]\n[A-Za-z]/.test(page)));
  h.event('pagehide');
});

test('disconnect stops old caption callbacks and reconnect never replays that same reply',async()=>{
  const h=harness({dom:true});h.run('stage-captions');
  const state={id:1,at:h.clock.now/1000,text:'这句话还在显示，小鲸鱼先听你讲。',speaker:'pet'};
  h.emit(state);await h.clock.advance(200);
  h.emit(state,[],null,false);
  const box=h.nodes.get('stage-caption');assert.equal(box.hidden,true);assert.equal(box.textContent,'');
  await h.clock.advance(4000);assert.equal(box.textContent,'');
  h.emit(state);await h.clock.advance(1000);assert.equal(box.hidden,true);
  h.emit({...state,id:2,at:h.clock.now/1000,text:'回来啦。',speaker:'main'});
  await h.clock.advance(500);assert.equal(box.dataset.speaker,'大鲸鱼');assert.equal(box.textContent,'回来啦。');
  h.event('pagehide');
});

test('empty caption erases visible and diagnostic text and invalidates pending callbacks',async()=>{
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

test('thinking bubble uses only three CSS dots without font glyphs or model fragments',()=>{
  const h=harness({dom:true});h.scope.__stageReactionsEnabled=true;h.run('stage-overlay');
  const bubble=h.nodes.get('stage').querySelector('.so-bubble');
  assert.equal(bubble.querySelector('.so-mind'),null);
  assert.equal(bubble.querySelector('.so-text'),null);
  const dots=bubble.querySelector('.so-dots');
  assert.equal(bubble.children.length,1);assert.equal(dots.children.length,3);
  assert.ok(dots.children.every(node=>node.tagName==='I' && node.textContent===''));
  const text=node=>node.textContent+node.children.map(text).join('');
  for(const actor of ['main','pet']) {
    h.emit({thinking:true,thinking_actor:actor,text:'模型正文',thinking_text:'原始思考',reasoning_content:'推理片段'});
    assert.equal(bubble.classList.contains('on'),true);
    assert.equal(text(bubble),'');
    h.emit({thinking:false});assert.equal(bubble.classList.contains('on'),false);
  }
  h.nodes.get('stage').dataset.cast='main';
  h.emit({thinking:true,thinking_actor:'pet'});assert.equal(bubble.classList.contains('on'),false);
  h.emit({thinking:true,thinking_actor:'main'});assert.equal(bubble.classList.contains('on'),true);
  h.emit({thinking:true,thinking_actor:'main'},[],null,false);assert.equal(bubble.classList.contains('on'),false);
  h.emit({thinking:true,thinking_actor:'main'});h.event('pagehide');
  assert.equal(bubble.classList.contains('on'),false);
  h.emit({thinking:true,thinking_actor:'main'});assert.equal(bubble.classList.contains('on'),false);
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

test('music card shows actual title/source and the exact request format while idle',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  h.emitMusic({playing:true,title:'真实测试曲',queued:2,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-card').hidden,false);assert.equal(h.nodes.get('music-title').textContent,'真实测试曲');
  assert.equal(h.nodes.get('music-subtitle').textContent,'接下来还有 2 首 · 点歌 『歌曲名』');
  h.emitMusic({playing:true,title:'正在推荐的歌',source:'recommendation',queued:0,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-label').textContent,'每日推荐');
  h.emitMusic({playing:true,title:'热歌测试曲',source:'recommendation',recommendationSource:'popular',queued:0,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-label').textContent,'流行热歌');
  h.emitMusic({playing:true,title:'正在推荐的歌',source:'recommendation',queued:0,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-title').textContent,'正在推荐的歌');
  assert.equal(h.nodes.get('music-subtitle').textContent,'点歌 『歌曲名』');
  h.emitMusic({playing:false,title:'过期曲名',queued:0,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-card').hidden,false);
  assert.equal(h.nodes.get('music-title').textContent,'等一首喜欢的歌');
  assert.equal(h.nodes.get('music-subtitle').textContent,'点歌 『歌曲名』');
  h.emitMusic({playing:true,title:'',queued:0,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-title').textContent,'这首歌正在放');
  h.emitMusic(null);assert.equal(h.nodes.get('music-card').hidden,false);
  assert.equal(h.nodes.get('music-title').textContent,'等一首喜欢的歌');
  h.emitMusic({playing:false,title:'',queued:0,pending:1,resolving:false});
  assert.equal(h.nodes.get('music-title').textContent,'在找下一首歌');
  assert.equal(h.nodes.get('music-subtitle').textContent,'在找 1 首 · 点歌 『歌曲名』');
  h.event('pagehide');
});

test('song failure keeps the actual old song and preparation never claims playback',async()=>{
  const h=harness({dom:true});h.run('stage-layout');await flush();
  h.emitMusic({playing:true,title:'原来这首',source:'recommendation',queued:0,pending:0,resolving:false,failed:true});
  assert.equal(h.nodes.get('music-title').textContent,'原来这首');
  assert.equal(h.nodes.get('music-label').textContent,'点播没接上');
  assert.equal(h.nodes.get('music-subtitle').textContent,'点歌 『歌曲名』');
  h.emitMusic({playing:false,preparing:true,title:'新歌',queued:0,pending:0,resolving:false,failed:false});
  assert.equal(h.nodes.get('music-title').textContent,'新歌');
  assert.equal(h.nodes.get('music-label').textContent,'正在准备');
  assert.equal(h.nodes.get('music-subtitle').textContent,'点歌 『歌曲名』');
  h.event('pagehide');
});

test('explicit music=0 keeps the song card disabled',async()=>{
  const h=harness({dom:true,search:'?music=0'});h.run('stage-layout');await flush();
  h.emitMusic({playing:true,title:'不应显示',queued:0,pending:0,resolving:false});
  assert.equal(h.nodes.get('music-card').hidden,true);h.event('pagehide');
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

test('a gift effect that expired between projection and rendering does not move either character',()=>{
  const h=harness({dom:true});h.scope.__stageReactionsEnabled=true;h.run('stage-overlay');
  h.emit({},[],{name:'gift:gesture:bounce',seq:1,at:h.clock.now/1000,actor:'both',expires_at_ms:h.clock.now-1});
  assert.equal(h.nodes.get('main-frame').contentWindow.__songroomGesture,undefined);
  assert.equal(h.nodes.get('corner-pet').contentWindow.__songroomGesture,undefined);
});
