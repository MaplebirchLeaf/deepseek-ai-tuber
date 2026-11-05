/* Local public IM projection. No network, login, file or app initialization. */
'use strict';
const {createHash}=require('crypto');
const METHODS=new Set(['WebcastChatMessage','WebcastGiftMessage','WebcastMemberMessage']);
const hash=(scope,value)=>createHash('sha256').update(scope+'\0'+value).digest('hex');
const clean=(value,max)=>typeof value==='string' && value.length<=max*2 && Array.from(value).length<=max && !/[\u0000-\u001f\u007f]/.test(value) ? value : null;
function decimal(value) {
  if (typeof value==='string' && /^[0-9]{1,20}$/.test(value)) return BigInt(value).toString();
  if (typeof value==='number' && Number.isSafeInteger(value) && value>=0) return String(value);
  // Protobuf Long data only. Never call a payload-controlled toString method.
  if (value && typeof value==='object' && Number.isInteger(value.low) && Number.isInteger(value.high)
      && value.low>=-2147483648 && value.low<=4294967295 && value.high>=-2147483648 && value.high<=4294967295
      && (value.high>=0 || value.unsigned===true)) {
    return ((BigInt(value.high>>>0)<<32n)+BigInt(value.low>>>0)).toString();
  }
  return null;
}
function positive(value) {const d=decimal(value);return d!==null && d!=='0' ? d : null;}
function quantity(value) {const d=positive(value);return d!==null && BigInt(d)<=10000n ? Number(d) : null;}
function messageId(message,payload) {
  const valid=value=>typeof value==='string' && /^[A-Za-z0-9_.:-]{1,128}$/.test(value);
  // The public-fetch hook runs before the app adds `${msgIdStr}_${method}`.
  // V2 is already qualified: never strip/guess its suffix or treat it as raw.
  let qualified=valid(message.msgIdStrV2) ? message.msgIdStrV2 : null;
  if (qualified===null) {
    const raw=valid(message.msgIdStr) ? message.msgIdStr : positive(payload.common && payload.common.msgId);
    if (raw===null) return null;
    qualified=raw+'_'+message.method;
  }
  return hash('douyin-public-event-v1',JSON.stringify([message.method,qualified]));
}
function roomKey(roomId) {const id=positive(roomId);return id ? hash('douyin-room',id) : null;}
function project(message,roomId,receivedAt=Math.floor(Date.now()/1000)) {
  const room=positive(roomId);
  if (!Number.isSafeInteger(receivedAt) || receivedAt<=0 || !room || !message || !METHODS.has(message.method) || !message.payload || typeof message.payload!=='object') return null;
  const p=message.payload;
  if (!p.common || positive(p.common.roomId)!==room) return null;
  const id=messageId(message,p);
  if (!id) return null;
  const user=p.user && typeof p.user==='object' ? p.user : {};
  const uid=positive(user.id_str) || positive(user.idStr) || positive(user.id);
  const username=user.nickname===undefined ? '观众' : clean(user.nickname,80);if(username===null) return null;
  const event={event_id:id,kind:'comment',username:username || '观众',text:'',quantity:1,received_at:receivedAt};
  if (uid) event.viewer_key=hash('douyin-viewer',uid);
  if (message.method==='WebcastChatMessage') {
    event.text=clean(p.content,4000);if (!event.text) return null;
  } else if (message.method==='WebcastMemberMessage') {
    if (decimal(p.action)!=='1') return null;
    event.kind='entrance';event.text='进入直播间';
  } else {
    const group=quantity(p.groupCount),combo=quantity(p.comboCount),gift=positive(p.giftId),groupId=positive(p.groupId);
    if (!group || !combo || !gift || group*combo>10000) return null;
    event.kind='gift';event.quantity=group*combo;
    const price=positive(p.gift && p.gift.diamondCount);
    if (price!==null && BigInt(price)<=1000000000n) event.gift_unit_price=Number(price);
    event.text=p.gift && p.gift.name!==undefined ? clean(p.gift.name,4000) : '收到礼物';if(event.text===null) return null;
    if (groupId && uid) event.combo_key=hash('douyin-combo',[room,gift,groupId,uid].join('\0'));
    // A cumulative gift without a stable combo identity cannot be safely accounted.
    else if (event.quantity!==1 || groupId) return null;
    event.event_id=hash('douyin-gift-update',[id,event.quantity].join('\0'));
  }
  return event;
}
module.exports={project,roomKey,decimal};
