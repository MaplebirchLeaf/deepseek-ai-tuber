/* Reuse the parent's shared mouth signal; standalone model pages retain a local poll. */
(() => {
  let target=0,current=0,sourceTime=0,lastFrame=performance.now(),lastDiagnostic=-Infinity;
  let timer:number|undefined, raf:number|undefined, stopped=true, generation=0, unsubscribe:(()=>void)|undefined;
  let source:'shared'|'local'='local', legacy=false, delay=65;
  const query=new URLSearchParams(location.search);
  const actor:Actor=query.get('actor')==='pet' || (!query.get('actor') && window.model_name==='DSWhale') ? 'pet' : 'main';
  window.__songroomLipSync=0;
  window.__songroomLipStatus={ready:false,playing:false,sourcePid:0,sessionCount:0,raw:0};
  function receive(data:StageMouth|null):void {
    if (data?.actors) data=data.actors[actor] || null;
    const age=Date.now()/1000-(data?.updated_at || 0);
    const raw=Math.max(0,Math.min(1,Number(data?.peak)||0));
    const playing=!!data && age>=-2 && age<1.5 && data.source_pid>0 && data.session_count>0;
    const speaker:Actor=data?.speaker==='pet' ? 'pet' : 'main', ready=playing && speaker===actor;
    sourceTime=ready ? data!.updated_at : 0;
    target=ready ? Math.min(1,Math.pow(Math.max(0,raw-.012)*2.8,.68)) : 0;
    window.__songroomLipStatus={ready,playing,speaker,sourcePid:Number(data?.source_pid)||0,
      sessionCount:Number(data?.session_count)||0,raw,source};
  }
  async function poll(own:number):Promise<void> {
    if (stopped || own!==generation) return;
    try {
      const get=()=>fetch(legacy ? '../out/songroom/mouth.json' : `${window.StagePerformance.api}/out/songroom/mouth.json`,
        {cache:'no-store',credentials:'omit',signal:AbortSignal.timeout(1000)});
      let response=await get();
      if (stopped || own!==generation) return;
      if (response.status===404 && !legacy) {legacy=true; response=await get();}
      if (!response.ok) throw new Error('Mouth unavailable');
      const data=await response.json() as StageMouth;
      if (!stopped && own===generation) {receive(data); delay=65;}
    } catch {if (!stopped && own===generation) {receive(null); delay=Math.min(2000,Math.max(130,delay*2));}}
    finally {if (!stopped && own===generation) timer=window.setTimeout(()=>void poll(own),delay);}
  }
  function tick(now:number):void {
    if (stopped) return;
    if (Date.now()/1000-sourceTime>1.5) target=0;
    const dt=Math.min(.1,Math.max(0,(now-lastFrame)/1000)); lastFrame=now;
    current+=(target-current)*Math.min(1,dt*(target>current ? 24 : 15));
    if (current<.003) current=0;
    window.__songroomLipSync=Math.max(0,Math.min(1,current));
    if (now-lastDiagnostic>=250) {
      lastDiagnostic=now;
      const status=document.getElementById('lip-status'),applied=window.__songroomMouthApplied;
      if (status) {
        status.textContent=`本地口型：${window.__songroomLipStatus?.ready ? '播放中' : '静音 / 等待播放'}`;
        status.dataset.requested=String(current); status.dataset.actual=String(applied?.actual || 0);
        status.dataset.applied=String(applied?.requested || 0); status.dataset.ready=String(!!window.__songroomLipStatus?.ready);
        status.dataset.source=source;
      }
    }
    raf=requestAnimationFrame(tick);
  }
  function start():void {
    if (!stopped) return;
    stopped=false; generation++; lastFrame=performance.now();
    try {
      const parent=window.parent;
      if (parent && parent!==window && parent.StageClient?.subscribeMouth) {
        source='shared'; unsubscribe=parent.StageClient.subscribeMouth(receive,actor);
      }
    } catch { /* Cross-origin embedding uses the standalone local endpoint. */ }
    if (!unsubscribe) {source='local'; void poll(generation);}
    raf=requestAnimationFrame(tick);
  }
  function stop():void {
    stopped=true; generation++; clearTimeout(timer); if (raf!==undefined) cancelAnimationFrame(raf);
    unsubscribe?.(); unsubscribe=undefined; receive(null); current=0; window.__songroomLipSync=0;
  }
  window.addEventListener('pagehide',stop); window.addEventListener('pageshow',start); start();
})();
