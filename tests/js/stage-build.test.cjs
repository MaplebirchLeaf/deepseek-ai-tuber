/* Keep the shipped browser script reproducible and its open-key fallbacks compatible. */
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');
const installed = path.join(os.homedir(), '.bun', 'bin', 'bun');
const bun = process.env.BUN_BIN || (fs.existsSync(installed) ? installed : 'bun');

test('the shipped stage script matches its TypeScript source without writing it', () => {
  const artifact = 'Live2D/js/stage-performance.js';
  const before = fs.statSync(artifact);
  const output = execFileSync(bun, ['tools/build_stage.mjs', '--check'], {encoding:'utf8'});
  assert.match(output, /up to date/);
  assert.equal(fs.statSync(artifact).mtimeMs, before.mtimeMs);
});

test('check rejects a stale artifact without overwriting it', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dafeiyu-stage-build-'));
  try {
    for (const dir of ['tools','src/stage','Live2D/js']) fs.mkdirSync(path.join(root, dir), {recursive:true});
    fs.copyFileSync('tools/build_stage.mjs',path.join(root,'tools/build_stage.mjs'));
    fs.cpSync('src/stage',path.join(root,'src/stage'),{recursive:true});
    execFileSync(bun, [path.join(root, 'tools/build_stage.mjs')], {encoding:'utf8'});
    for (const name of ['stage-performance','model-controls']) {
      const artifact = path.join(root, `Live2D/js/${name}.js`);
      const original = fs.readFileSync(artifact, 'utf8');
      fs.writeFileSync(artifact, '/* stale output */\n');
      assert.throws(() => execFileSync(bun, [path.join(root, 'tools/build_stage.mjs'),'--check'],
        {encoding:'utf8',stdio:'pipe'}), error => error.status === 1 && error.stderr.includes(`${name}.js is stale`));
      assert.equal(fs.readFileSync(artifact, 'utf8'), '/* stale output */\n');
      fs.writeFileSync(artifact, original);
    }
  } finally {
    fs.rmSync(root, {recursive:true,force:true});
  }
});

test('typed tables retain unknown-key fallbacks and local port validation', () => {
  const source = fs.readFileSync('Live2D/js/stage-performance.js', 'utf8');
  for (const [query, port] of [['',5500],['?stage_port=0',5500],['?stage_port=65536',5500],
                              ['?stage_port=not-a-port',5500],['?stage_port=5501',5501]]) {
    const scope = {window:{location:{search:query}}, URLSearchParams};
    vm.runInNewContext(source, scope);
    const api = scope.window.StagePerformance;
    assert.equal(api.preset('unknown-model', 'happy'), null);
    assert.equal(api.preset('DSWhale', 'unknown-mood'), null);
    assert.equal(Object.keys(api.gesture('unknown-gesture', 0)).length, 0);
    assert.equal(api.api, `http://127.0.0.1:${port}`);
  }
});
