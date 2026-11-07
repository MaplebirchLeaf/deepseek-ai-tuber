/* Shared state and mouth polls for the stage and its embedded model views. */
(() => {
  if (window.StageClient) return;
  const listeners=new Set<(value:StageSnapshot)=>void>();
  const musicListeners=new Set<(value:StageMusic|null)=>void>();
  const mouthListeners=new Map<(value:StageMouth|null)=>void,Actor|undefined>();
  const seen=new Set<string>();
  let running=false, generation=0, delay=250, timer:number|undefined, musicTimer:number|undefined;
  let request:AbortController|undefined, musicRequest:AbortController|undefined;
  let stateRequests=0, stateSuccesses=0, stateFailures=0, musicRequests=0;
  let baseline=true, lastEffect='', latest:StageSnapshot|undefined;
  const thinkingOrders:Partial<Record<Actor,bigint>>={};
  let thinkingHighwater:bigint|undefined;
  let thinkingAcceptedAt=0;
  let mouthTimer:number|undefined, mouthRequest:AbortController|undefined, mouthCycle=0, mouthDelay=65;
  let mouthRequests=0, mouthSuccesses=0, mouthSource:'stage'|'legacy'='stage';
  const legacyMouth=new URL('../out/songroom/mouth.json',window.location.href).href;
  const params=new URLSearchParams(window.location.search);
  const corePort=params.get('core_port') || '8082';
  const coreAPI=`http://127.0.0.1:${/^\d{1,5}$/.test(corePort) && Number(corePort)>0 && Number(corePort)<=65535 ? corePort : '8082'}`;
  const record=(value:unknown):Record<string,unknown> => value!==null && typeof value==='object' && !Array.isArray(value) ? value as Record<string,unknown> : {};
  const text=(value:unknown, max=1000):string => typeof value==='string' ? value.slice(0,max) : '';
  const number=(value:unknown):number => typeof value==='number' && Number.isFinite(value) ? value : 0;
  const actor=(value:unknown):Actor => value==='pet' ? 'pet' : 'main';
  const playbackId=(value:unknown):string|undefined => typeof value==='string' && /^[0-9a-f]{32}$/.test(value) ? value : undefined;
  const thinkingOrder=(value:unknown):string|undefined => typeof value==='string'
    && /^(0|[1-9][0-9]{0,19})$/.test(value) && BigInt(value)<=18446744073709551615n ? value : undefined;
  const fresh=(at:number):boolean => Date.now()/1000-at>=-2 && Date.now()/1000-at<12;
  function caption(data:Record<string,unknown>,speaker:Actor=actor(data.speaker)):StageCaption {
    return {id:typeof data.id==='string' ? data.id.slice(0,80) : number(data.id),
      at:number(data.at),text:Array.from(text(data.text,2000)).slice(0,1000).join(''),speaker,
      playback_id:playbackId(data.playback_id),order:thinkingOrder(data.order)};
  }
  function normalize(raw:unknown):StageState {
    const data=record(raw);
    if (!raw || typeof raw!=='object' || Array.isArray(raw)) throw new Error('Invalid stage state');
    const interactions:StageInteraction[]=[];
    if (Array.isArray(data.interactions)) for (const rawItem of data.interactions.slice(-32)) {
      const item=record(rawItem), kind=item.kind;
      if (kind!=='comment' && kind!=='gift' && kind!=='entrance' && kind!=='status') continue;
      const id=number(item.id), at=number(item.at);
      if (!Number.isInteger(id) || id<1 || at<=0) continue;
      interactions.push({id,at,kind,username:text(item.username,24),text:text(item.text,160)});
    }
    interactions.sort((a,b)=>a.at-b.at || a.id-b.id);
    const captions:Partial<Record<Actor,StageCaption>>={};
    if (data.captions!==undefined) for (const who of ['main','pet'] as Actor[]) {
      const entry=record(record(data.captions)[who]);
      if (Object.keys(entry).length && entry.speaker===who) captions[who]=caption(entry,who);
    }
    return {...caption(data),...(data.captions!==undefined ? {captions} : {}),
      thinking:data.thinking===true, thinking_actor:actor(data.thinking_actor),
      thinking_order:thinkingOrder(data.thinking_order),
      effect:text(data.effect,96), effect_seq:number(data.effect_seq), effect_at:number(data.effect_at),
      effect_actor:data.effect_actor==='both' ? 'both' : actor(data.effect_actor),
      effect_expires_at_ms:data.effect_expires_at_ms==null ? undefined : number(data.effect_expires_at_ms), interactions};
  }
  function broadcast(value:StageSnapshot):void {
    latest=value;
    for (const listener of listeners) {
      try {listener(value);} catch {console.error('舞台状态更新失败');}
    }
  }
  function receive(state:StageState):void {
    const who=state.thinking_actor || 'main';
    const order=state.thinking_order===undefined ? undefined : BigInt(state.thinking_order);
    if ((thinkingOrders[who]!==undefined && order===undefined)
        || (order!==undefined && thinkingHighwater!==undefined && order<thinkingHighwater)) {
      // Keep the latest thinking projection while accepting fresh captions and effects.
      state={...state,thinking:Date.now()-thinkingAcceptedAt<25000 && latest?.state.thinking,
        thinking_actor:latest?.state.thinking_actor,
        thinking_order:latest?.state.thinking_order};
    } else {
      if (order===undefined || order!==thinkingHighwater) thinkingAcceptedAt=Date.now();
      if (order!==undefined) {thinkingOrders[who]=order; thinkingHighwater=order;}
    }
    const interactions:StageInteraction[]=[];
    for (const item of state.interactions || []) {
      const key=`${item.id}:${item.at}:${item.kind}`;
      if (!seen.has(key) && !baseline && fresh(item.at)) interactions.push(item);
      seen.add(key);
    }
    while (seen.size>128) seen.delete(seen.keys().next().value as string);
    let effect:StageEffect|null=null;
    const effectKey=`${state.effect_seq}:${state.effect_at}`;
    const expires=state.effect_expires_at_ms;
    if (!baseline && effectKey!==lastEffect && (state.effect_seq || 0)>0 && fresh(state.effect_at || 0)
        && (expires===undefined || Number.isSafeInteger(expires) && expires>Date.now() && expires-Date.now()<=2000)) {
      effect={name:state.effect || '',seq:state.effect_seq || 0,at:state.effect_at || 0,
        actor:state.effect_actor || 'both',expires_at_ms:expires};
    }
    lastEffect=effectKey; baseline=false;
    broadcast({state,connected:true,interactions,effect});
  }
  async function poll(own:number):Promise<void> {
    if (!running || own!==generation) return;
    const controller=request=new AbortController();
    const timeout=window.setTimeout(()=>controller.abort(),1500);
    stateRequests++;
    try {
      const response=await fetch(`${window.StagePerformance.api}/state`,{cache:'no-store',signal:controller.signal});
      if (!response.ok) throw new Error('Stage offline');
      const state=normalize(await response.json());
      if (!running || own!==generation) return;
      stateSuccesses++; delay=250; receive(state);
    } catch {
      if (!running || own!==generation) return;
      stateFailures++; delay=Math.min(8000,Math.max(500,delay*2));
      broadcast({state:latest?.state || {},connected:false,interactions:[],effect:null});
    } finally {
      clearTimeout(timeout);
      if (request===controller) request=undefined;
      if (running && own===generation) timer=window.setTimeout(()=>void poll(own),delay);
    }
  }
  async function pollMusic(own:number):Promise<void> {
    if (!running || own!==generation || !musicListeners.size || params.get('music')==='0') return;
    const controller=musicRequest=new AbortController();
    const timeout=window.setTimeout(()=>controller.abort(),1500);
    musicRequests++;
    let music:StageMusic|null=null;
    try {
      const response=await fetch(`${coreAPI}/music/status`,{cache:'no-store',signal:controller.signal});
      if (!response.ok) throw new Error('Music offline');
      const result=record(await response.json()), data=record(result.data);
      if (result.code!==200) throw new Error('Music unavailable');
      music={playing:data.playing===true,preparing:data.preparing===true,
        failed:typeof data.last_error==='string' && data.last_error.trim().length>0,
        title:text(data.current_title,120),queued:Math.max(0,number(data.queued_count)),
        pending:Array.isArray(data.pending_requests) ? data.pending_requests.length : 0,resolving:!!data.resolving,
        source:data.current_source==='recommendation' ? 'recommendation' : 'request',
        recommendationSource:data.recommendations_source==='popular' ? 'popular' : 'daily'};
    } catch { /* The optional card stays hidden when the core is offline. */ }
    finally {
      clearTimeout(timeout);
      if (musicRequest===controller) musicRequest=undefined;
      if (running && own===generation) {
        for (const listener of musicListeners) {try {listener(music);} catch {console.error('歌曲状态更新失败');}}
        musicTimer=window.setTimeout(()=>void pollMusic(own),3000);
      }
    }
  }
  async function pollMouth(own:number,cycle:number):Promise<void> {
    if (!running || own!==generation || cycle!==mouthCycle || !mouthListeners.size) return;
    const controller=mouthRequest=new AbortController();
    const timeout=window.setTimeout(()=>controller.abort(),1000);
    let mouth:StageMouth|null=null;
    try {
      const get=async():Promise<Response>=>{
        mouthRequests++;
        return fetch(mouthSource==='stage' ? `${window.StagePerformance.api}/out/songroom/mouth.json` : legacyMouth,
          {cache:'no-store',credentials:'omit',signal:controller.signal});
      };
      let response=await get();
      if (!running || own!==generation || cycle!==mouthCycle) return;
      if (response.status===404 && mouthSource==='stage') {mouthSource='legacy'; response=await get();}
      if (!response.ok) throw new Error('Mouth offline');
      const data=record(await response.json());
      if (!running || own!==generation || cycle!==mouthCycle) return;
      const sample=(item:Record<string,unknown>):StageMouth=>({updated_at:number(item.updated_at),peak:Math.max(0,Math.min(1,number(item.peak))),
        source_pid:number(item.source_pid),session_count:number(item.session_count),speaker:actor(item.speaker),playback_id:playbackId(item.playback_id)});
      mouth=sample(data);
      if (data.actors!==undefined) {
        mouth.actors={};
        for (const who of ['main','pet'] as Actor[]) {
          const entry=record(record(data.actors)[who]);
          if (Object.keys(entry).length && entry.speaker===who) mouth.actors[who]=sample(entry);
        }
      }
      mouthSuccesses++; mouthDelay=65;
    } catch {mouthDelay=Math.min(2000,Math.max(130,mouthDelay*2));}
    finally {
      clearTimeout(timeout);
      if (mouthRequest===controller) mouthRequest=undefined;
      if (running && own===generation && cycle===mouthCycle && mouthListeners.size) {
        for (const [listener,who] of mouthListeners) {
          const selected=who ? mouth?.actors ? mouth.actors[who] || null : mouth?.speaker===who ? mouth : null : mouth;
          try {listener(selected);} catch {console.error('口型状态更新失败');}
        }
        mouthTimer=window.setTimeout(()=>void pollMouth(own,cycle),mouthDelay);
      }
    }
  }
  function start():void {
    if (running || document.visibilityState==='hidden') return;
    running=true; generation++; baseline=true; delay=250;
    void poll(generation); void pollMusic(generation); void pollMouth(generation,mouthCycle);
  }
  function stop():void {
    running=false; generation++;
    clearTimeout(timer); clearTimeout(musicTimer); timer=musicTimer=undefined;
    request?.abort(); musicRequest?.abort();
    mouthCycle++; clearTimeout(mouthTimer); mouthTimer=undefined; mouthRequest?.abort();
  }
  window.StageClient=Object.freeze({
    subscribe(listener:(value:StageSnapshot)=>void) {
      listeners.add(listener);
      if (latest) listener({...latest,interactions:[],effect:null});
      start();
      return ()=>{listeners.delete(listener); if (!listeners.size && !musicListeners.size && !mouthListeners.size) stop();};
    },
    subscribeMusic(listener:(value:StageMusic|null)=>void) {
      const first=!musicListeners.size;
      musicListeners.add(listener);
      if (running && first) void pollMusic(generation); else start();
      return ()=>{musicListeners.delete(listener); if (!listeners.size && !musicListeners.size && !mouthListeners.size) stop();};
    },
    subscribeMouth(listener:(value:StageMouth|null)=>void,actor?:Actor) {
      const first=!mouthListeners.size;
      mouthListeners.set(listener,actor);
      if (running && first) {mouthCycle++; void pollMouth(generation,mouthCycle);} else start();
      return ()=>{
        mouthListeners.delete(listener);
        if (!mouthListeners.size) {mouthCycle++; clearTimeout(mouthTimer); mouthRequest?.abort();}
        if (!listeners.size && !musicListeners.size && !mouthListeners.size) stop();
      };
    }, start,stop,
    get stats() {return Object.freeze({running,inFlight:!!request,delayMs:delay,stateRequests,stateSuccesses,
      stateFailures,stateSubscribers:listeners.size,musicRequests,mouthRequests,mouthSuccesses,
      mouthSubscribers:mouthListeners.size,mouthSource});},
  });
  window.addEventListener('pagehide',stop);
  window.addEventListener('pageshow',start);
  document.addEventListener('visibilitychange',()=>{
    if (document.visibilityState==='hidden') stop(); else start();
  });
})();
