/* Build the original stage scripts from TypeScript, without a runtime package. */
import {resolve} from 'node:path';

const root = resolve(import.meta.dir, '..');
const args = process.argv.slice(2);
if (args.some(arg => arg !== '--check') || args.length > 1) {
  console.error('Usage: bun tools/build_stage.mjs [--check]');
  process.exit(2);
}

const artifacts=[];
for (const name of ['stage-performance','stage-client','stage-layout','stage-captions','stage-overlay','songroom-lipsync','render-budget','stage-textures','model-controls','broadcast-hud']) {
  const result=await Bun.build({entrypoints:[resolve(root, `src/stage/${name}.ts`)],
    root,target:'browser',format:'iife',minify:false});
  if (!result.success) {for (const log of result.logs) console.error(log); process.exit(1);}
  const generated=`/* Generated from src/stage/${name}.ts; run bun tools/build_stage.mjs. */\n`
    + await result.outputs[0].text();
  artifacts.push({name,output:resolve(root,`Live2D/js/${name}.js`),generated});
}

if (args.includes('--check')) {
  for (const {name,output,generated} of artifacts) {
    const file=Bun.file(output);
    if (!await file.exists() || await file.text()!==generated) {
      console.error(`${name}.js is stale; run bun tools/build_stage.mjs.`); process.exit(1);
    }
  }
  console.log('Stage scripts are up to date.');
} else {
  for (const {name,output,generated} of artifacts) {
    await Bun.write(output,generated);
    console.log(`Built Live2D/js/${name}.js (${Buffer.byteLength(generated)} bytes).`);
  }
}
