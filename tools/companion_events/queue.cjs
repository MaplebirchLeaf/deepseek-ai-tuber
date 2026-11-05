/* Owner-token protected, bounded public-only queue. Explicit poll/ack, never drain on read. */
'use strict';
const {randomBytes,timingSafeEqual}=require('crypto');
const {roomKey}=require('./projection.cjs');
const HEX=/^[a-f0-9]{64}$/;
function validEvent(e) {
  if (!e || typeof e!=='object' || Array.isArray(e)) return false;
  if (!Object.keys(e).every(k=>['event_id','kind','username','text','quantity','received_at','viewer_key','combo_key','gift_unit_price'].includes(k))) return false;
  if (typeof e.event_id!=='string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(e.event_id)
      || !['comment','gift','entrance'].includes(e.kind) || typeof e.username!=='string' || Array.from(e.username).length>80
      || typeof e.text!=='string' || Array.from(e.text).length>4000 || /[\u0000-\u001f\u007f]/.test(e.username+e.text)
      || !Number.isSafeInteger(e.received_at) || e.received_at<=0
      || !Number.isSafeInteger(e.quantity) || e.quantity<1 || e.quantity>10000) return false;
  if (e.gift_unit_price!==undefined && (!Number.isSafeInteger(e.gift_unit_price) || e.gift_unit_price<1 || e.gift_unit_price>1000000000)) return false;
  if (e.kind!=='gift' && (e.quantity!==1 || e.combo_key!==undefined || e.gift_unit_price!==undefined)) return false;
  return ['viewer_key','combo_key'].every(k=>e[k]===undefined || (typeof e[k]==='string' && HEX.test(e[k])));
}
function createQueue({token,getHome,getSnapshot,clock=()=>Date.now(),instance=randomBytes(16).toString('hex')}) {
  if (typeof token!=='string' || !HEX.test(token) || typeof getHome!=='function' || typeof getSnapshot!=='function') throw Error('invalid_setup');
  if (typeof instance!=='string' || !/^[a-zA-Z0-9_-]{1,64}$/.test(instance)) throw Error('invalid_setup');
  const secret=Buffer.from(token,'hex'),queue=[];
  let heartbeat=0,activeRoom='',degraded=false,closed=false,pending=null,sequence=0;
  function authorize(value) {
    if (closed || typeof value!=='string' || !HEX.test(value) || !timingSafeEqual(secret,Buffer.from(value,'hex'))) throw Error('owner_rejected');
  }
  function receive(event,packet) {
    if (closed) return false;
    const home=getHome(),wc=home && home.webContents;
    if (!wc || wc.isDestroyed() || !event || event.sender!==wc || !wc.mainFrame || event.senderFrame!==wc.mainFrame) return false;
    const reject=()=>{degraded=true;return false;};
    if (!packet || typeof packet!=='object' || Array.isArray(packet)) return reject();
    let bytes;try {bytes=Buffer.byteLength(JSON.stringify(packet),'utf8');} catch {return reject();}
    if (Object.keys(packet).some(k=>!['protocol','room_id','events','degraded'].includes(k)) || packet.protocol!==1
        || !Array.isArray(packet.events) || packet.events.length>128 || typeof packet.degraded!=='boolean'
        || bytes>65536 || !roomKey(packet.room_id) || !packet.events.every(validEvent)) return reject();
    // Do not silently mix room changes with unacknowledged facts from the prior room.
    if (activeRoom && packet.room_id!==activeRoom && queue.length) {degraded=true;return false;}
    activeRoom=packet.room_id;heartbeat=clock();degraded ||= packet.degraded;
    for (const value of packet.events) {
      const key=value.event_id+'\0'+String(value.quantity);
      if (queue.some(e=>e.key===key)) continue;
      if (queue.length>=512) {degraded=true;break;}
      queue.push({key,event:{...value}});
    }
    return true;
  }
  async function poll(owner) {
    authorize(owner);
    let snapshot=null;try {snapshot=await getSnapshot();} catch { /* Source state stays unknown. */ }
    authorize(owner);
    let connection='attached';
    const fresh=heartbeat>0 && clock()-heartbeat>=0 && clock()-heartbeat<=5000;
    if (!fresh) connection=heartbeat===0 ? 'attached' : 'disconnected';
    else if (snapshot && [1,2,3,4].includes(snapshot.status)) {
      connection=snapshot.status===2 && snapshot.roomId===activeRoom && !!roomKey(snapshot.roomId) && !degraded ? 'live' : 'waiting_live';
    }
    if (connection==='live' && !pending && queue.length) {
      const items=[];let bytes=1024;
      for (const item of queue.slice(0,32)) {
        const size=Buffer.byteLength(JSON.stringify(item.event),'utf8');
        if (bytes+size>196608) break;
        items.push(item);bytes+=size;
      }
      pending={id:instance+'-'+(++sequence),items};
    }
    return {connection,source_instance:instance,room_key:fresh ? roomKey(activeRoom) : null,heartbeat_at:Math.floor(heartbeat/1000),
      degraded,batch_id:connection==='live' && pending ? pending.id : '',events:connection==='live' && pending ? pending.items.map(x=>({...x.event})) : []};
  }
  function ack(owner,batch) {
    authorize(owner);
    if (typeof batch!=='string' || !/^[A-Za-z0-9_-]{1,96}$/.test(batch)) throw Error('invalid_request');
    if (!pending || pending.id!==batch) return {acknowledged:false};
    queue.splice(0,pending.items.length);pending=null;return {acknowledged:true};
  }
  function close(){closed=true;secret.fill(0);queue.length=0;pending=null;activeRoom='';}
  return {receive,poll,ack,close};
}
module.exports={createQueue,validEvent};
