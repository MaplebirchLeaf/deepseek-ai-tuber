/* Explicit hooks at decoded normal-public receive success. No Hub subscription or timer. */
'use strict';
const {project,decimal}=require('./projection.cjs');
const SOURCES={'legacy-public-fetch-v1':'__msg_looper_instance__','next-public-receive-v1':'__msg_looper_next_instance__'};
function forward(messages,looper,source,hostWindow=window) {
  if (hostWindow!==hostWindow.top || !Object.prototype.hasOwnProperty.call(SOURCES,source)
      || !looper || hostWindow[SOURCES[source]]!==looper || !looper.config || looper.config.identity!=='anchor'
      || looper.alive===false || (source==='next-public-receive-v1' && !looper.workerProxy)) return false;
  const store=hostWindow.__STORE__,roomStore=store && store.roomStore;
  if (!roomStore || (store.appStore && store.appStore.isGuestMode===true)) return false;
  const current=decimal((roomStore.liveStatusData && roomStore.liveStatusData.currentRoomData && roomStore.liveStatusData.currentRoomData.id_str) || (roomStore.settings && roomStore.settings.id_str));
  const room=decimal(looper.roomId);
  if (!room || room==='0' || room!==current || !Array.isArray(messages)) return false;
  const {ipcRenderer}=hostWindow.require('electron');
  const send=p=>ipcRenderer.send('DFY_PUBLIC_EVENTS_FROM_HOME',p);
  const packet=events=>({protocol:1,room_id:room,events,degraded:false});
  if (messages.length>512) {send({...packet([]),degraded:true});return false;}
  const at=Math.floor(Date.now()/1000);let batch=[];
  for (const message of messages) {
    const event=project(message,room,at);if(!event)continue;
    const next=[...batch,event];
    if (next.length>128 || Buffer.byteLength(JSON.stringify(packet(next)),'utf8')>65536) {
      if (batch.length) send(packet(batch));
      batch=[event];
      if (Buffer.byteLength(JSON.stringify(packet(batch)),'utf8')>65536) {send({...packet([]),degraded:true});return false;}
    } else batch=next;
  }
  send(packet(batch));  // Empty successful public responses also renew source health.
  return true;
}
module.exports={forward};
