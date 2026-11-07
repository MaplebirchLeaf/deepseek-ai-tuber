/* Shared, deterministic state and small gestures for both existing Cubism views. */
type Actor = 'main' | 'pet';
type Activity = 'idle' | 'thinking' | 'speaking' | 'listening';
type Mood = 'neutral' | 'welcome' | 'happy' | 'confused' | 'sad';
type GestureName = 'nod' | 'shake' | 'tilt' | 'look' | 'bounce' | 'recoil';
type PoseParameter = 'angleX' | 'angleY' | 'angleZ' | 'bodyX' | 'bodyZ' | 'eyeX' | 'eyeY' | 'browY';
type Offsets = Partial<Record<PoseParameter, number>>;
type Pose = Offsets & {angleZ:number; angleY:number; bodyZ:number; eyeX:number};
type Curve = [number, number][];
interface Gesture {duration:number; curves:Partial<Record<PoseParameter, Curve>>}
interface PerformancePreset {expression:string; motion?:string; gesture:GestureName}
interface ReactionPreset {expressions:string[]; motion?:string}
interface StageState {thinking?:boolean; thinking_actor?:Actor; thinking_order?:string}
interface LipState {playing?:boolean; speaker?:Actor}
interface StagePerformanceAPI {
  activity(state:StageState, lip:LipState, actor:Actor):Activity;
  emotion(text:string):Mood;
  pose(role:Activity, actor:Actor, t:number, amplitude:number):Pose;
  gesture(name:string, seconds:number):Offsets;
  preset(model:string, mood:string):PerformancePreset | null;
  reaction(model:string, gesture:string):ReactionPreset | null;
  api:string;
}
interface Window {StagePerformance:StagePerformanceAPI}

(() => {
  const gestures:Record<string, Gesture | undefined> = {
    nod: {duration:1, curves:{angleY:[[0,0],[.35,7],[.68,-1.5],[1,0]]}},
    shake: {duration:1.2, curves:{angleX:[[0,0],[.2,9],[.45,-9],[.7,6],[1,0]]}},
    tilt: {duration:1.8, curves:{angleZ:[[0,0],[.35,11],[.85,9],[1,0]],eyeX:[[0,0],[.35,.5],[1,0]]}},
    look: {duration:2.2, curves:{eyeX:[[0,0],[.22,.7],[.55,-.7],[1,0]],angleX:[[0,0],[.22,4],[.55,-4],[1,0]]}},
    bounce: {duration:.9, curves:{bodyZ:[[0,0],[.25,-6],[.5,3],[.75,-1.5],[1,0]],angleY:[[0,0],[.25,-3],[1,0]]}},
    recoil: {duration:.8, curves:{bodyZ:[[0,0],[.3,9],[1,0]],angleY:[[0,0],[.3,-6],[1,0]],browY:[[0,0],[.3,.9],[1,0]]}},
  };
  const presets:Record<string, Record<string, PerformancePreset | undefined> | undefined> = {
    DeepSeekChan: {
      welcome:{expression:'脸红',motion:'默认手切举手',gesture:'nod'},
      happy:{expression:'＞＜',gesture:'bounce'},
      confused:{expression:'圈圈眼',gesture:'tilt'},
      sad:{expression:'流泪',gesture:'recoil'},
    },
    DSWhale: {
      welcome:{expression:'开心兴奋',gesture:'nod'},
      happy:{expression:'开心兴奋',gesture:'bounce'},
      confused:{expression:'问号',gesture:'tilt'},
      sad:{expression:'悲伤',gesture:'recoil'},
    },
  };
  const reactions:Record<string, Record<string, ReactionPreset | undefined> | undefined> = {
    DeepSeekChan: {
      nod:{expressions:['脸红']},
      look:{expressions:['爱心眼']},
      tilt:{expressions:['兔牙']},
      bounce:{expressions:['＞＜'],motion:'默认手切举手'},
    },
    DSWhale: {
      nod:{expressions:['脸红','冒爱心']},
      look:{expressions:['星星眼','情绪花花']},
      tilt:{expressions:['开心兴奋']},
      bounce:{expressions:['星星眼','情绪花花','双手比耶']},
    },
  };

  function activity(state:StageState, lip:LipState, actor:Actor):Activity {
    if (lip.playing && lip.speaker === actor) return 'speaking';
    if (state.thinking && (state.thinking_actor || 'main') === actor) return 'thinking';
    if (lip.playing || state.thinking) return 'listening';
    return 'idle';
  }
  function emotion(text:string):Mood {
    if (typeof text!=='string') return 'neutral';
    // This is a caption-tone fallback, never evidence that a game action worked.
    if (/(?:还没|尚未|未能|没有|没能|并未|未|没)(?:成功|完成|成交)|没有反应|没反应|没变化|没点[上中]|卡住|出错/.test(text)) return 'confused';
    if (/难过|失败|遗憾|抱歉|伤心|不(?:太)?开心/.test(text)) return 'sad';
    if (/不明白|不太明白|疑惑|为什么|怎么回事|[？?]/.test(text)) return 'confused';
    if (/欢迎|你好|晚上好|大家好/.test(text)) return 'welcome';
    if (/开心|太好了|哈哈|谢谢|感谢/.test(text)) return 'happy';
    if (text.split(/[，。！？!?；;\n]/).some(clause=>/成功/.test(clause)
        && !/如果|要是|希望|争取|但愿|可能|不确定|能否|能不能/.test(clause))) return 'happy';
    return 'neutral';
  }
  function pose(role:Activity, actor:Actor, t:number, amplitude:number):Pose {
    const phase = actor === 'pet' ? 1.7 : 0;
    const p:Pose = {
      angleZ:2.3*Math.sin(t*.52+phase), angleY:1.2*Math.sin(t*.31+phase),
      bodyZ:1.6*Math.sin(t*.37+.8+phase), eyeX:.16*Math.sin(t*.21+phase),
    };
    if (role === 'speaking') {
      p.angleY += Math.min(1,amplitude)*2.8*Math.sin(t*7);
      p.bodyZ += Math.min(1,amplitude)*1.8*Math.sin(t*3.7);
      p.eyeX *= .3;
    } else if (role === 'thinking') {
      p.angleZ += actor === 'pet' ? -10 : 10;
      p.eyeY=.65; p.eyeX=actor === 'pet' ? -.3 : .3; p.browY=.5;
    } else if (role === 'listening') {
      p.eyeX=actor === 'pet' ? -.65 : .65;
      p.angleX=actor === 'pet' ? -5 : 5;
      p.angleY *= .5;
    }
    return p;
  }
  function gesture(name:string, seconds:number):Offsets {
    const entry=gestures[name];
    if (!entry || seconds<0 || seconds>=entry.duration) return {};
    const progress=seconds/entry.duration, offsets:Offsets={};
    for (const [key,points] of Object.entries(entry.curves)) {
      for (let i=1;i<points.length;i++) {
        const [a,av]=points[i-1],[b,bv]=points[i];
        if(progress>b) continue;
        const x=(progress-a)/(b-a), eased=x*x*(3-2*x);
        offsets[key as PoseParameter]=av+(bv-av)*eased; break;
      }
    }
    return offsets;
  }
  const port=new URLSearchParams(window.location?.search || '').get('stage_port');
  const portNumber=Number(port);
  window.StagePerformance = {
    activity, emotion, pose, gesture,
    preset:(model,mood)=>presets[model]?.[mood] || null,
    reaction:(model,name)=>reactions[model]?.[name] || null,
    api:`http://127.0.0.1:${/^\d{1,5}$/.test(port || '') && portNumber>0 && portNumber<=65535 ? portNumber : 5500}`,
  };
})();
