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
    box.setAttribute("aria-atomic", "true");
    box.dataset.speaker = "大鲸鱼";
    stage.appendChild(box);
    let timer, hideTimer, demoTimer, syncTimer;
    let lastId = "", generation = 0, stopped = false;
    let playback, latestMouth = null;
    const validId = (value) => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
    const params = new URLSearchParams(location.search);
    const enabled = params.get("captions") !== "0";
    window.__stageCaption = { state: "idle" };
    function clear() {
      generation++;
      clearTimeout(timer);
      clearTimeout(hideTimer);
      clearTimeout(syncTimer);
      playback = undefined;
      box.hidden = true;
      box.textContent = "";
      window.__stageCaption = { state: "idle" };
    }
    function finishTail() {
      if (!playback || playback.endedAt === undefined || playback.tailAt === undefined)
        return;
      const own = generation, remaining = Math.max(playback.tailAt, playback.endedAt) + 1800 - performance.now();
      clearTimeout(hideTimer);
      hideTimer = window.setTimeout(() => {
        if (own === generation)
          clear();
      }, Math.max(0, remaining));
    }
    function receiveMouth(data) {
      if (stopped || !data || !validId(data.playback_id))
        return;
      const age = Date.now() / 1000 - data.updated_at;
      if (age < -2 || age >= 1.5 || !Number.isSafeInteger(data.source_pid) || data.source_pid <= 0 || data.session_count !== 0 && data.session_count !== 1)
        return;
      if (!latestMouth || data.updated_at >= latestMouth.updated_at)
        latestMouth = data;
      const current = playback;
      if (!current)
        return;
      if (data.playback_id !== current.id) {
        if (current.signalAt !== undefined && data.updated_at > current.signalAt)
          clear();
        return;
      }
      if (data.speaker !== current.actor || current.signalAt !== undefined && data.updated_at < current.signalAt || current.endedAt !== undefined)
        return;
      current.signalAt = data.updated_at;
      clearTimeout(syncTimer);
      if (data.session_count === 0) {
        current.endedAt = performance.now();
        finishTail();
      } else
        syncTimer = window.setTimeout(() => {
          if (playback === current)
            clear();
        }, Math.max(0, 1500 - age * 1000));
    }
    function pages(text) {
      const chars = Array.from(text.slice(0, 1000)), lines = [];
      const width = stage.dataset.layout === "clean-portrait" ? 13 : 27;
      let start = 0;
      while (start < chars.length) {
        let end = start, units = 0, pause = start;
        while (end < chars.length) {
          const char = chars[end], size = /[\x20-\x7e]/.test(char) ? 0.55 : 1;
          if (char === `
`) {
            end++;
            break;
          }
          if (units + size > width)
            break;
          units += size;
          end++;
          if (units >= width / 2 && /[，。！？；：、,.!?;:\s]/.test(char))
            pause = end;
        }
        if (end < chars.length && chars[end - 1] !== `
` && pause > start)
          end = pause;
        for (let extra = 0;extra < 2 && end < chars.length && /[”’」』）】]/.test(chars[end]); extra++)
          end++;
        const line = chars.slice(start, end).join("").replace(/\n$/, "");
        if (line)
          lines.push(line);
        start = end;
      }
      const result = [];
      for (let index = 0;index < lines.length; index += 2)
        result.push(Array.from(lines.slice(index, index + 2).join(`
`)));
      return result;
    }
    function show(text, id, actor = "main", playbackId) {
      clear();
      const own = generation, chunks = pages(text);
      if (validId(playbackId)) {
        const current = playback = { id: playbackId, actor };
        syncTimer = window.setTimeout(() => {
          if (playback === current)
            clear();
        }, 1500);
        if (latestMouth)
          receiveMouth(latestMouth);
      }
      let index = 0, part = 0;
      box.hidden = !chunks.length;
      window.__stageCaption = { state: "typing", id, text, playback_id: playback?.id };
      function step() {
        if (own !== generation || stopped)
          return;
        const chars = chunks[part];
        if (!chars) {
          clear();
          return;
        }
        if (index >= chars.length) {
          if (part === chunks.length - 1) {
            window.__stageCaption.state = "holding";
            if (playback) {
              playback.tailAt = performance.now();
              finishTail();
            } else
              hideTimer = window.setTimeout(clear, 6500);
          } else {
            const readingTime = Math.max(1800, Math.min(3500, chars.length * 70 + 600));
            timer = window.setTimeout(() => {
              part++;
              index = 0;
              step();
            }, readingTime);
          }
          return;
        }
        box.textContent = chars.slice(0, ++index).join("");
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
      latestMouth = null;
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
    window.StageClient.subscribeMouth(receiveMouth);
    window.StageClient.subscribe(({ state, connected }) => {
      if (stopped)
        return;
      if (!connected) {
        if (!box.hidden)
          clear();
        return;
      }
      const id = `${state.id}:${state.at}:${validId(state.playback_id) ? state.playback_id : ""}`, age = Date.now() / 1000 - (state.at || 0);
      if (state.text === "") {
        lastId = id;
        clear();
        return;
      }
      if (state.text && age >= -2 && age < 45 && id !== lastId) {
        lastId = id;
        const actor = state.speaker === "pet" ? "pet" : "main";
        box.dataset.speaker = actor === "pet" ? "小鲸鱼" : "大鲸鱼";
        show(state.text, id, actor, state.playback_id);
      }
    });
  })();
})();
