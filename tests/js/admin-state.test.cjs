const test = require('node:test');
const assert = require('node:assert/strict');
const {ConfigDraft, getPath, setPath, parseObject, formatBytes, runtimeLabel} = require('../../ui/admin/src/state.ts');

test('draft preserves unrelated providers and secret placeholders through focused edits', () => {
  const draft = new ConfigDraft();
  draft.load({revision:'old',config:{openai:{api_key:['__DAFEIYU_KEEP_SECRET__']},
    custom_vendor:{endpoint:'retained'},chatgpt:{preset:'旧人设'}}});
  draft.change(['chatgpt','preset'],'新的人设');
  assert.equal(draft.dirty,true);
  assert.equal(draft.value.custom_vendor.endpoint,'retained');
  assert.deepEqual(draft.value.openai.api_key,['__DAFEIYU_KEEP_SECRET__']);
  assert.deepEqual(draft.payload(),{revision:'old',config:draft.value});
});

test('server conflict never overwrites local unsaved character memories', () => {
  const draft = new ConfigDraft();
  draft.load({revision:'one',config:{small_character:{memory:{facts:'重要经历'}}}});
  draft.change(['small_character','memory','facts'],'仍要保留的草稿');
  assert.throws(()=>draft.load({revision:'two',config:{} }),/未保存/);
  assert.equal(getPath(draft.value,['small_character','memory','facts']),'仍要保留的草稿');
  draft.saved({revision:'two',config:draft.value});
  assert.equal(draft.dirty,false);
});

test('draft clone and path helpers do not mutate source or admit prototype paths', () => {
  const source={role:{name:'小肥鱼'}};
  const draft=new ConfigDraft();draft.load({revision:'r',config:source});
  draft.change(['role','name'],'新名');assert.equal(source.role.name,'小肥鱼');
  assert.throws(()=>setPath({},['__proto__','polluted'],true),/路径/);
  assert.throws(()=>parseObject('{"__proto__":{"polluted":true}}'),/字段/);
  assert.throws(()=>parseObject('[]'),/对象/);
});

test('data formatting distinguishes absent runtime from running and handles unknown sizes',()=>{
  assert.equal(runtimeLabel({mode:'estopped'}),'紧急停止');
  assert.equal(runtimeLabel(null),'核心未连接');
  assert.equal(formatBytes(1048576),'1.0 MiB');
  assert.equal(formatBytes(undefined),'—');
});

test('new credential stays outside the JSON draft until save and blank restores original',()=>{
  const draft=new ConfigDraft();
  draft.load({revision:'r',config:{openai:{api_key:['__DAFEIYU_KEEP_SECRET__']}}});
  draft.changeSecret(['openai','api_key'],['new-private-key']);
  assert.equal(draft.dirty,true);
  assert.ok(!JSON.stringify(draft.value).includes('new-private-key'));
  assert.deepEqual(draft.payload().config.openai.api_key,['new-private-key']);
  draft.changeSecret(['openai','api_key'],undefined);
  assert.equal(draft.dirty,false);
  assert.deepEqual(draft.payload().config.openai.api_key,['__DAFEIYU_KEEP_SECRET__']);
});
