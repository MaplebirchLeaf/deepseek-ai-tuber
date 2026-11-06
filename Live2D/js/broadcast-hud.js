/* Generated from src/stage/broadcast-hud.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/broadcast-hud.ts
  (() => {
    const root = document.getElementById("broadcast-hud");
    if (!root)
      return;
    const node = root;
    const params = new URLSearchParams(location.search), showDemo = params.get("hud_demo") === "1";
    const record = (v) => v !== null && typeof v === "object" && !Array.isArray(v) ? v : {};
    const text = (v, max) => typeof v === "string" ? v.slice(0, max) : "";
    const count = (v) => typeof v === "number" && Number.isSafeInteger(v) && v >= 0 ? v : null;
    const write = (node, value) => {
      if (node.textContent !== value)
        node.textContent = value;
    };
    function element(tag, cls, value = "") {
      const el = document.createElement(tag);
      el.className = cls;
      el.textContent = value;
      return el;
    }
    function metric(title, description) {
      const card = element("section", "bh-metric"), row = element("div", "bh-metric-row");
      const heading = element("h2", "bh-title", title), value = element("strong", "bh-value", "—");
      const simulation = element("p", "bh-simulation");
      simulation.hidden = true;
      row.append(heading, value);
      card.append(row, element("p", "bh-description", description), simulation);
      return { card, value, simulation };
    }
    const metrics = element("div", "bh-metrics");
    const food = metric("今日鱼干", "1钻=1鱼干，心意慢慢攒");
    const pendingGifts = element("p", "bh-pending");
    pendingGifts.hidden = true;
    food.card.append(pendingGifts);
    const entries = metric("今日进场", "今天来过的小伙伴（人次）");
    metrics.append(food.card, entries.card);
    const tokenCard = element("section", "bh-token");
    const tokenValue = element("strong", "bh-token-value", "—");
    tokenCard.append(element("h2", "bh-title bh-token-title", "今日消耗Token"), tokenValue);
    const moments = element("section", "bh-moments"), header = element("div", "bh-moments-header");
    const connection = element("span", "bh-connection", "等消息");
    header.append(element("h2", "bh-title", "互动时刻"), connection);
    const day = element("p", "bh-day", "今天的小热闹");
    const description = element("p", "bh-description", "每份心意，都在这里留下小泡泡");
    const recent = element("ol", "bh-recent");
    const simulated = element("p", "bh-simulation-note", showDemo ? "演练画面 · 不计入今日" : "");
    simulated.hidden = true;
    moments.append(header, day, description, simulated, recent);
    node.append(metrics, tokenCard, moments);
    const statuses = { received: "收到啦", triggered: "收到啦", cooldown: "先留在这里", failed: "刚才没接住", simulated: "演练" };
    const kinds = { gift: "小小心意", entrance: "新朋友来啦", comment: "聊聊天" };
    function numberLabel(value) {
      return value > 99999 ? new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 }).format(value) : value.toLocaleString("zh-CN");
    }
    let receiptBaseline = true, lastAcknowledgment = 0;
    const receiptSeen = new Set;
    function acknowledge(data, connected) {
      if (!connected || data.source_state !== "live") {
        receiptBaseline = true;
        return;
      }
      const items = [];
      if (Array.isArray(data.recent))
        for (const raw of data.recent.slice(0, 32)) {
          const event = record(raw), id = count(event.id), at = count(event.at), kind = text(event.kind, 20);
          if (id === null || id < 1 || at === null || at < 1 || event.simulated !== false || event.status !== "received" || event.source !== "official_companion" || event.channel !== "public_live" || !["comment", "gift", "entrance"].includes(kind))
            continue;
          items.push({ id, at, kind });
        }
      const fresh = receiptBaseline ? [] : items.filter((item) => !receiptSeen.has(item.id) && Date.now() / 1000 - item.at >= -2 && Date.now() / 1000 - item.at < 12);
      if (receiptBaseline)
        receiptSeen.clear();
      for (const item of items)
        receiptSeen.add(item.id);
      while (receiptSeen.size > 128)
        receiptSeen.delete(receiptSeen.values().next().value);
      receiptBaseline = false;
      if (!fresh.length || window.__stageReactionsEnabled !== true || Date.now() - lastAcknowledgment < 2500)
        return;
      fresh.sort((a, b) => b.at - a.at || b.id - a.id);
      const event = fresh.find((item) => item.kind === "gift") || fresh[0];
      const cast = document.getElementById("stage")?.dataset.cast;
      const recipient = cast === "main" ? "main" : cast === "both" || cast === "pet" ? "pet" : null;
      let applied = false;
      for (const frame of document.querySelectorAll(".model-frame")) {
        const actor = frame.id === "corner-pet" ? "pet" : "main";
        if (actor !== recipient || frame.getAttribute("src") === "about:blank")
          continue;
        try {
          const view = frame.contentWindow, previous = view?.__songroomGesture;
          if (!view || view.__stageReactionsEnabled === false || previous && previous.automatic !== true && Date.now() - previous.at < 2500)
            continue;
          view.__songroomGesture = { name: event.kind === "comment" ? "look" : "nod", at: Date.now(), automatic: true };
          applied = true;
        } catch {}
      }
      if (applied)
        lastAcknowledgment = Date.now();
    }
    const totals = (value) => {
      const v = record(value);
      return { fish_food: count(v.fish_food), entries: count(v.entries), unpriced_gifts: count(v.unpriced_gifts) };
    };
    const shanghaiDay = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
    let facts, expiryTimer;
    const cards = new Map, empty = element("li", "bh-empty");
    function visibleCards(data, date) {
      const selected = [], keys = new Set;
      if (Array.isArray(data.recent))
        for (const rawEvent of data.recent) {
          if (selected.length >= 2)
            break;
          const event = record(rawEvent), kind = text(event.kind, 20);
          if (!Object.prototype.hasOwnProperty.call(kinds, kind) || typeof event.simulated !== "boolean")
            continue;
          const status = text(event.status, 24), local = event.simulated === true || status === "simulated";
          if (local && !showDemo)
            continue;
          if (!local && (event.source !== "official_companion" || event.channel !== "public_live"))
            continue;
          const rawBody = typeof event.text === "string" ? event.text : "";
          if (kind === "comment" && (rawBody.startsWith("公开互动提示：") || rawBody.startsWith("公开礼物提示（数量未确认，仅表达感谢，不报数量金额）：")))
            continue;
          const rawName = text(event.username, 24).trim();
          const name = !rawName || /^[:：]+$/.test(rawName) ? "观众" : rawName;
          const body = text(event.text, 100) || kinds[kind], id = count(event.id);
          const key = `${date}:${local ? "demo" : "public"}:${id !== null && id > 0 ? id : JSON.stringify([kind, name, body])}`;
          if (keys.has(key))
            continue;
          keys.add(key);
          const card = { key, status: Object.prototype.hasOwnProperty.call(statuses, status) ? status : "unknown", local, name, body };
          if (kind === "gift") {
            const gift = record(event.gift), price = count(gift.unit_price), quantity = count(gift.quantity);
            const labels = { bubble: "泡泡心意", starlight: "星光心意", tide: "海潮心意", whale: "鲸跃心意" };
            const tier = text(gift.tier, 16);
            const priced = !local && gift.unit === "douyin_diamond" && price !== null && price > 0 && price <= 1e9 && quantity !== null && quantity > 0 && quantity <= 1e4 && count(gift.total) === price * quantity && Object.prototype.hasOwnProperty.call(labels, tier);
            card.tier = priced ? labels[tier] : "未标价";
            card.value = priced ? `${numberLabel(price)}钻 ×${numberLabel(quantity)}` : "价格未提供";
          }
          selected.push(card);
        }
      return selected;
    }
    function renderCards(values, message) {
      const keep = new Set(values.map((card) => card.key));
      for (const [key, value] of cards)
        if (!keep.has(key)) {
          value.node.remove();
          cards.delete(key);
        }
      const desired = values.map((card) => {
        const signature = JSON.stringify(card), previous = cards.get(card.key);
        if (previous?.signature === signature)
          return previous.node;
        const row = element("li", "bh-event"), line = element("div", "bh-event-line");
        row.dataset.status = card.status;
        row.dataset.simulated = String(card.local);
        line.append(element("strong", "bh-event-name", card.name), element("span", "bh-event-state", `${card.local ? "演练 · " : ""}${statuses[card.status] || "确认中"}`));
        row.append(line, element("p", "bh-event-text", card.body));
        if (card.tier !== undefined) {
          const details = element("div", "bh-gift-details");
          details.append(element("span", "bh-gift-tier", card.tier), element("span", "bh-gift-value", card.value));
          row.append(details);
        }
        previous?.node.remove();
        cards.set(card.key, { node: row, signature });
        return row;
      });
      if (!desired.length) {
        write(empty, message);
        desired.push(empty);
      }
      for (const child of Array.from(recent.children))
        if (!desired.includes(child))
          child.remove();
      desired.forEach((row, index) => {
        if (recent.children[index] !== row)
          recent.insertBefore(row, recent.children[index] || null);
      });
    }
    function render(raw) {
      const envelope = record(raw), data = envelope.code === 200 ? record(envelope.data) : {}, date = shanghaiDay();
      const current = data.date === date && data.timezone === "Asia/Shanghai";
      if (current) {
        const today = record(data.today);
        facts = {
          day: date,
          at: performance.now(),
          today: totals(today),
          simulation: totals(data.simulation),
          tokens: count(today.tokens),
          partial: today.tokens_partial === true,
          priced: data.fish_food_basis === "platform_diamond",
          cards: visibleCards(data, date)
        };
      }
      if (facts && (facts.day !== date || performance.now() - facts.at >= 60000))
        facts = undefined;
      clearTimeout(expiryTimer);
      if (facts) {
        const midnight = (Math.floor((Date.now() + 8 * 3600000) / 86400000) + 1) * 86400000 - 8 * 3600000;
        expiryTimer = window.setTimeout(() => render(null), Math.max(1, Math.min(60000 - (performance.now() - facts.at), midnight - Date.now())));
      }
      const connected = current && data.connection === "connected" && data.source_state === "live", waiting = current && data.source_state === "waiting_live";
      acknowledge(current ? data : {}, connected);
      write(connection, connected ? "开场啦" : waiting ? "等开场" : "留言有点延迟");
      moments.dataset.connection = connected ? "connected" : "disconnected";
      moments.dataset.facts = facts ? current ? "current" : "cached" : "unavailable";
      write(day, `${date.slice(5).replace("-", "/")} · 今天的小热闹`);
      const tokens = facts?.tokens ?? null;
      write(tokenValue, tokens === null ? "—" : `${facts?.partial ? "≥ " : ""}${tokens.toLocaleString("zh-CN")}`);
      for (const [view, key] of [[food, "fish_food"], [entries, "entries"]]) {
        const actual = facts?.today[key] ?? null, test = showDemo ? facts?.simulation[key] ?? null : null;
        write(view.value, actual === null ? "—" : key === "fish_food" && !facts?.priced ? "待确认" : numberLabel(actual));
        view.simulation.hidden = test === null || test === 0;
        write(view.simulation, test !== null && test > 0 ? `演练 ${numberLabel(test)}` : "");
      }
      const unpriced = facts?.today.unpriced_gifts ?? null, simulatedUnpriced = showDemo ? facts?.simulation.unpriced_gifts ?? null : null;
      pendingGifts.hidden = unpriced === null || unpriced === 0;
      write(pendingGifts, unpriced !== null && unpriced > 0 ? `${numberLabel(unpriced)}份礼物待确认` : "");
      if (simulatedUnpriced !== null && simulatedUnpriced > 0) {
        food.simulation.hidden = false;
        write(food.simulation, `演练心意 ${numberLabel(simulatedUnpriced)}份 · 价格待确认`);
      }
      simulated.hidden = !showDemo || !facts || !(facts.cards.some((card) => card.local) || (facts.simulation.fish_food || 0) > 0 || (facts.simulation.entries || 0) > 0 || (simulatedUnpriced || 0) > 0);
      renderCards(facts?.cards || [], connected ? `今天过得怎么样？
留句话，陪我们聊聊吧。` : waiting ? "小屋准备好啦，等开场。" : `这边暂时收不到留言，
等我重新连上。`);
    }
    render(null);
    const port = params.get("core_port") || "8082";
    const endpoint = `http://127.0.0.1:${/^\d{1,5}$/.test(port) && Number(port) > 0 && Number(port) <= 65535 ? port : "8082"}/broadcast/status`;
    let running = false, generation = 0, timer, request, delay = 3000;
    async function poll(own) {
      if (!running || own !== generation)
        return;
      const controller = request = new AbortController, timeout = window.setTimeout(() => controller.abort(), 1800);
      try {
        const response = await fetch(endpoint, { cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer", signal: controller.signal });
        if (!response.ok)
          throw new Error("HUD unavailable");
        const body = await response.text();
        if (body.length > 32768)
          throw new Error("HUD response too large");
        const value = JSON.parse(body);
        if (record(value).code !== 200)
          throw new Error("HUD response unavailable");
        if (!running || own !== generation)
          return;
        render(value);
        delay = 3000;
      } catch {
        if (!running || own !== generation)
          return;
        render(null);
        delay = Math.min(30000, delay * 2);
      } finally {
        clearTimeout(timeout);
        if (request === controller)
          request = undefined;
        if (running && own === generation)
          timer = window.setTimeout(() => void poll(own), delay);
      }
    }
    function stop() {
      running = false;
      generation++;
      receiptBaseline = true;
      clearTimeout(timer);
      clearTimeout(expiryTimer);
      timer = undefined;
      request?.abort();
    }
    function start() {
      if (running || document.visibilityState === "hidden")
        return;
      running = true;
      generation++;
      delay = 3000;
      render(null);
      poll(generation);
    }
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden")
        stop();
      else
        start();
    });
    window.addEventListener("pagehide", stop);
    window.addEventListener("pageshow", start);
    start();
  })();
})();
