const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const response=data=>({ok:true,json:async()=>data});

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
