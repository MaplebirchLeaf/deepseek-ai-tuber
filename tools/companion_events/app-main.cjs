/* Reviewed app adapter: explicitly installed, only public-event receive + owner poll/ack. */
'use strict';
const fs=require('fs');
const {createQueue}=require('./queue.cjs');
const CHANNEL='DFY_PUBLIC_EVENTS_FROM_HOME';
const METHODS=new Set(['DFY_PUBLIC_EVENTS_PROBE','DFY_PUBLIC_EVENTS_POLL','DFY_PUBLIC_EVENTS_ACK']);
function install({ipcMain,getHome,getSnapshot,ownerFile}) {
  const stat=fs.lstatSync(ownerFile);
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size>4096) throw Error('public_events_unavailable');
  const owner=JSON.parse(fs.readFileSync(ownerFile,'utf8'));
  if (owner.protocol!==1) throw Error('public_events_unavailable');
  const queue=createQueue({token:owner.token,getHome,getSnapshot});
  const receive=(event,packet)=>{try {queue.receive(event,packet);} catch { /* Never log messages or owner secrets. */ }};
  ipcMain.on(CHANNEL,receive);
  return {
    async dispatch(method,args) {
      if (!METHODS.has(method)) throw Error('public_events_unavailable');
      if (method==='DFY_PUBLIC_EVENTS_PROBE') {
        if (!Array.isArray(args) || args.length) throw Error('public_events_unavailable');
        return {protocol:1,adapter:'deepseek-public-im-v1'};
      }
      if (!Array.isArray(args) || args.length!==1 || !args[0] || typeof args[0]!=='object') throw Error('public_events_unavailable');
      const a=args[0],keys=Object.keys(a).sort().join(',');
      try {
        if (method==='DFY_PUBLIC_EVENTS_POLL' && keys==='token') return await queue.poll(a.token);
        if (method==='DFY_PUBLIC_EVENTS_ACK' && keys==='batch_id,token') return queue.ack(a.token,a.batch_id);
      } catch { /* Only fixed errors cross the local pipe. */ }
      throw Error('public_events_unavailable');
    },
    close(){ipcMain.removeListener(CHANNEL,receive);queue.close();}
  };
}
module.exports={install};
