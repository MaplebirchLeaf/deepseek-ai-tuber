const {test} = require('node:test');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const candidate = path.join(os.homedir(), '.bun/bin/bun');
const bun = process.env.BUN_BIN || (fs.existsSync(candidate) ? candidate : 'bun');

const setup = `
  import assert from 'node:assert/strict';
  import {contentSafetyPage} from './ui/admin/src/views/safety.ts';
  import {ConfigDraft} from './ui/admin/src/state.ts';
  globalThis.document={createElement:tag=>({tag,children:[],attributes:{},events:{},
    append(...nodes){this.children.push(...nodes);},
    setAttribute(name,value){this.attributes[name]=value;},
    addEventListener(name,listener){this.events[name]=listener;}})};
  function find(node, tag) {return [node,...node.children.flatMap(child=>find(child,tag))].filter(node=>node.tag===tag);}
`;

test('content protection uses empty list defaults without mutating unrelated configuration',()=>{
  execFileSync(bun,['-e',setup+String.raw`
    const draft=new ConfigDraft();
    draft.load({revision:'r',config:{chatgpt:{preset:'main role'},small_character:{preset:'pet role'},custom_vendor:{mode:'retained'}}});
    const before=draft.payload();
    const page=contentSafetyPage({draft,changed(){throw new Error('render must not change a draft');}});
    const fields=find(page,'textarea');
    assert.equal(fields.length,3);
    assert.deepEqual(fields.map(field=>field.value),['','','']);
    assert.ok(fields.every(field=>field.attributes['aria-label']&&field.attributes['aria-describedby']));
    assert.equal(draft.dirty,false);
    assert.deepEqual(draft.payload(),before);
    const text=find(page,'p').map(node=>node.textContent).join(' ');
    assert.ok(text.includes('账号密钥/内部资料硬禁默认启用，不由白名单解除'));
  `],{encoding:'utf8',stdio:'pipe'});
});

test('blacklist bindings save string arrays only in content_safety and survive saved reload',()=>{
  execFileSync(bun,['-e',setup+String.raw`
    const original={chatgpt:{preset:'main role'},small_character:{preset:'pet role'},openai:{api_key:['__DAFEIYU_KEEP_SECRET__']},
      custom_vendor:{mode:'retained'},content_safety:{private_terms:['PRIVATE_TEST_TERM'],blocked_terms:['SOFT_TEST_TERM'],allowed_terms:['AI']}};
    const draft=new ConfigDraft();draft.load({revision:'r',config:original});
    let changes=0;
    const context={draft,changed(){changes++;}};
    const fields=find(contentSafetyPage(context),'textarea');
    assert.deepEqual(fields.map(field=>field.value),['PRIVATE_TEST_TERM','SOFT_TEST_TERM','AI']);
    fields[0].value='  PRIVATE_TEST_TERM  \r\n\n  EXTRA_TEST_TERM \n';fields[0].events.input();
    fields[1].value='  SOFT_TEST_TERM \n SECOND_SOFT_TERM ';fields[1].events.input();
    fields[2].value=' AI \n DeepSeek \n';fields[2].events.input();
    assert.equal(changes,3);assert.equal(draft.dirty,true);
    assert.deepEqual(draft.payload().config,{...original,content_safety:{private_terms:['PRIVATE_TEST_TERM','EXTRA_TEST_TERM'],
      blocked_terms:['SOFT_TEST_TERM','SECOND_SOFT_TERM'],allowed_terms:['AI','DeepSeek']}});
    draft.saved({revision:'saved',config:draft.payload().config});
    assert.equal(draft.dirty,false);
    const restored=find(contentSafetyPage(context),'textarea');
    assert.deepEqual(restored.map(field=>field.value),['PRIVATE_TEST_TERM\nEXTRA_TEST_TERM','SOFT_TEST_TERM\nSECOND_SOFT_TERM','AI\nDeepSeek']);
    restored[0].value=' \n\r\n ';restored[0].events.input();
    assert.deepEqual(draft.payload().config.content_safety.private_terms,[]);
  `],{encoding:'utf8',stdio:'pipe'});
});

