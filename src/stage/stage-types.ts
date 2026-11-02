interface StageInteraction {id:number; at:number; kind:'comment'|'gift'|'entrance'|'status'; username:string; text:string}
interface StageEffect {name:string; seq:number; at:number; actor:Actor|'both'}
interface StageState {
  id?:number|string; at?:number; text?:string; speaker?:Actor;
  effect?:string; effect_seq?:number; effect_at?:number; effect_actor?:Actor|'both';
  interactions?:StageInteraction[];
}
interface StageSnapshot {
  state:StageState; connected:boolean; interactions:StageInteraction[]; effect:StageEffect|null;
}
interface StageMusic {playing:boolean; title:string; queued:number; pending:number; resolving:boolean}
interface StageMouth {updated_at:number;peak:number;source_pid:number;session_count:number;speaker:Actor}
interface StageClientAPI {
  subscribe(listener:(snapshot:StageSnapshot)=>void):()=>void;
  subscribeMusic(listener:(music:StageMusic|null)=>void):()=>void;
  subscribeMouth(listener:(mouth:StageMouth|null)=>void):()=>void;
  start():void; stop():void;
  readonly stats:Readonly<{running:boolean; inFlight:boolean; delayMs:number; stateRequests:number;
    stateSuccesses:number; stateFailures:number; stateSubscribers:number; musicRequests:number;
    mouthRequests:number; mouthSuccesses:number; mouthSubscribers:number; mouthSource:'stage'|'legacy'}>;
}
interface Window {
  StageClient:StageClientAPI;
  __stageReactionsEnabled?:boolean;
  model_name?:string;
  __songroomLipSync?:number;
  __songroomMouthApplied?:{actual?:number;requested?:number};
  __songroomLipStatus?:LipState & {ready?:boolean;sourcePid?:number;sessionCount?:number;raw?:number;source?:'shared'|'local'};
  __songroomGesture?:{name:string;at:number};
  __stageCaption?:{state:'idle'|'typing'|'holding';id?:string;text?:string};
}
