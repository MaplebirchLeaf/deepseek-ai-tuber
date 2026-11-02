const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const scope = {window:{},URLSearchParams};
vm.runInNewContext(fs.readFileSync('Live2D/js/stage-performance.js','utf8'),scope);
const p = scope.window.StagePerformance;
test('speaking actor and listening peer differ; old audio expires', () => {
  const state = {thinking:false};
  const lip = {playing:true,speaker:'pet'};
  assert.equal(p.activity(state,lip,'pet'),'speaking');
  assert.equal(p.activity(state,lip,'main'),'listening');
  assert.equal(p.activity(state,{playing:false},'pet'),'idle');
  assert.equal(p.activity({thinking:true,thinking_actor:'pet'},lip,'pet'),'thinking');
});
test('listening looks toward the peer and thinking has a distinct pose', () => {
  const main = p.pose('listening','main',1,0);
  const pet = p.pose('listening','pet',1,0);
  assert.ok(main.eyeX > 0 && pet.eyeX < 0);
  assert.ok(p.pose('thinking','main',1,0).angleZ > main.angleZ);
  assert.notEqual(p.pose('idle','main',1,0).angleZ,p.pose('idle','pet',1,0).angleZ);
});
test('semantic presets use available assets without changing outfits', () => {
  assert.equal(p.emotion('欢迎来到这里！'),'welcome');
  assert.equal(p.emotion('这个问题我不太明白？'),'confused');
  assert.equal(p.emotion('失败了，有点难过'),'sad');
  assert.equal(p.preset('DeepSeekChan','welcome').motion,'默认手切举手');
  assert.equal(p.preset('DSWhale','happy').expression,'开心兴奋');
  assert.equal(p.preset('DSWhale','unknown'),null);
});
test('gestures return to zero instead of leaving a stuck pose', () => {
  assert.ok(p.gesture('nod',.4).angleY > 0);
  assert.equal(Object.keys(p.gesture('nod',2)).length,0);
  assert.equal(Object.keys(p.gesture('invalid',.4)).length,0);
});
