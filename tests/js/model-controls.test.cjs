/* Exercise the shipped controller, not a copied implementation. No browser packages. */
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const assets = process.env.DFY_STAGE_TEST_ASSETS || 'Live2D/js';

async function harness(modelName='DSWhale', actor='pet', shared=false, options={}) {
  let now=100000, sequence=0;
  let state={id:0,at:now/1000,effect_at:now/1000,effect_seq:0};
  const timers=[], outputs=[], calls=[], callbacks=[];
  const expression=(name,slot,id,value=1,extra={})=>({name,slot,parameters:[id],
    values:[{Id:id,Value:value,Blend:'Add'}],fadeIn:.25,fadeOut:.25,...extra});
  const motion=(name,group,parameters=['arm'],extra={})=>({name,group,index:0,
    parameters,duration:1,requires:[],...extra});
  const catalog={expressions:[
    expression('脸红','cheek',modelName==='DSWhale'?'ParamCheek76':'key7'), expression('开心兴奋','mood','mood'),
    expression('悲伤','mood','mood',2), expression('问号','mood','mood',3), expression('蛋包饭','lhand','rice'),
    expression('画笔','lhand','rice',2), expression('猫猫贴纸','sticker','sticker'),
    expression('喵喵手','rhand','arm',1,{pairs:{sticker:'猫猫'}}),
    expression('桌面粉魔爪','claw','claw'),
    expression('魔爪换色','claw','clawColor',1,{layer:true,requires:['桌面粉魔爪']}),
    expression('冒爱心','heart','heart'),expression('星星眼','eyes','star'),expression('情绪花花','flower','flower'),
    expression('双手比耶','rhand','phone7',1,{breaks:['猫猫']}),
    expression('爱心眼','eyes',modelName==='DSWhale'?'heartEye':'key4'),
    expression('兔牙','teeth','key9'),expression('＞＜','eyes','key5'),
  ],motions:[motion('默认手切举手','Actions'),motion('掏出手机','OpenCase',['phone']),
    motion('自拍','Selfie',['phone5'],{requires:['掏出手机']}),
    motion('挤番茄酱','Ketchup',['arm'],{requires:['蛋包饭']}),motion('待机','Idle'),
    motion('吹泡泡糖','Bubble'),motion('鲸鱼喷水','SprayWater')],aliases:{猫猫:'猫猫贴纸'}};
  const location={search:`?actor=${actor}`};
  const window={model_name:modelName,location};
  const subscriptions=new Set(),events=new Map(),fetches=[];
  window.addEventListener=(name,fn)=>{if(!events.has(name))events.set(name,[]);events.get(name).push(fn);};
  if(shared)window.parent={__stageReactionsEnabled:true,StageClient:{subscribe(fn){
    subscriptions.add(fn);fn({state,interactions:[],connected:true});return()=>subscriptions.delete(fn);
  }}};
  const scope={window,location,URLSearchParams,AbortSignal:{timeout:()=>({})},
    Date:class extends Date {static now(){return now;}},
    document:{createElement:()=>({style:{},dataset:{},textContent:''}),
      body:{appendChild:element=>outputs.push(element)}},
    setTimeout:fn=>{timers.push(fn);return timers.length;},clearTimeout:()=>{},
    fetch:async url=>{fetches.push(url);return {ok:true,json:async()=>url.startsWith('./')?(options.profile ?? {LocalControls:catalog}):state};}};
  vm.runInNewContext(fs.readFileSync(`${assets}/stage-performance.js`,'utf8'),scope);
  vm.runInNewContext(fs.readFileSync(`${assets}/model-controls.js`,'utf8'),scope);
  await new Promise(resolve=>setImmediate(resolve));
  const ids=['key7','key4','key5','key9','ParamCheek76','mood','rice','sticker','arm','phone','phone5','phone7','heart','star','flower','heartEye','claw','clawColor','ParamAngleX','ParamAngleY',
    'ParamAngleZ','ParamBodyAngleX','ParamBodyAngleZ','ParamEyeBallX','ParamEyeBallY','ParamBrowLY','ParamBrowRY','ParamMouthOpenY'];
  const values=ids.map(()=>0), baseline=values.slice();
  const core={parameters:{ids,defaultValues:ids.map(()=>0)}};
  const indexOf=id=>ids.indexOf(id);
  const checkIndex=index=>assert.ok(Number.isInteger(index)&&index>=0&&index<ids.length,`known native parameter index required: ${index}`);
  const set=(index,value,weight=1)=>{checkIndex(index);values[index]=values[index]*(1-weight)+value*weight;};
  const rejectStringIds=id=>assert.fail(`This bundled Cubism expects an Id handle, not bare string: ${id}`);
  // Cubism returns the same cached motion object for manual and automatic Idle.
  const clips=new Map(catalog.motions.map(entry=>{
    let loop=entry.group==='Idle',loopFadeIn=true;
    return [`${entry.group}_${entry.index}`,{
      isLoop:()=>loop,isLoopFadeIn:()=>loopFadeIn,
      setIsLoop:value=>{loop=value;},setIsLoopFadeIn:value=>{loopFadeIn=value;},
    }];
  }));
  for(const name of options.missingClips || []) clips.delete(name);
  const model={_model:{getModel:()=>core,
    setParameterValueById:rejectStringIds,
    setParameterValueByIndex:set,
    getParameterValueByIndex:index=>values[index],
    addParameterValueById:rejectStringIds,
    multiplyParameterValueById:rejectStringIds,
    addParameterValueByIndex:(index,value,weight=1)=>{checkIndex(index);values[index]+=value*weight;},
    multiplyParameterValueByIndex:(index,value,weight=1)=>{checkIndex(index);values[index]*=1+(value-1)*weight;},
    saveParameters:()=>values.forEach((value,index)=>{baseline[index]=value;})},
    _motionManager:{stopAllMotions:()=>calls.push(['stop'])},
    _expressionManager:{stopAllMotions:()=>{}},
    _motions:{getValue:key=>clips.get(key)||null},
    startMotion:(group,index,priority,callback)=>{calls.push(['start',group,index]);callbacks.push(callback);set(indexOf('arm'),.8);}};
  const controls=window.Live2DModelControls;
  function frame(ms=0) {
    now+=ms;
    baseline.forEach((value,index)=>{values[index]=value;});
    controls.beforeUpdate(model);
    // The bundle saves native motion parameters before applying expression overlays.
    model._model.saveParameters();
    controls.update(model);
  }
  async function poll(changes) {
    state={...state,...changes};
    if(shared) {for(const fn of subscriptions)fn({state,interactions:state.interactions || [],connected:true});return;}
    assert.ok(timers.length,'controller schedules its next state poll');
    await timers.shift()();
  }
  return {window,calls,frame,poll,output:outputs[0],fetches,subscriptions,
    lifecycle:type=>{for(const fn of events.get(type)||[])fn();},
    clipFlags:key=>({loop:clips.get(key).isLoop(),loopFadeIn:clips.get(key).isLoopFadeIn()}),
    value:id=>values[ids.indexOf(id)], expressions:()=>JSON.parse(outputs[0].dataset.expressions),
    command:async(effect,target=actor,expires=now+1500)=>poll({effect,effect_actor:target,effect_at:now/1000,
      effect_expires_at_ms:effect==='talent:cancel'?undefined:expires,effect_seq:++sequence}),
    reply:async(text,speaker=actor)=>poll({id:sequence+1,at:now/1000,text,speaker}),
    complete:()=>{const callback=callbacks.shift();assert.ok(callback,'there is an active clip');callback();}};
}

test('a model manifest without its control catalog reports the error without polling state',async()=>{
  const h=await harness('DSWhale','pet',false,{profile:{}});
  assert.equal(h.output.textContent,'请重启画面服务加载控制目录');
  assert.deepEqual(h.fetches,['./live2d-model/DSWhale/DSWhale.model3.json']);
  assert.doesNotThrow(()=>h.frame());
  assert.equal(h.calls.length,0);
  assert.equal(h.output.dataset.ready,undefined);
});

test('commands route to their actor, including explicit both and rejecting stale commands',async()=>{
  const h=await harness();
  await h.command('live2d:expression:脸红','main');h.frame(300);
  assert.deepEqual(h.expressions(),[]);
  await h.command('live2d:expression:脸红','both');h.frame();h.frame(300);
  assert.equal(h.value('ParamCheek76'),1);
  await h.poll({effect:'live2d:expression:悲伤',effect_actor:'pet',effect_seq:90,effect_at:1});h.frame();
  assert.deepEqual(h.expressions(),['脸红']);
});

test('different expression slots combine, same slot replaces and clear preserves its peers',async()=>{
  const h=await harness();
  await h.command('live2d:expression:脸红');h.frame();h.frame(300);
  await h.command('live2d:expression:开心兴奋');h.frame();h.frame(300);
  assert.equal(h.value('ParamCheek76'),1);assert.equal(h.value('mood'),1);
  await h.command('live2d:expression:悲伤');h.frame();h.frame(300);
  assert.deepEqual(h.expressions().sort(),['悲伤','脸红'].sort());
  assert.equal(h.value('mood'),2);
  await h.command('live2d:clear:悲伤');h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),['脸红']);assert.equal(h.value('mood'),0);
  await h.command('live2d:reset');h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),[]);assert.equal(h.value('ParamCheek76'),0);
});

test('native indexed parameters visibly change for both expressions and thinking poses',async()=>{
  for(const [modelName,actor,faceId] of [['DeepSeekChan','main','key7'],['DSWhale','pet','ParamCheek76']]) {
    const h=await harness(modelName,actor);
    await h.command('live2d:expression:脸红');h.frame();h.frame(300);
    assert.equal(h.value(faceId),1,`${modelName}: named expression must change the native model`);
    await h.poll({thinking:true,thinking_actor:actor});h.frame();
    assert.ok(Math.abs(h.value('ParamAngleZ'))>5,`${modelName}: thinking tilt reaches the native model`);
    assert.ok(h.value('ParamBrowLY')>0&&h.value('ParamBrowRY')>0,`${modelName}: both native eyebrows move`);
    h.window.__songroomLipStatus={ready:true,playing:true,speaker:actor};
    h.window.__songroomLipSync=.7;h.frame();
    assert.equal(h.value('ParamMouthOpenY'),.7,`${modelName}: playback mouth amplitude reaches the native model`);
  }
});

test('declared pair labels resolve to actual expression names',async()=>{
  const h=await harness();
  await h.command('live2d:expression:喵喵手');h.frame();h.frame(300);
  assert.ok(h.expressions().includes('猫猫贴纸'));
  assert.equal(h.value('sticker'),1);
});

test('selfie uses its native groups in preparation order and restores on completion',async()=>{
  const h=await harness();
  await h.command('live2d:motion:自拍');h.frame();
  assert.deepEqual(h.calls.filter(call=>call[0]==='start'),[['start','OpenCase',0]]);
  h.complete();h.frame();
  assert.deepEqual(h.calls.filter(call=>call[0]==='start'),[['start','OpenCase',0],['start','Selfie',0]]);
  h.complete();h.frame();h.frame();
  assert.match(h.output.dataset.phase,/完成/);assert.equal(h.value('arm'),0);
});

test('automatic selfie keeps native preparation and restores without manual takeover',async()=>{
  const h=await harness();
  await h.command('talent:selfie');h.frame();
  assert.deepEqual(h.calls.filter(c=>c[0]==='start'),[['start','OpenCase',0]]);
  h.complete();h.frame();h.complete();h.frame();
  await h.reply('欢迎回来！');h.frame();h.frame(300);
  assert.ok(h.expressions().includes('开心兴奋'),'talent does not reserve fifteen seconds of manual control');
});

test('automatic talent is bounded, role scoped and respects manual takeover',async()=>{
  const h=await harness();
  await h.command('talent:bubble');h.frame();h.complete();h.frame();
  await h.command('talent:bubble');h.frame();
  assert.equal(h.calls.filter(c=>c[0]==='start').length,1,'fresh sequence cannot spam the talent');
  h.frame(8100);await h.command('talent:spray');h.frame();
  assert.equal(h.calls.filter(c=>c[0]==='start').length,2);
  const manual=await harness();
  await manual.command('live2d:expression:脸红');manual.frame();
  await manual.command('talent:selfie');manual.frame();
  assert.equal(manual.calls.filter(c=>c[0]==='start').length,0);
  const main=await harness('DeepSeekChan','main');
  await main.command('talent:selfie');main.frame();
  assert.equal(main.calls.filter(c=>c[0]==='start').length,0);
});

test('gift and cancellation interrupt automatic talent but preserve manual motion',async()=>{
  for(const effect of ['gift:gesture:nod','talent:cancel']) {
    const h=await harness();await h.command('talent:selfie');h.frame();
    await h.command(effect);h.frame();h.frame();
    assert.equal(h.value('arm'),0);
    assert.equal(h.calls.filter(c=>c[0]==='start').length,1,'cancelled preparation cannot advance');
    if(effect.startsWith('gift:')) assert.ok(h.expressions().includes('脸红'));
  }
  const manual=await harness();await manual.command('live2d:motion:自拍');manual.frame();
  await manual.command('talent:cancel');manual.frame();manual.complete();manual.frame();
  assert.equal(manual.calls.filter(c=>c[0]==='start').length,2);
});

test('disabled or queued-cancelled talent never reaches a native clip',async()=>{
  for(const cancelled of [false,true]) {
    const h=await harness();await h.command('talent:selfie');
    if(cancelled) await h.command('talent:cancel');
    else h.window.__stageReactionsEnabled=false;
    h.frame();
    assert.equal(h.calls.filter(c=>c[0]==='start').length,0);
  }
});

test('gift happiness is brief and does not seize manual expressions',async()=>{
  const h=await harness();await h.command('gift:gesture:tilt');h.frame();h.frame(300);
  assert.ok(h.expressions().includes('开心兴奋'));
  h.frame(1900);h.frame(300);assert.deepEqual(h.expressions(),[]);
  await h.command('live2d:expression:脸红');h.frame();h.frame(300);
  await h.command('gift:gesture:nod');h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),['脸红']);
});

test('gift gestures choose existing role-specific expression combinations',async()=>{
  const choices={
    DSWhale:{nod:['脸红','冒爱心'],look:['星星眼','情绪花花'],tilt:['开心兴奋'],bounce:['星星眼','情绪花花','双手比耶']},
    DeepSeekChan:{nod:['脸红'],look:['爱心眼'],tilt:['兔牙'],bounce:['＞＜']},
  };
  for(const [modelName,reactions] of Object.entries(choices)) for(const [gesture,names] of Object.entries(reactions)) {
    const h=await harness(modelName,modelName==='DSWhale'?'pet':'main');
    await h.command(`gift:gesture:${gesture}`);h.frame();h.frame(300);
    assert.deepEqual(h.expressions().sort(),names.slice().sort(),`${modelName}: ${gesture}`);
    if(modelName==='DeepSeekChan' && gesture==='bounce') {
      assert.deepEqual(h.calls.filter(c=>c[0]==='start'),[['start','Actions',0]]);
      h.complete();h.frame();assert.deepEqual(h.expressions(),['＞＜']);
    }
  }
});

test('temporary gift restores displaced props and a new gift owns its own expiry',async()=>{
  const h=await harness();await h.command('live2d:expression:猫猫贴纸');h.frame();h.frame(16000);
  await h.command('gift:gesture:bounce');h.frame();h.frame(300);
  assert.ok(!h.expressions().includes('猫猫贴纸'));
  await h.command('gift:gesture:nod');h.frame();h.frame(1500);
  assert.deepEqual(h.expressions().sort(),['猫猫贴纸','脸红','冒爱心'].sort(),'old expiry cannot erase the newer gift or its original prop');
  h.frame(400);
  assert.deepEqual(h.expressions(),['猫猫贴纸']);assert.equal(h.value('phone7'),0);
});

test('manual override and cancellation retire gift snapshots without later rollback',async()=>{
  const h=await harness('DeepSeekChan','main');
  await h.command('gift:gesture:bounce');h.frame();
  await h.command('live2d:expression:脸红');h.frame();h.frame(2200);h.complete();h.frame();
  assert.deepEqual(h.expressions(),['脸红']);assert.equal(h.value('arm'),0);
  const cancelled=await harness();await cancelled.command('live2d:expression:猫猫贴纸');cancelled.frame();cancelled.frame(16000);
  await cancelled.command('gift:gesture:bounce');cancelled.frame();
  await cancelled.command('talent:cancel');cancelled.frame();cancelled.frame(2200);
  assert.deepEqual(cancelled.expressions(),['猫猫贴纸']);
});

test('manual reset and clear retire the gift snapshot permanently',async()=>{
  for(const command of ['live2d:reset','live2d:clear:猫猫贴纸']) {
    const h=await harness();await h.command('live2d:expression:猫猫贴纸');h.frame();h.frame(16000);
    await h.command('gift:gesture:bounce');h.frame();
    await h.command(command);h.frame();h.frame(2200);
    assert.deepEqual(h.expressions(),[],command);
    assert.equal(h.value('sticker'),0);assert.equal(h.value('phone7'),0);
  }
});

test('main celebration skips a missing native clip while keeping its brief expression',async()=>{
  const h=await harness('DeepSeekChan','main',false,{missingClips:['Actions_0']});
  await h.command('gift:gesture:bounce');h.frame();h.frame(300);
  assert.equal(h.calls.filter(c=>c[0]==='start').length,0);assert.deepEqual(h.expressions(),['＞＜']);
  h.frame(1800);assert.deepEqual(h.expressions(),[]);
});

test('gift snapshot keeps layered props and never revives an expired mood',async()=>{
  const h=await harness();await h.command('live2d:expression:魔爪换色');h.frame();h.frame(16000);
  await h.command('gift:gesture:bounce');h.frame();h.frame(1900);
  assert.deepEqual(h.expressions().sort(),['桌面粉魔爪','魔爪换色'].sort());
  const expired=await harness('DeepSeekChan','main');await expired.reply('谢谢你');expired.frame();expired.frame(3000);
  await expired.command('gift:gesture:nod');expired.frame();expired.frame(1800);
  assert.deepEqual(expired.expressions(),[],'the prior short mood expired during the gift');
});

test('gift feedback survives ordinary replies and discards stale replacement before cancellation',async()=>{
  const h=await harness();await h.command('gift:gesture:look');h.frame();h.frame(300);
  await h.reply('欢迎');h.frame();assert.deepEqual(h.expressions().sort(),['星星眼','情绪花花'].sort());
  await h.command('gift:gesture:bounce');h.frame(1600);
  assert.deepEqual(h.expressions(),[],'an expired pending reaction cannot extend the older gift');
  assert.equal(h.value('phone7'),0);
});

test('disabling gift reactions restores original props and stops its native hand clip',async()=>{
  const h=await harness('DeepSeekChan','main');await h.command('live2d:expression:猫猫贴纸');h.frame();h.frame(16000);
  await h.command('gift:gesture:bounce');h.frame();h.window.__stageReactionsEnabled=false;h.frame();h.frame();
  assert.deepEqual(h.expressions(),['猫猫贴纸']);assert.equal(h.value('arm'),0);
  h.complete();h.frame(2200);assert.deepEqual(h.expressions(),['猫猫贴纸']);
});

test('legacy speech gift without expiry remains fresh-only and its combo is bounded',async()=>{
  const h=await harness();await h.command('gift:gesture:nod','pet',null);h.frame();h.frame(300);
  assert.deepEqual(h.expressions().sort(),['脸红','冒爱心'].sort());
  h.frame(1800);assert.deepEqual(h.expressions(),[]);
  await h.poll({effect:'gift:gesture:bounce',effect_actor:'pet',effect_seq:2,effect_at:80,effect_expires_at_ms:undefined});h.frame();
  assert.deepEqual(h.expressions(),[],'old legacy gifts still fail the existing 12-second freshness guard');
});

test('expired or unbounded talent cannot start, including after a render stall',async()=>{
  const h=await harness();
  for(const expires of [99999, 200000, 0]) {
    await h.command('talent:selfie','pet',expires);h.frame();
    assert.equal(h.calls.filter(c=>c[0]==='start').length,0);
  }
  await h.command('talent:bubble');h.frame(1600);
  assert.equal(h.calls.filter(c=>c[0]==='start').length,0,'pending automatic command also expires before apply');
});

test('manual Idle restores its shared cached loop flags after completion and interruption',async()=>{
  const completed=await harness();
  assert.deepEqual(completed.clipFlags('Idle_0'),{loop:true,loopFadeIn:true});
  await completed.command('live2d:motion:待机');completed.frame();
  assert.deepEqual(completed.clipFlags('Idle_0'),{loop:false,loopFadeIn:false});
  completed.complete();completed.frame();
  assert.deepEqual(completed.clipFlags('Idle_0'),{loop:true,loopFadeIn:true});
  const interrupted=await harness();
  await interrupted.command('live2d:motion:待机');interrupted.frame();
  assert.deepEqual(interrupted.clipFlags('Idle_0'),{loop:false,loopFadeIn:false});
  await interrupted.command('live2d:reset');interrupted.frame();
  assert.deepEqual(interrupted.clipFlags('Idle_0'),{loop:true,loopFadeIn:true});
});

test('temporary motion requirements restore the expression that occupied its slot',async()=>{
  const h=await harness();
  await h.command('live2d:expression:画笔');h.frame();h.frame(300);
  await h.command('live2d:motion:挤番茄酱');h.frame();h.frame(300);
  assert.ok(h.expressions().includes('蛋包饭'));
  h.complete();h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),['画笔']);assert.equal(h.value('rice'),2);
});

test('unknown expression and performance are visibly rejected',async()=>{
  const h=await harness();
  await h.command('live2d:expression:不存在');h.frame();
  assert.match(h.output.dataset.phase,/失败/);
  await h.command('live2d:performance:不存在');h.frame();
  assert.match(h.output.dataset.phase,/失败/);
  await h.command('live2d:motion:不存在');h.frame();
  assert.match(h.output.dataset.phase,/失败/);
});

test('manual expression survives automatic replies until operator returns control',async()=>{
  const h=await harness();
  await h.command('live2d:expression:脸红');h.frame();h.frame(300);
  await h.reply('太好了，开心！');h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),['脸红']);
  await h.command('live2d:reset');h.frame();
  await h.reply('欢迎来到这里！');h.frame();h.frame(300);
  assert.ok(h.expressions().includes('开心兴奋'));
});

test('disabling reactions discards queued automatic performances and stops active automatic motion',async()=>{
  const queued=await harness('DeepSeekChan','main');
  await queued.reply('欢迎来到这里！');
  queued.window.__stageReactionsEnabled=false;queued.frame();queued.frame(300);
  assert.equal(queued.calls.filter(call=>call[0]==='start').length,0);
  assert.deepEqual(queued.expressions(),[]);
  const active=await harness('DeepSeekChan','main');
  await active.reply('欢迎来到这里！');active.frame();
  assert.equal(active.calls.filter(call=>call[0]==='start').length,1);
  active.window.__stageReactionsEnabled=false;active.frame();active.frame(300);
  assert.deepEqual(active.expressions(),[]);assert.equal(active.value('arm'),0);
});

test('expired overlay gesture does not suppress the next automatic nod',async()=>{
  const expected=await harness();
  const actual=await harness();
  actual.window.__songroomGesture={name:'nod',at:1000};
  await expected.reply('普通回复');await actual.reply('普通回复');
  expected.frame(400);actual.frame(400);
  assert.equal(actual.value('ParamAngleY'),expected.value('ParamAngleY'));
  assert.equal(actual.window.__songroomGesture,null);
});

test('white claw layers over its base and clearing the base removes both',async()=>{
  const h=await harness();
  await h.command('live2d:expression:魔爪换色');h.frame();h.frame(300);
  assert.deepEqual(h.expressions().sort(),['桌面粉魔爪','魔爪换色'].sort());
  assert.equal(h.value('claw'),1);assert.equal(h.value('clawColor'),1);
  await h.command('live2d:clear:桌面粉魔爪');h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),[]);
  assert.equal(h.value('claw'),0);assert.equal(h.value('clawColor'),0);
});

test('selecting the pink base explicitly replaces its white recolor layer',async()=>{
  const h=await harness();
  await h.command('live2d:expression:魔爪换色');h.frame();h.frame(300);
  await h.command('live2d:expression:桌面粉魔爪');h.frame();h.frame(300);
  assert.deepEqual(h.expressions(),['桌面粉魔爪']);
  assert.equal(h.value('claw'),1);assert.equal(h.value('clawColor'),0);
});

test('completed motion does not revive an already expired temporary expression',async()=>{
  const h=await harness('DeepSeekChan','main');
  await h.command('live2d:performance:welcome');h.frame();h.frame(5000);
  assert.deepEqual(h.expressions(),[]);
});

test('embedded controls subscribe to the shared stage without their own state fetch and stop on pagehide',async()=>{
  const h=await harness('DSWhale','pet',true);
  assert.equal(h.fetches.length,1);assert.equal(h.subscriptions.size,1);
  await h.command('live2d:expression:脸红');h.frame();h.frame(300);assert.equal(h.value('ParamCheek76'),1);
  h.lifecycle('pagehide');assert.equal(h.subscriptions.size,0);
  await h.command('live2d:expression:悲伤');h.frame();assert.deepEqual(h.expressions(),['脸红']);
  h.lifecycle('pageshow');assert.equal(h.subscriptions.size,1);h.frame();assert.deepEqual(h.expressions(),['脸红']);
  await h.command('live2d:expression:悲伤');h.frame();h.frame(300);assert.equal(h.value('mood'),2);
  assert.equal(h.fetches.length,1);
});

test('embedded automatic feedback obeys the parent off switch and does not replay a disabled reply',async()=>{
  const h=await harness('DSWhale','pet',true);
  h.window.parent.__stageReactionsEnabled=false;
  await h.reply('太好了，哈哈！');h.frame();assert.deepEqual(h.expressions(),[]);
  h.window.parent.__stageReactionsEnabled=true;
  await h.poll({});h.frame();assert.deepEqual(h.expressions(),[]);
});

test('gift overlay gesture yields to operator takeover and resumes after reset',async()=>{
  const h=await harness();
  await h.command('live2d:expression:脸红');h.frame();
  h.window.__songroomGesture={name:'bounce',at:Date.now(),automatic:true};
  h.frame();assert.equal(h.window.__songroomGesture,null);
  assert.deepEqual(h.expressions(),['脸红']);
  await h.command('live2d:reset');h.frame();
  h.window.__songroomGesture={name:'bounce',at:Date.now(),automatic:true};
  h.frame();assert.equal(h.window.__songroomGesture.name,'bounce');
});

test('legacy interactions without public provenance cannot trigger audience gift reactions',async()=>{
  for (const shared of [false,true]) {
    const h=await harness('DSWhale','pet',shared);
    await h.poll({interactions:[{id:1,at:100,kind:'gift',username:'后台输入',text:'模拟礼物'}]});
    h.frame();h.frame(300);
    assert.deepEqual(h.expressions(),[]);
    assert.equal(h.calls.filter(call=>call[0]==='start').length,0);
    await h.reply('谢谢你来陪我聊天。');h.frame();h.frame(300);
    assert.ok(h.expressions().includes('开心兴奋'),'published reply still drives emotion');
  }
});

test('a failed attempt tilts the speaking character instead of celebrating',async()=>{
  const h=await harness();
  await h.reply('还没成功，先换个办法。');h.frame();h.frame(300);
  assert.ok(h.expressions().includes('问号'));
  assert.ok(!h.expressions().includes('开心兴奋'));
});
