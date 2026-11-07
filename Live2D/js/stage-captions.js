/* Generated from src/stage/stage-captions.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/stage-captions.ts
  (() => {
    const stage = document.getElementById("stage");
    if (!stage)
      return;
    const params = new URLSearchParams(location.search);
    const enabled = params.get("captions") !== "0";
    const measure = document.createElement("canvas").getContext?.("2d");
    window.__stageCaptions = {};
    function channel(nodeId, initialActor = "main") {
      let role = initialActor;
      const box = document.createElement("div");
      box.id = nodeId;
      box.className = "stage-caption";
      box.hidden = true;
      box.setAttribute("aria-live", "polite");
      box.setAttribute("aria-atomic", "true");
      box.dataset.actor = role;
      box.dataset.speaker = role === "pet" ? "小鲸鱼" : "大鲸鱼";
      stage.appendChild(box);
      let timer, hideTimer, demoTimer, syncTimer;
      let generation = 0, stopped = false;
      const cursors = {};
      let playback, latestMouth = null;
      const validId = (value) => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
      function diagnostic(value) {
        window.__stageCaptions[role] = value;
        if (nodeId === "stage-caption")
          window.__stageCaption = value;
      }
      diagnostic({ state: "idle" });
      function clear() {
        generation++;
        clearTimeout(timer);
        clearTimeout(hideTimer);
        clearTimeout(syncTimer);
        playback = undefined;
        box.hidden = true;
        box.textContent = "";
        box.dataset.page = "";
        diagnostic({ state: "idle" });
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
        if (data?.actors)
          data = data.actors[role] || null;
        if (stopped || !data || !validId(data.playback_id))
          return;
        if (data.speaker !== role)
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
        const chars = Array.from(text.slice(0, 2000)).slice(0, 1000), lines = [];
        const style = typeof getComputedStyle === "function" ? getComputedStyle(box) : undefined;
        const width = style ? parseFloat(style.width) - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - parseFloat(style.borderLeftWidth) - parseFloat(style.borderRightWidth) : 0;
        const spacing = style ? parseFloat(style.letterSpacing) || 0 : 0;
        if (measure && style)
          measure.font = style.font || `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const fallback = stage.dataset.layout === "clean-portrait" ? 13 : stage.dataset.captions === "dual" ? 17 : 38;
        const size = (part) => measure && width > 0 ? measure.measureText(part.join("")).width + part.length * spacing : part.reduce((sum, char) => sum + (/[\x20-\x7e]/.test(char) && !/[MW@]/.test(char) ? 0.55 : 1), 0);
        const limit = measure && width > 0 ? width : fallback;
        let start = 0;
        while (start < chars.length) {
          let end = start, pause = start;
          while (end < chars.length) {
            const char = chars[end];
            if (char === `
`) {
              end++;
              break;
            }
            const used = size(chars.slice(start, end + 1));
            if (used > limit && end > start)
              break;
            end++;
            if (used >= limit * 0.4 && /[，。！？；：、,.!?;:\s]/.test(char))
              pause = end;
          }
          if (end < chars.length && chars[end - 1] !== `
` && pause > start)
            end = pause;
          if (chars[end - 1] !== `
`)
            for (let extra = 0;extra < 2 && end < chars.length && /[，。！？；：、,.!?;:”’」』）】]/.test(chars[end]); extra++) {
              if (size(chars.slice(start, end + 1)) <= limit)
                end++;
              else {
                if (end > start + 1)
                  end--;
                break;
              }
            }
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
        let part = 0;
        box.hidden = !chunks.length;
        diagnostic({ state: "holding", id, text, playback_id: playback?.id });
        function step() {
          if (own !== generation || stopped)
            return;
          const chars = chunks[part];
          if (!chars) {
            clear();
            return;
          }
          box.textContent = chars.join("");
          box.dataset.page = chunks.length > 1 ? `${part + 1} / ${chunks.length}` : "";
          if (part === chunks.length - 1) {
            if (playback) {
              playback.tailAt = performance.now();
              finishTail();
            } else
              hideTimer = window.setTimeout(clear, 6500);
          } else {
            const readingTime = Math.max(2600, Math.min(6000, chars.length * 100 + 600));
            timer = window.setTimeout(() => {
              part++;
              step();
            }, readingTime);
          }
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
          if (enabled && params.get("caption_demo") === "1" && nodeId === "stage-caption")
            demoTimer = window.setTimeout(demo, 650);
        }
      });
      if (enabled && params.get("caption_demo") === "1" && nodeId === "stage-caption")
        demoTimer = window.setTimeout(demo, 650);
      if (enabled && params.get("caption_demo") !== "1")
        window.StageClient.subscribeMouth(receiveMouth);
      function receive(state, connected) {
        if (stopped)
          return;
        if (!connected) {
          if (!box.hidden)
            clear();
          return;
        }
        const actor = state.speaker === "pet" ? "pet" : "main";
        const last = cursors[actor] || { id: "", at: 0 };
        const id = `${state.id}:${state.at}:${validId(state.playback_id) ? state.playback_id : ""}`, age = Date.now() / 1000 - (state.at || 0);
        const order = typeof state.order === "string" && /^(0|[1-9][0-9]{0,19})$/.test(state.order) ? BigInt(state.order) : undefined;
        if (last.order !== undefined && (order === undefined || order < last.order || order === last.order && id !== last.id) || (state.at || 0) < last.at)
          return;
        cursors[actor] = { id: last.id, at: state.at || 0, order };
        if (state.text === "") {
          cursors[actor].id = id;
          clear();
          return;
        }
        if (state.text && age >= -2 && age < 45 && id !== last.id) {
          cursors[actor].id = id;
          if (role !== actor) {
            clear();
            latestMouth = null;
            role = actor;
          }
          box.dataset.actor = role;
          box.dataset.speaker = role === "pet" ? "小鲸鱼" : "大鲸鱼";
          show(state.text, id, role, state.playback_id);
        }
      }
      return { receive, clear, cursors, visibleActor: () => box.hidden ? undefined : role };
    }
    const main = channel("stage-caption"), pet = channel("stage-caption-pet", "pet");
    if (!enabled || params.get("caption_demo") === "1")
      return;
    let dual = false;
    window.StageClient.subscribe(({ state, connected }) => {
      if (!connected) {
        main.receive({}, false);
        pet.receive({}, false);
        return;
      }
      if (state.captions !== undefined) {
        if (!dual) {
          if (main.visibleActor() !== "pet" && main.cursors.pet)
            pet.cursors.pet = { ...main.cursors.pet };
          main.clear();
          dual = true;
          stage.dataset.captions = "dual";
        }
        if (state.captions.main)
          main.receive(state.captions.main, connected);
        else
          main.clear();
        if (state.captions.pet)
          pet.receive(state.captions.pet, connected);
        else
          pet.clear();
      } else {
        if (dual && state.speaker === "pet")
          pet.receive(state, connected);
        else
          main.receive(state, connected);
      }
    });
  })();
})();
