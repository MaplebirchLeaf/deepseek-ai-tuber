const {test}=require('node:test');
const assert=require('node:assert/strict');
const {harness,flush}=require('./stage-harness.cjs');
const response=(data,status=200)=>({ok:status===200,status,json:async()=>data});

test('both actor mouths can play together and ending main keeps pet active',async()=>{
  const sample=(who,active=1)=>({updated_at:1800000000,peak:.5,source_pid:8,session_count:active,speaker:who});
  let actors={main:sample('main'),pet:sample('pet')};
  const parent=harness({fetch:async url=>response(url.endsWith('mouth.json') ? {...actors.pet,actors} : {})});
  parent.run('stage-client');
  const main=harness({dom:true,search:'?actor=main'}),pet=harness({dom:true,search:'?actor=pet'});
  main.scope.parent=pet.scope.parent=parent.scope;main.run('songroom-lipsync');pet.run('songroom-lipsync');await flush();
  assert.equal(main.scope.__songroomLipStatus.ready,true);assert.equal(pet.scope.__songroomLipStatus.ready,true);
  actors.main=sample('main',0);await parent.clock.advance(65);
  assert.equal(main.scope.__songroomLipStatus.ready,false);assert.equal(pet.scope.__songroomLipStatus.ready,true);
  main.event('pagehide');pet.event('pagehide');parent.scope.StageClient.stop();
  const standalone=harness({dom:true,search:'?actor=main',fetch:async()=>response({...actors.pet,actors})});
  standalone.run('songroom-lipsync');await flush();assert.equal(standalone.scope.__songroomLipStatus.ready,false);
  standalone.event('pagehide');
});

test('two actor frames share one 65ms mouth poll and unsubscribe when hidden',async()=>{
  const urls=[];
  const parent=harness({fetch:async url=>{urls.push(url);return response(url.endsWith('mouth.json')?
    {updated_at:parent.clock.now/1000,peak:.4,source_pid:123,session_count:1,speaker:'pet'}:{});}});
  parent.run('stage-client');
  const main=harness({dom:true,search:'?actor=main',fetch:async()=>assert.fail('shared frame must not fetch mouth')});
  const pet=harness({dom:true,search:'?actor=pet',fetch:async()=>assert.fail('shared frame must not fetch mouth')});
  main.scope.parent=pet.scope.parent=parent.scope;
  main.run('songroom-lipsync');pet.run('songroom-lipsync');await flush();
  assert.equal(parent.scope.StageClient.stats.mouthSubscribers,2);
  assert.equal(urls.filter(url=>url.endsWith('mouth.json')).length,1);
  assert.equal(main.scope.__songroomLipStatus.playing,false);assert.equal(main.scope.__songroomLipStatus.ready,false);
  assert.equal(pet.scope.__songroomLipStatus.ready,true);assert.equal(pet.scope.__songroomLipStatus.source,'shared');
  await parent.clock.advance(65);assert.equal(parent.scope.StageClient.stats.mouthRequests,2);
  main.event('pagehide');assert.equal(parent.scope.StageClient.stats.mouthSubscribers,1);
  pet.event('pagehide');assert.equal(parent.scope.StageClient.stats.mouthSubscribers,0);
  const before=parent.scope.StageClient.stats.mouthRequests;await parent.clock.advance(500);
  assert.equal(parent.scope.StageClient.stats.mouthRequests,before);
  assert.equal(main.scope.__songroomLipSync,0);assert.equal(pet.scope.__songroomLipSync,0);
  parent.scope.StageClient.stop();
});

test('old stage service 404 selects sticky renderer-file fallback without repeated double requests',async()=>{
  const urls=[];
  const h=harness({fetch:async url=>{
    urls.push(url);
    if(url==='http://127.0.0.1:5500/out/songroom/mouth.json')return response({},404);
    return response(url.includes('mouth.json')?{updated_at:h.clock.now/1000,source_pid:1,session_count:1,peak:0}:{});
  }});h.run('stage-client');h.scope.StageClient.subscribeMouth(()=>{});await flush();await h.clock.advance(195);
  assert.equal(urls.filter(url=>url==='http://127.0.0.1:5500/out/songroom/mouth.json').length,1);
  assert.equal(urls.filter(url=>url==='http://127.0.0.1:12345/out/songroom/mouth.json').length,4);
  assert.equal(h.scope.StageClient.stats.mouthSource,'legacy');h.scope.StageClient.stop();
});

test('standalone mouth polling retains safe fallback and lifecycle stop',async()=>{
  const urls=[];
  const h=harness({dom:true,search:'?actor=main',fetch:async url=>{
    urls.push(url);return response({updated_at:h.clock.now/1000,peak:.3,source_pid:2,session_count:1,speaker:'main'},url.startsWith('http:')?404:200);
  }});h.run('songroom-lipsync');await flush();await h.clock.advance(65);
  assert.equal(urls.filter(url=>url.startsWith('http:')).length,1);
  assert.equal(h.scope.__songroomLipStatus.ready,true);assert.equal(h.scope.__songroomLipStatus.source,'local');
  h.event('pagehide');const count=urls.length;await h.clock.advance(1000);assert.equal(urls.length,count);
  assert.equal(h.scope.__songroomLipStatus.playing,false);
});

test('explicit render rate is forwarded while low-cost actor defaults remain intact',async()=>{
  for(const query of ['', '?render_fps=24','?render_fps=999']) {
    const h=harness({dom:true,search:query});h.run('stage-layout');await flush();
    for(const id of ['main-frame','corner-pet']) {
      const url=new URL(h.nodes.get(id).getAttribute('src'));
      assert.equal(url.searchParams.get('render_fps'),query==='?render_fps=24'?'24':null);
    }
    h.event('pagehide');
  }
});
