const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const response=data=>({ok:true,json:async()=>data});

test('automatic effect expiry survives projection and suppresses late or unbounded effects',async()=>{
  let state={effect_seq:0},sequence=0;const seen=[];
  const h=harness({fetch:async()=>response(state)});
  h.run('stage-client');h.scope.StageClient.subscribe(value=>seen.push(value));await flush();
  const expires=h.clock.now+1500;
  state={effect:'talent:selfie',effect_actor:'pet',effect_seq:++sequence,
    effect_at:h.clock.now/1000,effect_expires_at_ms:expires};
  await h.clock.advance(250);
  assert.equal(seen.at(-1).state.effect_expires_at_ms,expires);
  assert.equal(seen.at(-1).effect.expires_at_ms,expires);
  for(const value of [h.clock.now-1,h.clock.now+10000,'not-a-time',true]) {
    state={...state,effect_seq:++sequence,effect_expires_at_ms:value};
    await h.clock.advance(250);assert.equal(seen.at(-1).effect,null);
  }
  state={effect:'talent:cancel',effect_actor:'both',effect_seq:++sequence,effect_at:h.clock.now/1000};
  await h.clock.advance(250);assert.equal(seen.at(-1).effect.name,'talent:cancel');
  h.scope.StageClient.stop();
});

test('caption bounds count complete Unicode characters without losing accepted astral text',async()=>{
  const full='鲸🐟'.repeat(500),seen=[];
  const h=harness({fetch:async()=>response({text:full+'额外',captions:{pet:{speaker:'pet',text:full+'额外'}}})});
  h.run('stage-client');h.scope.StageClient.subscribe(value=>seen.push(value.state));await flush();
  assert.equal(seen.at(-1).text,full);assert.equal(seen.at(-1).captions.pet.text,full);
  h.scope.StageClient.stop();
});

test('dual caption and mouth projections are actor scoped and drop unknown or private fields',async()=>{
  const at=1800000000, a='a'.repeat(32), b='b'.repeat(32), seen=[],main=[],pet=[];
  let state={text:'legacy latest',speaker:'pet',captions:{
    main:{id:1,at,text:'大鲸鱼一句',speaker:'main',playback_id:a,order:'9007199254740993',question:'PRIVATE'},
    pet:{id:2,at,text:'小鲸鱼一句',speaker:'pet',playback_id:b},private:{text:'PRIVATE'}}};
  let actors={main:{updated_at:at,peak:.2,source_pid:7,session_count:1,speaker:'main',playback_id:a},
    pet:{updated_at:at,peak:.4,source_pid:8,session_count:1,speaker:'pet',playback_id:b}};
  const h=harness({fetch:async url=>response(url.endsWith('mouth.json') ? {...actors.pet,actors,private:'PRIVATE'} : state)});
  h.run('stage-client');h.scope.StageClient.subscribe(s=>seen.push(s.state));
  h.scope.StageClient.subscribeMouth(m=>main.push(m),'main');h.scope.StageClient.subscribeMouth(m=>pet.push(m),'pet');await flush();
  assert.equal(seen.at(-1).text,'legacy latest');assert.equal(seen.at(-1).captions.main.playback_id,a);
  assert.equal(seen.at(-1).captions.main.order,'9007199254740993');
  assert.equal(main.at(-1).playback_id,a);assert.equal(pet.at(-1).playback_id,b);
  assert.equal(JSON.stringify(seen).includes('PRIVATE'),false);
  assert.equal(JSON.stringify(main).includes('PRIVATE'),false);
  actors={pet:actors.pet};await h.clock.advance(65);
  assert.equal(main.at(-1),null);assert.equal(pet.at(-1).playback_id,b);
  state={captions:{main:{id:3,at,text:'wrong actor',speaker:'pet'}}};await h.clock.advance(250);
  assert.equal(seen.at(-1).captions.main,undefined);h.scope.StageClient.stop();
});

test('speech and shared mouth retain only the same strict opaque playback id',async()=>{
  let playback_id='a'.repeat(32);
  const states=[],mouths=[];
  const h=harness({fetch:async url=>response(url.endsWith('mouth.json')
    ? {updated_at:h.clock.now/1000,peak:.2,source_pid:8,session_count:1,speaker:'pet',playback_id}
    : {id:1,at:h.clock.now/1000,text:'你好。',speaker:'pet',playback_id})});
  h.run('stage-client');h.scope.StageClient.subscribe(value=>states.push(value.state));
  h.scope.StageClient.subscribeMouth(value=>mouths.push(value));await flush();
  assert.equal(states.at(-1).playback_id,playback_id);assert.equal(mouths.at(-1).playback_id,playback_id);
  for(const invalid of ['b'.repeat(31),'B'.repeat(32),'<private-detail>',42,{},null]) {
    playback_id=invalid;await h.clock.advance(250);
    assert.equal(states.at(-1).playback_id,undefined);assert.equal(mouths.at(-1).playback_id,undefined);
  }
  h.scope.StageClient.stop();
});

test('thinking snapshots reject older orders and legacy overwrite without dropping captions',async()=>{
  let state={thinking:true,thinking_actor:'main'};
  const seen=[];
  const h=harness({fetch:async()=>response(state)});h.run('stage-client');
  h.scope.StageClient.subscribe(value=>seen.push(value));await flush();
  assert.equal(seen.at(-1).state.thinking,true);
  state={thinking:false,thinking_actor:'main',thinking_order:'9007199254740994'};
  await h.clock.advance(250);assert.equal(seen.at(-1).state.thinking,false);
  for(const old of ['9007199254740993',undefined,true,'18446744073709551616']) {
    state={thinking:true,thinking_actor:'main',thinking_order:old,text:'新字幕'};
    await h.clock.advance(250);assert.equal(seen.at(-1).state.thinking,false);
    assert.equal(seen.at(-1).state.text,'新字幕');
  }
  state={thinking:true,thinking_actor:'pet',thinking_order:'9007199254740995'};
  await h.clock.advance(250);
  state={thinking:false,thinking_actor:'main',thinking_order:'9007199254740994'};
  await h.clock.advance(250);
  assert.equal(seen.at(-1).state.thinking_actor,'pet');
  assert.equal(seen.at(-1).state.thinking,true);
  state={thinking:false,thinking_actor:'pet',thinking_order:'9007199254740995'};
  await h.clock.advance(250);assert.equal(seen.at(-1).state.thinking,false);
  h.scope.StageClient.stop();
});

test('an ordered thinking snapshot cannot stay stuck after the stage server resets',async()=>{
  let state={thinking:true,thinking_actor:'main',thinking_order:'123'};
  const seen=[];
  const h=harness({fetch:async()=>response(state)});h.run('stage-client');
  h.scope.StageClient.subscribe(value=>seen.push(value));await flush();
  state={thinking:false,thinking_actor:'main'};
  await h.clock.advance(26000);
  assert.equal(seen.at(-1).state.thinking,false);
  h.scope.StageClient.stop();
});

test('one poll broadcasts every new same-frame event to all subscribers and accepts server id reset',async()=>{
  let state={interactions:[]};const urls=[];
  const h=harness({fetch:async url=>{urls.push(url);return response(state);}});h.run('stage-client');
  const a=[],b=[],c=[];const client=h.scope.StageClient;
  client.subscribe(value=>a.push(value));client.subscribe(value=>b.push(value));client.subscribe(value=>c.push(value));
  await flush();assert.equal(urls.length,1);assert.equal(client.stats.stateSubscribers,3);
  const at=h.clock.now/1000;
  state={interactions:[{id:3,at,kind:'gift',username:'乙',text:'测试礼物'},{id:2,at,kind:'entrance',username:'甲'}]};
  await h.clock.advance(250);
  assert.deepEqual(Array.from(a.at(-1).interactions,item=>item.id),[2,3]);
  assert.equal(a.at(-1),b.at(-1));assert.equal(a.at(-1),c.at(-1));
  await h.clock.advance(250);assert.equal(a.at(-1).interactions.length,0);
  state={interactions:[{id:1,at:at+.5,kind:'gift',username:'新进程',text:'新礼物'}]};
  await h.clock.advance(250);assert.equal(a.at(-1).interactions[0].username,'新进程');
  assert.equal(client.stats.stateRequests,4);assert.equal(client.stats.stateSuccesses,4);client.stop();
});

test('first snapshot establishes an alert baseline; failures back off and success restores 250ms',async()=>{
  let count=0;const snapshots=[];
  const h=harness({fetch:async()=>{
    count++;if(count===2||count===3)throw new Error('offline');
    return response({effect_seq:8,effect_at:h.clock.now/1000,effect:'clap',interactions:[{id:1,at:h.clock.now/1000,kind:'gift'}]});
  }});h.run('stage-client');h.scope.StageClient.subscribe(value=>snapshots.push(value));await flush();
  assert.equal(snapshots[0].effect,null);assert.equal(snapshots[0].interactions.length,0);
  await h.clock.advance(250);assert.equal(h.scope.StageClient.stats.delayMs,500);assert.equal(snapshots.at(-1).connected,false);
  await h.clock.advance(500);assert.equal(h.scope.StageClient.stats.delayMs,1000);
  await h.clock.advance(1000);assert.equal(h.scope.StageClient.stats.delayMs,250);
  assert.equal(h.scope.StageClient.stats.stateFailures,2);assert.equal(h.scope.StageClient.stats.stateSuccesses,2);
  h.scope.StageClient.stop();
});

test('pagehide stops and aborts polling; pageshow drops hidden historical alerts and resumes once',async()=>{
  let complete,signal,calls=0;const snapshots=[];
  const h=harness({fetch:async(url,options)=>{
    calls++;signal=options.signal;
    if(calls===1)return new Promise(resolve=>{complete=resolve;});
    return response({interactions:[{id:1,at:h.clock.now/1000,kind:'gift'}]});
  }});h.run('stage-client');h.scope.StageClient.subscribe(value=>snapshots.push(value));
  h.event('pagehide');assert.equal(signal.aborted,true);await h.clock.advance(1000);assert.equal(calls,1);
  complete(response({thinking:true}));await flush();assert.equal(snapshots.length,0);
  h.event('pageshow');await flush();assert.equal(calls,2);assert.equal(snapshots.at(-1).interactions.length,0);
  assert.equal(h.scope.StageClient.stats.running,true);h.scope.StageClient.start();assert.equal(calls,2);
  h.scope.StageClient.stop();
});

test('a hidden preview sends no state or mouth requests and resumes without replaying hidden alerts',async()=>{
  let calls=0;
  const h=harness({fetch:async()=>{calls++;return response({interactions:[{id:calls,at:h.clock.now/1000,kind:'gift'}]});}});
  h.scope.document.visibilityState='hidden';h.run('stage-client');
  const seen=[];h.scope.StageClient.subscribe(value=>seen.push(value));
  h.scope.StageClient.subscribeMouth(()=>{});
  await h.clock.advance(5000);assert.equal(calls,0);
  h.scope.document.visibilityState='visible';h.event('visibilitychange');await flush();
  assert.equal(calls,2);assert.equal(seen.at(-1).interactions.length,0);
  h.scope.document.visibilityState='hidden';h.event('visibilitychange');
  await h.clock.advance(5000);assert.equal(calls,2);
  h.scope.document.visibilityState='visible';h.event('visibilitychange');await flush();
  assert.equal(calls,4);assert.equal(seen.at(-1).interactions.length,0);h.scope.StageClient.stop();
});

test('optional music card uses only public fields, polls at 3s, and respects music=0',async()=>{
  for(const disabled of [false,true]) {
    const seen=[],urls=[];
    const h=harness({search:disabled?'?music=0':'',fetch:async url=>{
      urls.push(url);return response(url.endsWith('/music/status')?{code:200,data:{playing:true,current_title:'测试曲',queued_count:2,
        pending_requests:['等待解析'],resolving:'编号',cookie:'must-not-leak',file_path:'/private/audio'}}:{});
    }});h.run('stage-client');h.scope.StageClient.subscribe(()=>{});h.scope.StageClient.subscribeMusic(value=>seen.push(value));await flush();
    if(disabled)assert.equal(urls.filter(url=>url.endsWith('/music/status')).length,0);
    else {
      assert.equal(JSON.stringify(seen[0]).includes('must-not-leak'),false);assert.equal(seen[0].title,'测试曲');
      await h.clock.advance(3000);assert.equal(urls.filter(url=>url.endsWith('/music/status')).length,2);
    }
    h.scope.StageClient.stop();const before=urls.length;await h.clock.advance(6000);assert.equal(urls.length,before);
  }
});

test('music preparation and failure are booleans without provider error text',async()=>{
  const seen=[];
  const h=harness({fetch:async url=>response(url.endsWith('/music/status')
    ? {code:200,data:{playing:false,preparing:true,current_title:'测试曲',last_error:'PRIVATE_COOKIE_AND_PATH'}} : {})});
  h.run('stage-client');h.scope.StageClient.subscribeMusic(value=>seen.push(value));await flush();
  assert.equal(seen.at(-1).preparing,true);
  assert.equal(seen.at(-1).failed,true);
  assert.equal(JSON.stringify(seen).includes('PRIVATE_COOKIE_AND_PATH'),false);
  h.scope.StageClient.stop();
});
