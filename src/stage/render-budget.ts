/* Limit expensive Cubism updates while retaining real elapsed motion time. */
interface Window {
  StageRenderBudget:{
    shouldRender(now:number):boolean;
    readonly stats:Readonly<{fps:number;rendered:number;skipped:number}>;
  };
}
(() => {
  const params=new URLSearchParams(window.location.search);
  const requested=Number(params.get('render_fps'));
  const fallback=params.get('view')==='stage' && params.get('actor')==='pet' ? 15 : 30;
  const fps=[15,24,30,60].includes(requested) ? requested : fallback;
  const interval=1000/fps;
  let last:number|undefined, next=0, rendered=0, skipped=0;
  window.StageRenderBudget=Object.freeze({
    shouldRender(now:number):boolean {
      // RAF may restart its clock after a suspended page or navigation.
      if (last!==undefined && now>=last && now+.5<next) {
        skipped++; return false;
      }
      next=last===undefined || now<last || now-next>interval ? now+interval : next+interval;
      last=now;
      rendered++; return true;
    },
    get stats() {return Object.freeze({fps,rendered,skipped});},
  });
})();
