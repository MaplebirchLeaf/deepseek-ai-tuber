const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('Live2D/js/render-budget.js','utf8');
function budget(query='') {
  const scope={window:{location:{search:query}},URLSearchParams};
  vm.runInNewContext(source,scope);return scope.window.StageRenderBudget;
}

test('30 fps budget stays bounded on 60, 120 and 144 Hz displays',()=>{
  for (const refresh of [60,120,144]) {
    const b=budget();
    for (let frame=0;frame<refresh*10;frame++) b.shouldRender(frame*1000/refresh);
    assert.equal(b.stats.fps,30);
    assert.ok(b.stats.rendered>=299 && b.stats.rendered<=301,`${refresh} Hz: ${b.stats.rendered} frames`);
    assert.equal(b.stats.rendered+b.stats.skipped,refresh*10);
  }
});

test('low and high quality rates are explicit and invalid rates retain the safe default',()=>{
  for (const fps of [15,24,30,60]) assert.equal(budget(`?render_fps=${fps}`).stats.fps,fps);
  for (const value of ['','0','-1','999','NaN','29.7']) assert.equal(budget(`?render_fps=${value}`).stats.fps,30);
  assert.equal(budget('?view=stage&actor=pet').stats.fps,15);
  assert.equal(budget('?view=stage&actor=main').stats.fps,30);
  assert.equal(budget('?view=stage&actor=pet&render_fps=30').stats.fps,30);
});

test('a suspended or restarted frame clock resumes without a catch-up render burst',()=>{
  const b=budget();assert.ok(b.shouldRender(0));assert.equal(b.shouldRender(1),false);
  assert.ok(b.shouldRender(10000));assert.equal(b.shouldRender(10001),false);
  assert.ok(b.shouldRender(0));assert.equal(b.shouldRender(1),false);
  assert.ok(b.shouldRender(1000/30));
});

test('Cubism gate runs before elapsed-time and model work, retaining one RAF continuation',()=>{
  const bundle=fs.readFileSync('Live2D/js/bundle.songroom-lipsync.js','utf8');
  const start=bundle.indexOf('t.prototype.run = function ()');
  const end=bundle.indexOf('t.prototype.createShader',start);
  const run=bundle.slice(start,end);
  assert.ok(run.indexOf('StageRenderBudget.shouldRender')<run.indexOf('s.LAppPal.updateTime()'));
  assert.match(run,/requestAnimationFrame\(i\);\s*return;/);
});
