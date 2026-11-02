/* Build the management interface using the existing Bun toolchain. */
import {resolve} from 'node:path';

const root = resolve(import.meta.dir, '..');
const args = process.argv.slice(2);
if (args.some(arg => arg !== '--check') || args.length > 1) {
  console.error('Usage: bun tools/build_admin.mjs [--check]');
  process.exit(2);
}
const result = await Bun.build({entrypoints: [resolve(root, 'ui/admin/src/app.ts')],
  target: 'browser', format: 'iife', minify: false});
if (!result.success) {for (const log of result.logs) console.error(log); process.exit(1);}
const artifacts = [
  {name: 'admin.js', content: '/* Generated from ui/admin/src; run bun tools/build_admin.mjs. */\n' + await result.outputs[0].text()},
  {name: 'admin.css', content: await Bun.file(resolve(root, 'ui/admin/src/admin.css')).text()},
];
for (const artifact of artifacts) {
  const path = resolve(root, 'ui/admin/assets', artifact.name);
  if (args.includes('--check')) {
    const file = Bun.file(path);
    if (!await file.exists() || await file.text() !== artifact.content) {console.error(`${artifact.name} is stale; run bun tools/build_admin.mjs.`); process.exit(1);}
  } else await Bun.write(path, artifact.content);
}
console.log(args.includes('--check') ? 'Admin assets are up to date.' : 'Built ui/admin/assets/admin.js and admin.css.');
