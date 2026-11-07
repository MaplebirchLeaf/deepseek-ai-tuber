interface StageInteraction {id:number; at:number; kind:'comment'|'gift'|'entrance'|'status'; username:string; text:string}
interface StageEffect {name:string; seq:number; at:number; actor:Actor|'both'; expires_at_ms?:number}
interface StageCaption {id?:number|string; at?:number; text?:string; speaker?:Actor; playback_id?:string; order?:string}
interface StageState extends StageCaption {
  captions?:Partial<Record<Actor,StageCaption>>;
  effect?:string; effect_seq?:number; effect_at?:number; effect_actor?:Actor|'both'; effect_expires_at_ms?:number;
  interactions?:StageInteraction[];
}
interface StageSnapshot {
  state:StageState; connected:boolean; interactions:StageInteraction[]; effect:StageEffect|null;
}
interface StageMusic {playing:boolean; preparing:boolean; failed:boolean; title:string; queued:number; pending:number; resolving:boolean; source?:'request'|'recommendation'; recommendationSource?:'daily'|'popular'}
interface StageMouth {updated_at:number;peak:number;source_pid:number;session_count:number;speaker:Actor;playback_id?:string;actors?:Partial<Record<Actor,StageMouth>>}
interface StageClientAPI {
  subscribe(listener:(snapshot:StageSnapshot)=>void):()=>void;
  subscribeMusic(listener:(music:StageMusic|null)=>void):()=>void;
  subscribeMouth(listener:(mouth:StageMouth|null)=>void,actor?:Actor):()=>void;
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
  __songroomGesture?:{name:string;at:number;automatic?:boolean}|null;
  __stageCaption?:{state:'idle'|'typing'|'holding';id?:string;text?:string;playback_id?:string};
  __stageCaptions?:Partial<Record<Actor,{state:'idle'|'typing'|'holding';id?:string;text?:string;playback_id?:string}>>;
}

/* The existing bundled Cubism wrapper exposes this indexed Core/motion surface. */
interface CubismControlCore {
  parameters:{ids:readonly string[];defaultValues:ArrayLike<number>};
}
interface CubismControlParameters {
  getModel():CubismControlCore;
  setParameterValueByIndex(index:number,value:number,weight?:number):void;
  addParameterValueByIndex(index:number,value:number,weight?:number):void;
  multiplyParameterValueByIndex(index:number,value:number,weight?:number):void;
  getParameterValueByIndex(index:number):number;
  saveParameters():void;
}
interface CubismControlClip {
  isLoop():boolean;
  isLoopFadeIn():boolean;
  setIsLoop(loop:boolean):void;
  setIsLoopFadeIn(loop:boolean):void;
}
interface CubismControlModel {
  _model:CubismControlParameters;
  _motionManager:{stopAllMotions():void};
  _expressionManager:{stopAllMotions():void};
  _motions:{getValue(key:string):CubismControlClip|null|undefined};
  startMotion(group:string,index:number,priority:number,onFinished:()=>void):unknown;
}
interface ModelControlExpression {
  name:string;parameters:string[];slot?:string;layer?:boolean;
  values?:{Id:string;Value:number;Blend?:string}[];
  fadeIn?:number;fadeOut?:number;requires?:string[];conflicts?:string[];
  breaks?:string[];clears?:string[];pairs?:Record<string,string>;
}
interface ModelControlMotion {
  name:string;group:string;index:number;duration:number;parameters:string[];
  requires?:string[];conflicts?:string[];
  preset?:Record<string,number>;holdParams?:Record<string,number>;
}
interface ModelControlCatalog {
  expressions:ModelControlExpression[];motions:ModelControlMotion[];
  aliases?:Record<string,string>;
}
interface Live2DModelControlsAPI {
  beforeUpdate(model:CubismControlModel):void;
  update(model:CubismControlModel):void;
}
interface Window {Live2DModelControls?:Live2DModelControlsAPI}
