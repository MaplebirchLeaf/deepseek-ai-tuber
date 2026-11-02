/* Generated from src/stage/stage-captions.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/stage-captions.ts
  (() => {
    const stage = document.getElementById("stage");
    if (!stage)
      return;
    const box = document.createElement("div");
    box.id = "stage-caption";
    box.hidden = true;
    box.setAttribute("aria-live", "polite");
    box.dataset.speaker = "大鲸鱼的回复";
    stage.appendChild(box);
    let timer, hideTimer, demoTimer;
    let lastId = "", generation = 0, stopped = false;
    const params = new URLSearchParams(location.search);
    const enabled = params.get("captions") !== "0";
    window.__stageCaption = { state: "idle" };
    function clear() {
      generation++;
      clearTimeout(timer);
      clearTimeout(hideTimer);
      box.hidden = true;
      box.textContent = "";
      window.__stageCaption = { state: "idle" };
    }
    function show(text, id) {
      clear();
      const own = generation, chars = Array.from(text.slice(0, 1000));
      const count = stage.dataset.layout === "clean-portrait" ? 36 : 60;
      let index = 0, page = "";
      box.textContent = "";
      box.hidden = !chars.length;
      window.__stageCaption = { state: "typing", id, text };
      function step() {
        if (own !== generation || stopped)
          return;
        if (index >= chars.length) {
          window.__stageCaption.state = "holding";
          hideTimer = window.setTimeout(clear, 6500);
          return;
        }
        page += chars[index++];
        box.textContent = page;
        if (index % count === 0 && index < chars.length) {
          timer = window.setTimeout(() => {
            page = "";
            step();
          }, 900);
        } else
          timer = window.setTimeout(step, 55);
      }
      step();
    }
    function demo() {
      if (stopped)
        return;
      show("你好呀，欢迎来到直播间。希望你今天也有一件开心的小事。", "DEMO_ONLY");
      demoTimer = window.setTimeout(demo, 12000);
    }
    window.addEventListener("pagehide", () => {
      stopped = true;
      clear();
      clearTimeout(demoTimer);
    });
    window.addEventListener("pageshow", () => {
      if (stopped) {
        stopped = false;
        if (enabled && params.get("caption_demo") === "1")
          demoTimer = window.setTimeout(demo, 650);
      }
    });
    if (!enabled)
      return;
    if (params.get("caption_demo") === "1") {
      demoTimer = window.setTimeout(demo, 650);
      return;
    }
    window.StageClient.subscribe(({ state, connected }) => {
      if (stopped || !connected)
        return;
      const id = `${state.id}:${state.at}`, age = Date.now() / 1000 - (state.at || 0);
      if (state.text === "") {
        lastId = id;
        clear();
        return;
      }
      if (state.text && age >= -2 && age < 45 && id !== lastId) {
        lastId = id;
        box.dataset.speaker = state.speaker === "pet" ? "小鲸鱼的回复" : "大鲸鱼的回复";
        show(state.text, id);
      }
    });
  })();
})();
