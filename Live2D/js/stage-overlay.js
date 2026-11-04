/* Generated from src/stage/stage-overlay.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/stage-overlay.ts
  (() => {
    const stage = document.getElementById("stage");
    const mainModel = document.getElementById("model-surface");
    if (!stage)
      return;
    const stageElement = stage;
    const layer = document.createElement("div");
    layer.className = "so-layer";
    layer.setAttribute("aria-hidden", "true");
    stage.appendChild(layer);
    const bubble = document.createElement("div");
    bubble.className = "so-bubble";
    const mind = document.createElement("span");
    mind.className = "so-mind";
    mind.textContent = "\uD83D\uDCAD";
    const bubbleText = document.createElement("span");
    bubbleText.className = "so-text";
    const dots = document.createElement("span");
    dots.className = "so-dots";
    for (let i = 0;i < 3; i++)
      dots.appendChild(document.createElement("i"));
    bubble.append(mind, bubbleText, dots);
    layer.appendChild(bubble);
    const texts = ["让我想想…", "本鱼在翻了…", "稍等，正在组织语言", "这个问题有点意思", "嗯……容我想想"];
    const emoji = ["\uD83D\uDC4F", "✨", "\uD83D\uDC99", "\uD83D\uDC1F"];
    const effects = new Map;
    let thinkingActor = "main", thinking = false, stopped = false;
    function visible(actor) {
      return stageElement.dataset.cast === "both" || stageElement.dataset.cast === actor;
    }
    function frame(actor) {
      return actor === "pet" ? document.getElementById("corner-pet") : mainModel?.querySelector("iframe") || null;
    }
    function place() {
      const model = thinkingActor === "pet" ? frame("pet") : mainModel;
      if (!model)
        return;
      const s = stageElement.getBoundingClientRect(), r = model.getBoundingClientRect();
      const k = stageElement.offsetWidth ? s.width / stageElement.offsetWidth : 1;
      const clamp = (value, size, limit) => Math.max(24, Math.min(value, Math.max(24, limit - size - 24)));
      bubble.style.left = `${Math.round(clamp((r.left - s.left + r.width * 0.63) / k, bubble.offsetWidth || 260, stageElement.offsetWidth))}px`;
      bubble.style.top = `${Math.round(clamp((r.top - s.top + r.height * 0.02) / k, bubble.offsetHeight || 80, stageElement.offsetHeight))}px`;
    }
    function setThinking(on) {
      if (on && !thinking)
        bubbleText.textContent = texts[Math.floor(Math.random() * texts.length)];
      thinking = on;
      bubble.classList.toggle("on", on);
      if (on)
        place();
    }
    function clearEffects() {
      for (const [node, timer] of effects) {
        clearTimeout(timer);
        node.remove();
      }
      effects.clear();
    }
    function addEffect(node, ms) {
      if (effects.size >= 8)
        return;
      layer.appendChild(node);
      effects.set(node, window.setTimeout(() => {
        effects.delete(node);
        node.remove();
      }, ms));
    }
    function gesture(name, actor, automatic = false) {
      try {
        const view = frame(actor)?.contentWindow;
        if (view)
          view.__songroomGesture = { name, at: Date.now(), ...automatic ? { automatic: true } : {} };
      } catch {}
    }
    function playEffect(effect) {
      if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)
        return;
      const actors = (effect.actor === "both" ? ["main", "pet"] : [effect.actor]).filter(visible);
      if (!actors.length)
        return;
      const gift = /^gift:gesture:(nod|look|tilt|bounce)$/.exec(effect.name);
      if (gift) {
        if (window.__stageReactionsEnabled === true)
          for (const actor of actors)
            gesture(gift[1], actor, true);
        return;
      }
      if (effect.name.startsWith("gesture:")) {
        for (const actor of actors)
          gesture(effect.name.slice(8), actor);
        return;
      }
      if (effect.name !== "clap")
        return;
      for (const actor of actors)
        gesture("bounce", actor);
      const clap = document.createElement("div");
      clap.className = "so-clap";
      clap.textContent = "\uD83D\uDC4F";
      clap.dataset.actor = actors[0];
      addEffect(clap, 2400);
      for (let i = 0;i < 7; i++) {
        const node = document.createElement("span");
        node.className = "so-fx";
        const actor = actors[i % actors.length];
        node.dataset.actor = actor;
        node.textContent = emoji[Math.floor(Math.random() * emoji.length)];
        node.style.left = `${(actor === "pet" ? 82 : 16) + Math.random() * 12 - 6}%`;
        node.style.top = `${80 + Math.random() * 10}%`;
        node.style.fontSize = `${28 + Math.round(Math.random() * 12)}px`;
        node.style.setProperty("--rot", `${Math.round(Math.random() * 40 - 20)}deg`);
        addEffect(node, 3000);
      }
    }
    window.StageClient.subscribe((snapshot) => {
      if (stopped)
        return;
      thinkingActor = snapshot.state.thinking_actor || "main";
      const enabled = window.__stageReactionsEnabled === true;
      setThinking(snapshot.connected && !!snapshot.state.thinking && enabled && visible(thinkingActor));
      if (!enabled) {
        clearEffects();
        return;
      }
      if (snapshot.effect)
        playEffect(snapshot.effect);
    });
    window.addEventListener("stage-settings", () => {
      if (window.__stageReactionsEnabled !== true) {
        setThinking(false);
        clearEffects();
      }
    });
    window.addEventListener("resize", place);
    window.addEventListener("pagehide", () => {
      stopped = true;
      setThinking(false);
      clearEffects();
    });
    window.addEventListener("pageshow", () => {
      stopped = false;
    });
  })();
})();
