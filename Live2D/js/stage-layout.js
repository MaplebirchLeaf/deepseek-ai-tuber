/* Generated from src/stage/stage-layout.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/stage-layout.ts
  (() => {
    const stage = document.getElementById("stage");
    const announcement = document.querySelector("#announcement p");
    const announcementBox = document.getElementById("announcement");
    const status = document.getElementById("stage-status");
    const recent = document.getElementById("recent-comment");
    const recentText = recent?.querySelector("p");
    const toast = document.getElementById("interaction-toast");
    const frames = Array.from(document.querySelectorAll(".model-frame"));
    if (!stage || !announcement || !status || !toast || !recent || !recentText)
      return;
    const stageElement = stage, statusElement = status, toastElement = toast, recentElement = recent, commentText = recentText;
    const showDemo = new URLSearchParams(location.search).get("hud_demo") === "1";
    if (!showDemo) {
      recentElement.hidden = true;
      commentText.textContent = "";
      toastElement.hidden = true;
      toastElement.textContent = "";
    }
    let settingsTimer, toastTimer, recentTimer;
    let active = false, stopped = false, recentAt = 0, settingsEpoch = 0;
    const queue = [];
    window.__stageReactionsEnabled = false;
    for (const frame of frames) {
      const url = new URL(frame.getAttribute("src") || "", location.href);
      const port = new URLSearchParams(location.search).get("stage_port");
      if (port)
        url.searchParams.set("stage_port", port);
      const fps = new URLSearchParams(location.search).get("render_fps");
      if (fps && ["15", "24", "30", "60"].includes(fps))
        url.searchParams.set("render_fps", fps);
      const textureLimit = new URLSearchParams(location.search).get("texture_limit");
      if (textureLimit && ["2048", "4096", "original"].includes(textureLimit))
        url.searchParams.set("texture_limit", textureLimit);
      frame.dataset.source = url.href;
      if (frame.getAttribute("src") !== url.href)
        frame.setAttribute("src", url.href);
    }
    function fitStage() {
      stageElement.style.transform = `scale(${Math.min(innerWidth / stageElement.offsetWidth, innerHeight / stageElement.offsetHeight)})`;
    }
    function clearToasts() {
      queue.length = 0;
      active = false;
      clearTimeout(toastTimer);
      toastElement.hidden = true;
    }
    function nextToast() {
      if (stopped || window.__stageReactionsEnabled !== true) {
        clearToasts();
        return;
      }
      let item;
      while ((item = queue.shift()) && Date.now() / 1000 - item.at > 20) {}
      if (!item) {
        active = false;
        toastElement.hidden = true;
        return;
      }
      active = true;
      toastElement.dataset.kind = item.kind;
      toastElement.textContent = `演练 · ${item.kind === "gift" ? `谢谢 ${item.username} 的 ${item.text}` : `欢迎 ${item.username} 来到直播间`}`;
      toastElement.hidden = false;
      toastTimer = window.setTimeout(nextToast, item.kind === "gift" ? 3800 : 3000);
    }
    function apply(raw) {
      const data = raw && typeof raw === "object" ? raw : {};
      const cast = data.cast === "main" || data.cast === "pet" ? data.cast : "both";
      stageElement.dataset.cast = cast;
      window.__stageReactionsEnabled = data.reactions === true;
      announcement.textContent = typeof data.announcement === "string" ? data.announcement.slice(0, 300) : "";
      if (announcementBox)
        announcementBox.hidden = !announcement.textContent;
      if (!window.__stageReactionsEnabled)
        clearToasts();
      for (const frame of frames) {
        const visible = cast === "both" || (frame.id === "corner-pet" ? cast === "pet" : cast === "main");
        const source = visible ? frame.dataset.source || "" : "about:blank";
        if (frame.getAttribute("src") !== source)
          frame.setAttribute("src", source);
        try {
          if (frame.contentWindow)
            frame.contentWindow.__stageReactionsEnabled = window.__stageReactionsEnabled;
        } catch {}
      }
      window.dispatchEvent(new Event("stage-settings"));
    }
    async function settings() {
      if (stopped)
        return;
      const own = settingsEpoch;
      try {
        const response = await fetch("./stage-settings.json", { cache: "no-store", signal: AbortSignal.timeout(1000) });
        if (response.ok) {
          const data = await response.json();
          if (!stopped && own === settingsEpoch)
            apply(data);
        }
      } catch {}
      if (!stopped && own === settingsEpoch)
        settingsTimer = window.setTimeout(() => void settings(), 1500);
    }
    function speakingActor() {
      for (const frame of frames) {
        if (frame.getAttribute("src") === "about:blank")
          continue;
        try {
          const lip = frame.contentWindow?.__songroomLipStatus;
          const actor = frame.id === "corner-pet" ? "pet" : "main";
          if (lip?.playing === true && (lip.speaker || "main") === actor)
            return actor;
        } catch {}
      }
      return;
    }
    window.StageClient.subscribe((snapshot) => {
      if (stopped)
        return;
      const counters = window.StageClient.stats;
      statusElement.dataset.stateRequests = String(counters.stateRequests);
      statusElement.dataset.mouthRequests = String(counters.mouthRequests);
      statusElement.dataset.mouthSource = counters.mouthSource;
      const speaking = speakingActor(), thinking = snapshot.state.thinking;
      statusElement.textContent = !snapshot.connected ? "这边断线了，等我一下" : thinking ? "这句让我想想…" : speaking ? `${speaking === "pet" ? "小鲸鱼" : "大鲸鱼"}在说话` : "来陪我聊会儿吧";
      stageElement.dataset.activity = !snapshot.connected ? "offline" : thinking ? "thinking" : speaking ? "speaking" : "idle";
      for (const item of snapshot.interactions) {
        if (!showDemo)
          continue;
        if (item.kind === "comment") {
          recentAt = item.at;
          commentText.textContent = `演练 · ${item.username}：${item.text}`;
          recentElement.hidden = false;
          clearTimeout(recentTimer);
          recentTimer = window.setTimeout(() => {
            recentElement.hidden = true;
          }, Math.max(0, 1e4 - (Date.now() / 1000 - item.at) * 1000));
        } else if ((item.kind === "gift" || item.kind === "entrance") && window.__stageReactionsEnabled === true) {
          if (queue.length + (active ? 1 : 0) < 5)
            queue.push(item);
        }
      }
      if (!active && queue.length)
        nextToast();
      if (recentAt && Date.now() / 1000 - recentAt >= 10)
        recentElement.hidden = true;
    });
    const musicCard = document.getElementById("music-card");
    const musicTitle = document.getElementById("music-title");
    const musicSubtitle = document.getElementById("music-subtitle");
    if (musicCard && new URLSearchParams(location.search).get("music") === "0")
      musicCard.hidden = true;
    else if (musicCard && musicTitle && musicSubtitle)
      window.StageClient.subscribeMusic((music) => {
        const playing = music?.playing === true, preparing = music?.preparing === true;
        const waiting = !!music && !!(music.queued || music.pending || music.resolving);
        const failed = music?.failed === true && !waiting && !preparing;
        musicTitle.textContent = playing ? music?.title || "这首歌正在放" : preparing ? music?.title || "在准备下一首歌" : waiting ? "在找下一首歌" : "等一首喜欢的歌";
        musicTitle.title = playing ? music?.title || "" : "";
        const label = musicCard.querySelector("small");
        if (label)
          label.textContent = failed ? "点播没接上" : preparing ? "正在准备" : playing ? music?.source === "recommendation" ? music.recommendationSource === "popular" ? "流行热歌" : "每日推荐" : "正在播放 · 点播" : "歌曲小站";
        const finding = music ? music.pending + (music.resolving ? 1 : 0) : 0;
        musicSubtitle.textContent = [
          waiting && music && music.queued ? `接下来还有 ${music.queued} 首` : "",
          finding ? `在找 ${finding} 首` : "",
          "点歌 『歌曲名』"
        ].filter(Boolean).join(" · ");
        musicCard.hidden = false;
      });
    window.addEventListener("resize", fitStage);
    window.addEventListener("pagehide", () => {
      stopped = true;
      settingsEpoch++;
      clearTimeout(settingsTimer);
      clearTimeout(recentTimer);
      clearToasts();
      recentElement.hidden = true;
    });
    window.addEventListener("pageshow", () => {
      if (stopped) {
        stopped = false;
        settingsEpoch++;
        settings();
        fitStage();
      }
    });
    fitStage();
    settings();
  })();
})();
