/* Generated from src/stage/broadcast-hud.ts; run bun tools/build_stage.mjs. */
(() => {
  // src/stage/broadcast-hud.ts
  (() => {
    const root = document.getElementById("broadcast-hud");
    if (!root)
      return;
    const node = root;
    const record = (v) => v !== null && typeof v === "object" && !Array.isArray(v) ? v : {};
    const text = (v, max) => typeof v === "string" ? v.slice(0, max) : "";
    const count = (v) => typeof v === "number" && Number.isSafeInteger(v) && v >= 0 ? v : null;
    function element(tag, cls, value = "") {
      const el = document.createElement(tag);
      el.className = cls;
      el.textContent = value;
      return el;
    }
    function metric(title, description) {
      const card = element("section", "bh-metric"), row = element("div", "bh-metric-row");
      const heading = element("h2", "bh-title", title), value = element("strong", "bh-value", "待接入");
      const simulation = element("p", "bh-simulation");
      simulation.hidden = true;
      row.append(heading, value);
      card.append(row, element("p", "bh-description", description), simulation);
      return { card, value, simulation };
    }
    const metrics = element("div", "bh-metrics");
    const food = metric("今日鱼干", "互动积分，1份礼物=1鱼干");
    const entries = metric("今日进场", "人次，非当前在线");
    metrics.append(food.card, entries.card);
    const moments = element("section", "bh-moments"), header = element("div", "bh-moments-header");
    const connection = element("span", "bh-connection", "待接入");
    header.append(element("h2", "bh-title", "互动时刻"), connection);
    const day = element("p", "bh-day", "每日累计");
    const description = element("p", "bh-description", "礼物、进场与聊天的互动回执");
    const rules = element("ul", "bh-rules"), recent = element("ol", "bh-recent");
    const simulated = element("p", "bh-simulation-note", "本地模拟 · 不计入今日");
    simulated.hidden = true;
    moments.append(header, day, description, rules, simulated, recent);
    node.append(metrics, moments);
    const statuses = { received: "已收到", triggered: "已触发", cooldown: "冷却中", failed: "失败", simulated: "模拟" };
    const kinds = { gift: "礼物互动", entrance: "进场欢迎", comment: "聊天互动" };
    function numberLabel(value) {
      return value > 99999 ? new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 }).format(value) : value.toLocaleString("zh-CN");
    }
    function render(raw) {
      const envelope = record(raw), data = envelope.code === 200 ? record(envelope.data) : {};
      const connected = data.connection === "connected", today = record(data.today), simulation = record(data.simulation);
      const source = text(data.source_state, 24), waiting = source === "attached" || source === "waiting_live";
      const pending = waiting ? "待开播" : "待接入";
      connection.textContent = connected ? "已连接" : source === "attached" ? "已加载" : pending;
      moments.dataset.connection = connected ? "connected" : "disconnected";
      const date = text(data.date, 10);
      day.textContent = /^\d{4}-\d{2}-\d{2}$/.test(date) && data.timezone === "Asia/Shanghai" ? `${date.slice(5).replace("-", "/")} · 每日累计` : "每日累计";
      for (const [view, key] of [[food, "fish_food"], [entries, "entries"]]) {
        const actual = count(today[key]), test = count(simulation[key]);
        view.value.textContent = connected && actual !== null ? numberLabel(actual) : pending;
        view.simulation.hidden = test === null || test === 0;
        view.simulation.textContent = test !== null && test > 0 ? `本地模拟 ${numberLabel(test)}` : "";
      }
      rules.textContent = "";
      if (Array.isArray(data.rules))
        for (const rawRule of data.rules.slice(0, 3)) {
          const rule = record(rawRule), kind = text(rule.kind, 20);
          if (!Object.prototype.hasOwnProperty.call(kinds, kind))
            continue;
          const row = element("li", "bh-rule");
          row.append(element("span", "bh-rule-label", text(rule.label, 16) || kinds[kind]), element("span", "bh-rule-description", text(rule.description, 100)));
          if (rule.enabled !== true)
            row.append(element("small", "bh-rule-off", "未启用"));
          rules.append(row);
        }
      recent.textContent = "";
      let hasSimulation = (count(simulation.fish_food) || 0) > 0 || (count(simulation.entries) || 0) > 0;
      if (Array.isArray(data.recent))
        for (const rawEvent of data.recent.slice(0, 2)) {
          const event = record(rawEvent), kind = text(event.kind, 20);
          if (!Object.prototype.hasOwnProperty.call(kinds, kind) || typeof event.simulated !== "boolean")
            continue;
          const local = event.simulated === true, status = text(event.status, 24);
          const statusLabel = Object.prototype.hasOwnProperty.call(statuses, status) ? statuses[status] : "待确认";
          if (!connected && !local)
            continue;
          hasSimulation ||= local;
          const row = element("li", "bh-event");
          row.dataset.status = Object.prototype.hasOwnProperty.call(statuses, status) ? status : "unknown";
          row.dataset.simulated = String(local);
          const line = element("div", "bh-event-line");
          line.append(element("strong", "bh-event-name", text(event.username, 24) || "观众"), element("span", "bh-event-state", `${local ? "模拟 · " : ""}${statusLabel}`));
          row.append(line, element("p", "bh-event-text", text(event.text, 100) || kinds[kind]));
          recent.append(row);
        }
      simulated.hidden = !hasSimulation;
      if (!recent.children.length)
        recent.append(element("li", "bh-empty", connected ? "等待下一条互动" : waiting ? `桥接已加载
等待公开直播事件` : `互动通道待接入
收到后在这里留下回执`));
    }
    render(null);
    const port = new URLSearchParams(location.search).get("core_port") || "8082";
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
      clearTimeout(timer);
      timer = undefined;
      request?.abort();
    }
    function start() {
      if (running || document.visibilityState === "hidden")
        return;
      running = true;
      generation++;
      delay = 3000;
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
