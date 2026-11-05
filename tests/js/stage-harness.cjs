/* Minimal deterministic browser doubles; no installed DOM package or network. */
const fs=require('node:fs');
const vm=require('node:vm');
const flush=async()=>{for(let i=0;i<8;i++) await Promise.resolve();};
function harness({search='',fetch:fetcher,dom=false,reduced=false,startAt=1800000000000}={}) {
  let now=startAt,next=0;
  const tasks=new Map(),events=new Map(),errors=[];
  const timer=(fn,ms=0)=>{const id=++next;tasks.set(id,{at:now+Number(ms),fn});return id;};
  const clear=id=>tasks.delete(id);
  const clock={get now(){return now;},async advance(ms){
    const end=now+ms;
    for(let i=0;i<20000;i++) {
      const entry=[...tasks].sort((a,b)=>a[1].at-b[1].at || a[0]-b[0])[0];
      if(!entry || entry[1].at>end) break;
      now=entry[1].at;tasks.delete(entry[0]);entry[1].fn();await flush();
    }
    now=end;await flush();
  }};
  class Element {
    constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.attrs={};this.hidden=false;
      this.offsetWidth=300;this.offsetHeight=80;this.style={setProperty(key,value){this[key]=value;}};this.writes=[];this._text='';
      this.classList={toggle:(name,on)=>{const names=new Set((this.className||'').split(/\s+/).filter(Boolean));
        if(on) names.add(name);else names.delete(name);this.className=[...names].join(' ');},
        contains:name=>(this.className||'').split(/\s+/).includes(name)};}
    set id(value){this._id=value;nodes.set(value,this);} get id(){return this._id||'';}
    set textContent(value){this._text=String(value);this.writes.push(this._text);this.children=[];}
    get textContent(){return this._text;}
    appendChild(node){node.remove();this.children.push(node);node.parent=this;return node;}
    insertBefore(node,before){if(node===before)return node;node.remove();const index=this.children.indexOf(before);
      this.children.splice(index<0?this.children.length:index,0,node);node.parent=this;return node;}
    append(...nodes){nodes.forEach(node=>this.appendChild(node));}
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(node=>node!==this);}
    setAttribute(key,value){this.attrs[key]=String(value);} getAttribute(key){return this.attrs[key]??null;}
    querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
    querySelectorAll(selector){const out=[];const matches=node=>selector.startsWith('.')?(node.className||'').split(/\s+/).includes(selector.slice(1))
      :selector.startsWith('#')?node.id===selector.slice(1):node.tagName===selector.toUpperCase();
      const visit=node=>{for(const child of node.children){if(matches(child))out.push(child);visit(child);}};visit(this);return out;}
    getBoundingClientRect(){return this.rect||{left:0,top:0,width:this.offsetWidth,height:this.offsetHeight};}
  }
  const nodes=new Map();
  const document={createElement:tag=>new Element(tag),getElementById:id=>nodes.get(id)||null,
    querySelector(selector){const [root,child]=selector.split(' ');const node=root.startsWith('#')?nodes.get(root.slice(1)):null;
      return child?node?.querySelector(child)||null:node||null;},
    querySelectorAll(selector){return [...nodes.values()].filter(node=>selector.startsWith('.')&&(node.className||'').split(/\s+/).includes(selector.slice(1)));}};
  const scope={URL,URLSearchParams,AbortController,AbortSignal,Event,document,
    location:{search,href:`http://127.0.0.1:12345/Live2D/stage-portrait.html${search}`},
    innerWidth:1080,innerHeight:1920,Date:class extends Date {static now(){return now;}},
    setTimeout:timer,clearTimeout:clear,console:{error:(...args)=>errors.push(args)},
    performance:{now:()=>now-1800000000000},
    requestAnimationFrame:fn=>timer(()=>fn(now-1800000000000),1000/60),cancelAnimationFrame:clear,
    fetch:fetcher|| (async()=>({ok:true,json:async()=>({cast:'both',reactions:true,announcement:''})})),
    matchMedia:()=>({matches:reduced}),StagePerformance:{api:'http://127.0.0.1:5500'},
    addEventListener(name,listener){if(!events.has(name))events.set(name,[]);events.get(name).push(listener);},
    dispatchEvent(event){for(const listener of events.get(event.type)||[])listener(event);},
  };
  scope.window=scope;
  document.visibilityState='visible';
  document.addEventListener=scope.addEventListener;
  const stateListeners=[],musicListeners=[],mouthListeners=[];
  if(dom) {
    const make=(id,tag='div',parent)=>{const node=new Element(tag);node.id=id;if(parent)parent.appendChild(node);return node;};
    const stage=make('stage');stage.dataset.layout='clean-portrait';stage.dataset.cast='both';stage.offsetWidth=1080;stage.offsetHeight=1920;
    const main=make('model-surface','div',stage);main.rect={left:0,top:900,width:700,height:1000};
    const view=make('main-frame','iframe',main);view.className='model-frame';view.setAttribute('src','./index.html?model=DeepSeekChan');view.contentWindow={__songroomLipStatus:{ready:true,playing:false,speaker:'main'}};
    const pet=make('corner-pet','iframe',stage);pet.className='model-frame';pet.setAttribute('src','./index.html?model=DSWhale');
    pet.rect={left:900,top:1400,width:200,height:500};pet.contentWindow={__songroomLipStatus:{ready:true,playing:false,speaker:'pet'}};
    const ann=make('announcement','aside',stage);make('ann-label','span',ann);make('ann-text','p',ann);
    make('stage-status','p',stage);
    const recent=make('recent-comment','aside',stage);recent.hidden=true;make('recent-label','small',recent);make('recent-text','p',recent);
    const toast=make('interaction-toast','aside',stage);toast.hidden=true;
    const music=make('music-card','aside',stage);music.hidden=true;make('music-label','small',music);make('music-title','p',music);make('music-subtitle','p',music);
    scope.StageClient={stats:{stateRequests:0,mouthRequests:0,mouthSource:'signals'},
      subscribe(fn){stateListeners.push(fn);return()=>{};},subscribeMusic(fn){musicListeners.push(fn);return()=>{};},
      subscribeMouth(fn){mouthListeners.push(fn);return()=>{};}};
  }
  vm.createContext(scope);
  return {scope,clock,nodes,errors,flush,
    run(name){vm.runInContext(fs.readFileSync(`Live2D/js/${name}.js`,'utf8'),scope);},
    emit(state={},interactions=[],effect=null,connected=true){stateListeners.forEach(fn=>fn({state,interactions,effect,connected}));},
    emitMusic(state){musicListeners.forEach(fn=>fn(state));},
    emitMouth(state){mouthListeners.forEach(fn=>fn(state));},
    event(type){scope.dispatchEvent(new Event(type));},
    get subscriberCount(){return stateListeners.length;},
  };
}
module.exports={harness,flush};
