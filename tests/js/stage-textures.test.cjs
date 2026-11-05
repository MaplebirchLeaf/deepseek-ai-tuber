const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

function policy(search='?view=stage&actor=main') {
  const draws=[];
  const scope={window:{location:{search}},URLSearchParams,document:{createElement:()=>({width:0,height:0,
    getContext:()=>({drawImage:(...args)=>draws.push(args),imageSmoothingEnabled:false,imageSmoothingQuality:'low'})})}};
  vm.runInNewContext(fs.readFileSync('Live2D/js/stage-textures.js','utf8'),scope);
  return {policy:scope.window.StageTexturePolicy,draws};
}

test('embedded stage bounds entire atlases without cropping or changing their aspect ratio',()=>{
  const {policy:p,draws}=policy();
  for(const [width,height,expected] of [[4096,8192,[1024,2048]],[8192,8192,[2048,2048]],
    [2048,2048,[2048,2048]],[1024,1024,[1024,1024]]]) {
    const image={width,height},source=p.prepare(image,8192);
    assert.deepEqual([source.width,source.height],expected);
    assert.equal(width/height,source.width/source.height);
    assert.ok(source.width<=width && source.height<=height);
  }
  assert.equal(draws.length,2);
  assert.equal(p.stats.textures,4);
  assert.ok(p.stats.uploadedBytes<p.stats.originalBytes);
});

test('original standalone quality is preserved and explicit original disables stage optimization',()=>{
  for(const search of ['', '?actor=main', '?view=stage&texture_limit=original']) {
    const {policy:p}=policy(search);assert.equal(p.enabled,false);
    const image={width:8192,height:4096};assert.equal(p.prepare(image,8192),image);
  }
  assert.equal(policy('?view=stage&texture_limit=4096').policy.limit,4096);
  for(const value of ['999999','512','bad']) assert.equal(policy('?view=stage&texture_limit='+value).policy.limit,2048);
});

test('hardware texture limit is respected and temporary decoded sources are released',()=>{
  const {policy:p}=policy();
  const image={width:8192,height:4096,onload:()=>{},src:'local-atlas.png',removeAttribute(name){delete this[name];}};
  const source=p.prepare(image,1024);
  assert.deepEqual([source.width,source.height],[1024,512]);
  p.release(image,source);
  assert.equal(source.width,0);assert.equal(source.height,0);
  assert.equal(image.onload,null);assert.equal(image.src,undefined);
  assert.equal(p.stats.retainedDecodedImages,0);
});

test('bundled texture cache preserves asynchronous completion and holds no decoded image in stage mode',async()=>{
  const bundle=fs.readFileSync('Live2D/js/bundle.songroom-lipsync.js','utf8');
  const start=bundle.lastIndexOf('    var r = i(1).Live2DCubismFramework.csmVector,');
  const body=bundle.slice(start,bundle.indexOf('\n}]);',start));
  const images=[],textures=[],queued=[],gl={TEXTURE_2D:1,TEXTURE_MIN_FILTER:2,LINEAR_MIPMAP_LINEAR:3,
    TEXTURE_MAG_FILTER:4,LINEAR:5,UNPACK_PREMULTIPLY_ALPHA_WEBGL:6,RGBA:7,UNSIGNED_BYTE:8,MAX_TEXTURE_SIZE:9,
    createTexture:()=>({}),bindTexture(){},texParameteri(){},pixelStorei(){},generateMipmap(){},
    getParameter:()=>8192,texImage2D(...args){textures.push(args.at(-1));}};
  class Vector {constructor(){this.items=[];}begin(){let index=0;return {notEqual:()=>index<this.items.length,
    preIncrement:()=>index++,ptr:()=>this.items[index]};}end(){}pushBack(v){this.items.push(v);}}
  class Image {constructor(){this.width=4096;this.height=8192;images.push(this);}}
  const {policy:p}=policy();
  const scope={e:{},i:id=>id===1?{Live2DCubismFramework:{csmVector:Vector}}:{gl},
    window:{StageTexturePolicy:p},Image,queueMicrotask:fn=>queued.push(fn)};
  vm.runInNewContext(body,scope);
  const manager=new scope.e.LAppTextureManager();let calls=0;
  manager.createTextureFromPngFile('local.png',true,()=>calls++);
  images[0].onload();assert.equal(calls,1);
  assert.equal(manager._textures.items[0].img,null);
  assert.deepEqual([manager._textures.items[0].width,manager._textures.items[0].height],[1024,2048]);
  manager.createTextureFromPngFile('local.png',true,()=>calls++);
  assert.equal(images.length,1);assert.equal(calls,1);
  assert.equal(queued.length,1);queued.shift()();assert.equal(calls,2);
  assert.equal(textures.length,1);
});
