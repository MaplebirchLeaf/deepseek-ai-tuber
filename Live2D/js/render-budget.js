/* Generated from src/stage/render-budget.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/render-budget.ts
  (() => {
    const params = new URLSearchParams(window.location.search);
    const requested = Number(params.get("render_fps"));
    const fallback = params.get("view") === "stage" && params.get("actor") === "pet" ? 15 : 30;
    const fps = [15, 24, 30, 60].includes(requested) ? requested : fallback;
    const interval = 1000 / fps;
    let last, next = 0, rendered = 0, skipped = 0;
    window.StageRenderBudget = Object.freeze({
      shouldRender(now) {
        if (last !== undefined && now >= last && now + 0.5 < next) {
          skipped++;
          return false;
        }
        next = last === undefined || now < last || now - next > interval ? now + interval : next + interval;
        last = now;
        rendered++;
        return true;
      },
      get stats() {
        return Object.freeze({ fps, rendered, skipped });
      }
    });
  })();
})();
