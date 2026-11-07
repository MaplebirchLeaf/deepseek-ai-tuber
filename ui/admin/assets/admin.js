/* Generated from ui/admin/src; run bun tools/build_admin.mjs. */
(() => {
  // ui/admin/src/types.ts
  var object = (value) => value !== null && typeof value === "object" && !Array.isArray(value) ? value : {};
  var string = (value, fallback = "") => typeof value === "string" ? value : fallback;
  var array = (value) => Array.isArray(value) ? value : [];

  // ui/admin/src/api.ts
  class ApiError extends Error {
    status;
    constructor(message, status) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  async function api(path, method = "GET", body, timeout = 12000) {
    if (!path.startsWith("/api/") || path.startsWith("//") || path.includes("://"))
      throw new Error("不支持的接口地址");
    const controller = new AbortController;
    const timer = window.setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(path, {
        method,
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        signal: controller.signal,
        headers: method === "GET" ? {} : { "Content-Type": "application/json", "X-Dafeiyu-Operator": "1" },
        body: body === undefined ? undefined : JSON.stringify(body)
      });
      let payload;
      try {
        payload = object(await response.json());
      } catch {
        throw new ApiError("服务返回了无法识别的响应", response.status);
      }
      if (!response.ok || payload.code !== undefined && payload.code !== 200) {
        throw new ApiError(string(payload.message) || string(payload.detail) || `操作未完成（HTTP ${response.status}）`, response.status);
      }
      return payload.data === undefined ? payload : payload.data;
    } catch (error) {
      if (error instanceof ApiError)
        throw error;
      if (error instanceof DOMException && error.name === "AbortError")
        throw new ApiError("等待服务响应超时；操作结果请刷新核对，未自动重试", 0);
      throw new ApiError("无法连接本地主控，请检查启动终端和服务状态", 0);
    } finally {
      clearTimeout(timer);
    }
  }

  // ui/admin/src/dom.ts
  function el(tag, className = "", text) {
    const node = document.createElement(tag);
    if (className)
      node.className = className;
    if (text !== undefined)
      node.textContent = text;
    return node;
  }
  function card(title, description = "") {
    const node = el("section", "card");
    node.append(el("h2", "", title));
    if (description)
      node.append(el("p", "muted card-description", description));
    return node;
  }
  function row(...children) {
    const node = el("div", "row");
    node.append(...children);
    return node;
  }
  function grid(...children) {
    const node = el("div", "grid");
    node.append(...children);
    return node;
  }
  function note(text) {
    return el("p", "note", text);
  }
  function output(label = "操作结果") {
    const node = el("pre", "result");
    node.setAttribute("aria-label", label);
    node.textContent = "尚未执行操作。";
    return node;
  }
  function showResult(node, value) {
    node.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  }
  var fieldSequence = 0;
  function field(labelText, input, help = "") {
    input.setAttribute("aria-label", labelText);
    const node = el("label", "field");
    node.append(el("span", "field-label", labelText), input);
    if (help) {
      const description = el("span", "field-help", help);
      description.id = `field-help-${++fieldSequence}`;
      input.setAttribute("aria-describedby", description.id);
      node.append(description);
    }
    return node;
  }
  function input(label, value = "", type = "text", help = "") {
    const node = el("input");
    node.type = type;
    node.value = value;
    if (type === "password")
      node.autocomplete = "new-password";
    return { wrapper: field(label, node, help), input: node };
  }
  function select(label, values, value = "") {
    const node = el("select");
    for (const [key, text] of Object.entries(values)) {
      const option = el("option", "", text);
      option.value = key;
      node.append(option);
    }
    node.value = value;
    return { wrapper: field(label, node), input: node };
  }
  function button(text, action, kind = "secondary") {
    const node = el("button", `button ${kind}`, text);
    node.type = "button";
    node.addEventListener("click", async () => {
      if (node.disabled || node.dataset.busy === "1")
        return;
      node.dataset.busy = "1";
      node.disabled = true;
      try {
        await action();
      } finally {
        delete node.dataset.busy;
        if (node.isConnected)
          node.disabled = node.dataset.disabled === "1";
      }
    });
    return node;
  }
  function setDisabled(node, disabled) {
    node.dataset.disabled = disabled ? "1" : "0";
    node.disabled = disabled || node.dataset.busy === "1";
  }
  function link(text, href) {
    const node = el("a", "button secondary", text);
    node.href = href;
    node.target = "_blank";
    node.rel = "noopener noreferrer";
    return node;
  }

  // ui/admin/src/state.ts
  var blocked = new Set(["__proto__", "constructor", "prototype"]);
  function getPath(value, path) {
    let current = value;
    for (const key of path) {
      if (!current || typeof current !== "object" || Array.isArray(current))
        return;
      current = current[key];
    }
    return current;
  }
  function setPath(value, path, next) {
    if (!path.length || path.some((key) => blocked.has(key)))
      throw new Error("配置路径无效");
    let current = value;
    for (const key of path.slice(0, -1)) {
      const previous = current[key];
      if (!previous || typeof previous !== "object" || Array.isArray(previous))
        current[key] = {};
      current = current[key];
    }
    current[path[path.length - 1]] = next;
  }
  function parseObject(text) {
    const value = JSON.parse(text);
    if (!value || typeof value !== "object" || Array.isArray(value))
      throw new Error("配置必须是 JSON 对象");
    function validate(item) {
      if (!item || typeof item !== "object")
        return;
      for (const [key, child] of Object.entries(item)) {
        if (blocked.has(key))
          throw new Error("配置包含不允许的字段");
        validate(child);
      }
    }
    validate(value);
    return value;
  }

  class ConfigDraft {
    value = {};
    revision = "";
    baseline = "{}";
    secrets = new Map;
    get dirty() {
      return this.secrets.size > 0 || JSON.stringify(this.value) !== this.baseline;
    }
    load(snapshot, force = false) {
      if (this.dirty && !force)
        throw new Error("有未保存的配置，已保留草稿");
      if (typeof snapshot.revision !== "string" || !snapshot.config || typeof snapshot.config !== "object" || Array.isArray(snapshot.config)) {
        throw new Error("配置响应格式无效");
      }
      this.value = structuredClone(snapshot.config);
      this.revision = snapshot.revision;
      this.baseline = JSON.stringify(this.value);
      this.secrets.clear();
    }
    change(path, value) {
      setPath(this.value, path, value);
    }
    changeSecret(path, value) {
      if (!path.length || path.some((key) => blocked.has(key)))
        throw new Error("配置路径无效");
      const key = JSON.stringify(path);
      if (value === undefined)
        this.secrets.delete(key);
      else
        this.secrets.set(key, { path: [...path], value: structuredClone(value) });
    }
    hasPendingSecret(path) {
      return this.secrets.has(JSON.stringify(path));
    }
    replace(value) {
      for (const [key, pending] of this.secrets) {
        if (JSON.stringify(getPath(value, pending.path)) !== JSON.stringify(getPath(this.value, pending.path)))
          this.secrets.delete(key);
      }
      this.value = structuredClone(value);
    }
    saved(snapshot) {
      this.load(snapshot, true);
    }
    payload() {
      const config = structuredClone(this.value);
      for (const pending of this.secrets.values())
        setPath(config, pending.path, structuredClone(pending.value));
      return { revision: this.revision, config };
    }
  }
  function runtimeLabel(value) {
    if (!value || typeof value !== "object")
      return "核心未连接";
    const mode = value.mode;
    return { running: "运行中", paused: "已暂停生成", estopped: "紧急停止" }[String(mode)] || "状态未知";
  }
  function formatBytes(value) {
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0)
      return "—";
    if (value < 1024)
      return `${value} B`;
    if (value < 1048576)
      return `${(value / 1024).toFixed(1)} KiB`;
    if (value < 1073741824)
      return `${(value / 1048576).toFixed(1)} MiB`;
    return `${(value / 1073741824).toFixed(1)} GiB`;
  }

  // ui/admin/src/forms.ts
  function bound(ctx, label, path, settings = {}) {
    const { kind = "text" } = settings;
    const saved = getPath(ctx.draft.value, path);
    const value = saved === undefined ? settings.fallback : saved;
    let control;
    if (settings.options) {
      control = el("select");
      for (const [key, title] of Object.entries(settings.options)) {
        const option = el("option", "", title);
        option.value = key;
        control.append(option);
      }
      if (value !== undefined && !Object.prototype.hasOwnProperty.call(settings.options, String(value))) {
        const option = el("option", "", `当前：${String(value)}`);
        option.value = String(value);
        control.append(option);
      }
      control.value = string(value);
    } else if (kind === "textarea") {
      control = el("textarea");
      control.rows = settings.rows || 4;
      control.value = string(value);
    } else {
      control = el("input");
      control.type = kind === "checkbox" ? "checkbox" : kind.startsWith("secret") ? "password" : kind === "number" ? "number" : "text";
      if (kind === "checkbox")
        control.checked = value === true;
      else if (kind.startsWith("secret")) {
        control.value = "";
        const configured = Array.isArray(value) ? value.some((item) => typeof item === "string" && item.length > 0) : !!value;
        control.placeholder = ctx.draft.hasPendingSecret(path) ? "有待保存的新凭据（不再次显示）" : configured ? "已配置；留空保持原值" : "尚未配置";
        control.autocomplete = "new-password";
      } else
        control.value = value === undefined || value === null ? "" : String(value);
      if (settings.min !== undefined)
        control.min = String(settings.min);
      if (settings.max !== undefined)
        control.max = String(settings.max);
      if (settings.step)
        control.step = settings.step;
    }
    const node = field(label, control, settings.help || "");
    if (kind === "checkbox")
      node.classList.add("check-field");
    control.addEventListener("input", () => {
      if (kind.startsWith("secret")) {
        ctx.draft.changeSecret(path, !control.value ? undefined : kind === "secret-list" ? [control.value] : control.value);
        ctx.changed();
        return;
      }
      const next = kind === "checkbox" ? control.checked : kind === "number" ? control.value === "" ? null : Number(control.value) : control.value;
      ctx.draft.change(path, next);
      ctx.changed();
    });
    return node;
  }

  // ui/admin/src/views/runtime.ts
  var RUNTIME_ACTIONS = [["resume", "恢复生成"], ["pause", "暂停生成"], ["clear_chat", "清理聊天队列"], ["estop", "紧急停止"], ["reset", "复位到暂停"]];
  function controls(ctx) {
    const node = el("div", "row controls");
    for (const [action, label] of RUNTIME_ACTIONS) {
      const item = button(label, async () => {
        await ctx.task(() => api("/api/runtime/control", "POST", { action }), `${label}指令已处理`);
        await ctx.refreshStatus();
      }, action === "estop" ? "danger" : "secondary");
      const update = () => {
        const mode = ctx.runtime?.mode;
        const circuits = object(ctx.runtime?.provider_circuit_open);
        const recoverable = mode === "running" && (circuits.main === true || circuits.pet === true);
        setDisabled(item, !mode || { resume: mode !== "paused" && !recoverable, pause: mode !== "running", clear_chat: mode === "estopped", estop: mode === "estopped", reset: mode !== "estopped" }[action]);
      };
      update();
      ctx.refreshers.push(async () => update());
      node.append(item);
    }
    return node;
  }
  function overviewPage(ctx) {
    const root = el("div", "page-stack");
    const overview = card("运行总览", "Rust 核心负责对话、调度和记忆；Go 管理进程，原媒体能力负责语音与播放。");
    const state = el("strong", "large-status");
    state.id = "runtime-state";
    const pending = el("span", "muted");
    const metrics = el("div", "metrics");
    const livePause = el("p", "badge warning");
    livePause.setAttribute("role", "status");
    livePause.hidden = true;
    const providerHealth = el("p", "badge warning");
    providerHealth.setAttribute("role", "status");
    providerHealth.hidden = true;
    overview.append(row(state, pending), livePause, providerHealth, controls(ctx), metrics);
    const usageCard = card("Token 用量", "输入与输出详情保留在管理面板，直播画面显示今日合计。按接口实际回执统计。");
    const usageMetrics = el("div", "metrics");
    const usageNote = el("p", "muted");
    usageCard.append(usageMetrics, usageNote);
    const processes = card("能力进程", "只有本主控拥有或已核验接管的进程才会被停止。");
    const processRows = el("div", "process-list");
    processes.append(processRows, row(button("启动能力链", async () => {
      if (ctx.dirty()) {
        ctx.notice("请先保存配置，再启动能力链。", "info");
        return;
      }
      await ctx.task(() => api("/api/process", "POST", { action: "start" }, 60000), "能力链启动请求已完成");
      await ctx.refreshStatus();
    }, "primary"), button("停止能力链", async () => {
      await ctx.task(() => api("/api/process", "POST", { action: "stop" }, 60000), "能力链已停止");
      await ctx.refreshStatus();
    }), button("重启能力链", async () => {
      if (ctx.dirty()) {
        ctx.notice("请先保存配置，再重新运行核心。", "info");
        return;
      }
      await ctx.task(() => api("/api/process", "POST", { action: "restart" }, 60000), "能力链重启请求已完成");
      await ctx.refreshStatus();
    })));
    const memory = card("记忆继续留在原数据库", "切换管理界面不会新建角色记忆库。完整成功问答、角色资料和媒体索引仍由原项目保存。");
    memory.append(row(button("查看记忆与备份", () => ctx.navigate("memory"))), note("换机先导出角色资料和数据库，模型、音频、视频原文件按原目录单独迁移。"));
    const boundary = card("当前接入状态");
    boundary.append(el("p", "", "《深空当铺》已接入；真实弹幕与礼物反馈正在打磨。DSH、社区自主浏览和 QQ 尚未接入。"));
    root.append(overview, usageCard, processes, grid(memory, boundary));
    const update = async () => {
      state.textContent = runtimeLabel(ctx.runtime);
      const runtime = ctx.runtime || {};
      const circuits = object(runtime.provider_circuit_open);
      const blocked = [["main", "大鲸鱼"], ["pet", "小鲸鱼"]].filter(([key]) => circuits[key] === true).map(([, label]) => label);
      const retry = object(runtime.provider_retry_after_seconds);
      const waits = [retry.main, retry.pet].filter((value) => typeof value === "number" && Number.isFinite(value) && value > 0);
      const recovery = runtime.mode === "running" ? `正在短暂冷却${waits.length ? `，约 ${Math.ceil(Math.max(...waits))} 秒后尝试恢复` : "，到期后尝试恢复"}。` : "当前已暂停，不会自动恢复生成。";
      providerHealth.hidden = blocked.length === 0;
      providerHealth.textContent = blocked.length === 0 ? "" : `${blocked.join("、")}连续模型异常，${recovery}也可检查服务后点「恢复生成」手动重试；各角色独立处理，礼物与进场保留短接待。`;
      livePause.hidden = runtime.public_source_state !== "live" || runtime.mode === "running";
      livePause.textContent = runtime.mode === "estopped" ? "平台已开播，AI处于紧急停止。先排除问题，再复位并恢复生成。" : "平台已开播，AI回复已暂停。恢复生成后才会说话、回复观众和处理点歌。";
      pending.textContent = ctx.runtime ? `待处理 ${runtime.pending ?? 0} / ${runtime.max_pending ?? "—"}` : "启动后可查看聊天队列";
      metrics.replaceChildren();
      for (const [label, value] of [["运行模式", runtimeLabel(ctx.runtime)], ["最小间隔", ctx.runtime ? `${runtime.min_interval_seconds ?? "—"} 秒` : "—"], ["拒绝请求", String(runtime.rejected_count ?? "—")]]) {
        const metric = el("div", "metric");
        metric.append(el("span", "muted", label), el("strong", "", value));
        metrics.append(metric);
      }
      const usage = object(runtime.token_usage);
      usageMetrics.replaceChildren();
      const number = (value) => typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString("zh-CN") : "—";
      for (const [label, key] of [["本次运行", "session"], ["今日累计", "today"]]) {
        const totals = object(usage[key]);
        const unknown = typeof totals.unknown_responses === "number" ? totals.unknown_responses : 0;
        const measured = typeof totals.measured_responses === "number" ? totals.measured_responses : 0;
        const partial = unknown > 0 || key === "today" && usage.today_partial === true;
        const metric = el("div", "metric");
        const reported = (value) => usage.available !== true || unknown > 0 && measured === 0 ? "—" : `${partial ? "≥ " : ""}${number(value)}`;
        const total = reported(totals.total_tokens);
        metric.append(el("span", "muted", label), el("strong", "", `${total} tokens`), el("span", "muted", `输入 ${reported(totals.input_tokens)} · 输出 ${reported(totals.output_tokens)}`), el("span", "muted", `已回报 ${number(totals.measured_responses)} 次 · 用量未回报 ${number(totals.unknown_responses)} 次`));
        usageMetrics.append(metric);
      }
      usageNote.textContent = usage.available === true ? "今日按北京时间累计并保存；本次随核心重启重新计数。仅包含启用统计后的接口回执，缺失部分不作零用量，金额以服务商账单为准。" : "启动核心后查看用量；统计暂不可用时保留“—”，不显示为零消耗。";
      processRows.replaceChildren();
      const children = object(ctx.status.children);
      for (const [key, label] of [["worker", "管理能力服务"], ["core", "Rust 主播核心"], ["stage", "Live2D 画面服务"]]) {
        const process = object(children[key]);
        const item = el("div", "process-row");
        item.append(el("span", "", label), el("span", process.running === true ? "badge good" : "badge neutral", process.running === true ? `运行中 · PID ${process.pid ?? "—"}` : process.running === false ? "未运行" : "状态未取得"));
        processRows.append(item);
      }
    };
    ctx.refreshers.push(update);
    update();
    return root;
  }
  function chatPage(ctx) {
    const root = el("div", "page-stack");
    const history = card("对话记录", "读取原数据库的最近记录；此窗口的显示上限不会删除角色记忆。");
    const messages = el("div", "chat-history");
    messages.setAttribute("role", "log");
    messages.setAttribute("aria-label", "主播聊天记录");
    const connection = el("p", "muted", "正在读取记录…");
    history.append(messages, connection);
    const composer = card("人工输入");
    const name = input("显示名称", string(object(ctx.draft.value.talk).username, "主人"));
    const type = select("消息处理方式", { comment: "对话（调用已配置模型）", reread: "直接语音播报（不调用模型）", reread_top_priority: "优先语音播报", tuning: "原调教入口" }, "comment");
    const text = el("textarea");
    text.rows = 4;
    text.placeholder = "输入内容。Ctrl / Command + Enter 发送。";
    const send = async () => {
      if (!text.value.trim()) {
        ctx.notice("请输入消息内容。", "info");
        return;
      }
      const result = await ctx.task(() => api("/api/chat", "POST", { type: type.input.value, data: { username: name.input.value || "主人", content: text.value } }), "消息已交给原处理队列");
      if (result !== undefined) {
        text.value = "";
        await refresh();
      }
    };
    text.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        send();
      }
    });
    composer.append(grid(name.wrapper, type.wrapper), field("消息内容", text), row(button("发送消息", send, "primary")), controls(ctx));
    const settings = el("details");
    settings.append(el("summary", "", "聊天设置"));
    settings.append(grid(bound(ctx, "后台显示聊天回显", ["talk", "show_chat_log"], { kind: "checkbox" }), bound(ctx, "默认显示名称", ["talk", "username"])));
    composer.append(settings);
    root.append(history, composer);
    let previous = "";
    async function refresh() {
      try {
        const data = object(await api("/api/records?kind=chat&limit=100"));
        if (!messages.isConnected)
          return;
        const entries = array(data.items), signature = JSON.stringify(entries);
        if (signature !== previous) {
          const atBottom = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 80;
          previous = signature;
          messages.replaceChildren();
          for (const raw of entries) {
            const item = object(raw), entry = el("article", item.avatar ? "chat-entry assistant" : "chat-entry");
            entry.append(row(el("strong", "", string(item.name, "消息")), el("time", "muted", string(item.stamp))), el("p", "chat-content", Array.isArray(item.content) ? item.content.map((value) => string(value)).join(`
`) : string(item.content)));
            messages.append(entry);
          }
          if (!entries.length)
            messages.append(el("p", "empty", "还没有聊天记录。发送消息后，原核心的实际回显会出现在这里。"));
          if (atBottom)
            messages.scrollTop = messages.scrollHeight;
        }
        connection.textContent = "历史已连接 · 最多显示最近 100 条";
      } catch (error) {
        connection.textContent = error instanceof Error ? error.message : "记录读取失败";
      }
    }
    ctx.refreshers.push(refresh);
    return root;
  }

  // ui/admin/src/views/settings.ts
  function brainPage(ctx) {
    const root = el("div", "page-stack");
    const provider = card("主模型接口", "两只鲸鱼继续使用各自人设与记忆，共用接口。查询模型列表不会生成回复。");
    const list = el("datalist");
    list.id = "model-options";
    const model = bound(ctx, "模型 ID", ["chatgpt", "model"]);
    model.querySelector("input")?.setAttribute("list", list.id);
    provider.append(grid(bound(ctx, "对话处理方式", ["chat_type"], { options: { chatgpt: "兼容 API 模型", reread: "离线复读", none: "不自动回复" } }), bound(ctx, "API 地址", ["openai", "api"]), bound(ctx, "API Key", ["openai", "api_key"], { kind: "secret-list" }), model, bound(ctx, "最大输出 token", ["chatgpt", "max_tokens"], { kind: "number", min: 1, max: 32768 }), bound(ctx, "每次启动请求上限", ["chatgpt", "request_limit"], {
      kind: "number",
      min: 0,
      max: 1000,
      help: "0 不设次数上限；速率与急停仍生效。"
    })), list, row(button("查询已保存接口的模型列表", async () => {
      if (ctx.dirty()) {
        ctx.notice("请先保存接口配置，再查询模型列表。", "info");
        return;
      }
      const result = await ctx.task(() => api("/api/providers/models", "POST", {}));
      if (result === undefined)
        return;
      const payload = object(result), entries = array(payload.models || payload.data || result);
      list.replaceChildren();
      for (const item of entries) {
        const option = el("option");
        option.value = typeof item === "string" ? item : string(object(item).id);
        if (option.value)
          list.append(option);
      }
      ctx.notice(`找到 ${list.children.length} 个模型，输入框可直接选择或填写。`, "success");
    })));
    root.append(provider);
    const backup = card("备用模型接口", "主接口故障时使用独立的备用地址、模型和 Key，不会把主 Key 发给备用服务。");
    backup.append(grid(bound(ctx, "接口切换方式", ["llm_failover", "mode"], {
      fallback: "off",
      options: {
        off: "仅使用主接口",
        auto: "主接口故障时自动备用",
        backup: "优先使用备用接口"
      },
      help: "先填写备用 Key 再启用。自动模式每轮最多切换一次；优先备用不会请求主接口。"
    }), bound(ctx, "备用 API 地址", ["llm_failover", "api"], { fallback: "https://api.deepseek.com" }), bound(ctx, "备用模型 ID", ["llm_failover", "model"], { fallback: "deepseek-flash" }), bound(ctx, "备用 API Key", ["llm_failover", "api_key"], {
      kind: "secret",
      help: "请在本机填写 DeepSeek 官方 Key；留空保留已保存的值。两套密钥独立保存。"
    })), note("新版能力链载入后，接口地址、Key、模型与切换方式在下一次请求生效，正在进行的请求不被打断。声音、人设等其它设置仍按各自提示生效。"));
    root.append(backup);
    const actors = grid();
    for (const [section, label] of [["chatgpt", "大鲸鱼"], ["small_character", "小鲸鱼"]]) {
      const actor = card(`${label} · 人设与记忆`, section === "small_character" ? "独立模型会话、人设与记忆，复用上方接口；由原调度器协调发言。QQ尚未接入。" : "当前主讲与游戏操作角色；历史以角色、渠道和会话 ID 隔离。");
      if (section === "small_character")
        actor.append(grid(bound(ctx, "启用小鲸鱼独立自主大脑", [section, "autonomy", "enabled"], { kind: "checkbox" }), bound(ctx, "自主发言最短间隔（秒）", [section, "autonomy", "interval_seconds"], { kind: "number", min: 1, max: 300, fallback: 45 })));
      actor.append(grid(bound(ctx, "角色名称", [section, "name"], { fallback: label }), bound(ctx, "角色 ID", [section, "character_id"], { fallback: section === "chatgpt" ? "main" : "pet", help: "改变 ID 会切换历史查询范围，请保留原值。" }), bound(ctx, "渠道 ID", [section, "channel"], { fallback: "live", help: "保留原渠道才能继续读取对应历史。" })), bound(ctx, `${label}人设`, [section, "preset"], { kind: "textarea", rows: 6 }), grid(bound(ctx, "启用上下文记忆", [section, "memory", "enabled"], { kind: "checkbox", fallback: true }), bound(ctx, "重启后恢复记忆", [section, "memory", "persist"], { kind: "checkbox", fallback: false }), bound(ctx, "上下文轮数", [section, "memory", "max_turns"], { kind: "number", fallback: 12, min: 1, max: 50 })), bound(ctx, "长期记忆词库", [section, "memory", "facts"], {
        kind: "textarea",
        rows: 5,
        help: "人工维护已确认的事实。窗口轮数不会删除已入库历史。"
      }));
      const replies = el("textarea");
      replies.rows = 4;
      const bufferKey = `${section}.quick_replies`;
      replies.value = ctx.fieldBuffers.get(bufferKey) ?? JSON.stringify(object(getPath(ctx.draft.value, [section, "memory", "quick_replies"])), null, 2);
      const error = el("span", "field-error");
      if (ctx.invalidFields.has(bufferKey))
        error.textContent = "此处有尚未应用的无效 JSON，草稿已保留。";
      replies.addEventListener("input", () => {
        try {
          const parsed = parseObject(replies.value);
          ctx.draft.change([section, "memory", "quick_replies"], parsed);
          error.textContent = "";
          ctx.invalidFields.delete(bufferKey);
          ctx.fieldBuffers.delete(bufferKey);
        } catch {
          ctx.fieldBuffers.set(bufferKey, replies.value);
          ctx.invalidFields.add(bufferKey);
          error.textContent = "请输入触发词与回答的 JSON 对象；当前无效内容未应用。";
        }
        ctx.changed();
      });
      actor.append(field("快捷回答 JSON", replies, "精确匹配整句；留空对象 {} 即不启用。"), error);
      actors.append(actor);
    }
    root.append(actors);
    return root;
  }
  function advancedPage(ctx) {
    const root = card("完整配置", "所有原平台、供应商和可选功能均保留。未知字段原样合并；接口凭据以占位符显示。");
    root.append(note("占位值 __DAFEIYU_KEEP_SECRET__ 表示保留已保存凭据。不要删掉它来“脱敏”；后台不会返回当前密钥。"));
    root.append(note("database.path 是当前受保护数据库的位置，不能在此切换。先将记忆包恢复到新目录，再用生成的 profile.json 明确启动；当前记忆库继续保留。"));
    const editor = el("textarea", "json-editor");
    editor.rows = 26;
    editor.spellcheck = false;
    editor.value = ctx.rawBuffer ?? JSON.stringify(ctx.draft.value, null, 2);
    const error = el("p", "field-error");
    editor.addEventListener("input", () => {
      ctx.rawBuffer = editor.value;
      try {
        ctx.draft.replace(parseObject(editor.value));
        ctx.rawInvalid = false;
        error.textContent = "";
      } catch (failure) {
        ctx.rawInvalid = true;
        error.textContent = failure instanceof Error ? failure.message : "JSON 无效";
      }
      ctx.changed(true);
    });
    root.append(field("配置 JSON", editor), error);
    root.append(row(button("格式化 JSON", () => {
      try {
        const value = parseObject(editor.value);
        editor.value = JSON.stringify(value, null, 2);
        ctx.draft.replace(value);
        ctx.rawBuffer = editor.value;
        ctx.rawInvalid = false;
        error.textContent = "";
        ctx.changed(true);
      } catch (failure) {
        ctx.notice(failure instanceof Error ? failure.message : "JSON 无效", "error");
      }
    })));
    return root;
  }
  function speechSettings(ctx) {
    const root = card("声音服务", "由原 Python TTS 和播放器处理，管理界面不创建另一套声音队列。");
    root.append(grid(bound(ctx, "主讲语音服务", ["audio_synthesis_type"], { options: { "edge-tts": "Edge 免费语音", fish_audio: "Fish Audio", test_tone: "本地测试音", none: "不合成" } }), bound(ctx, "Edge 音色", ["edge-tts", "voice"]), bound(ctx, "语速", ["edge-tts", "rate"]), bound(ctx, "音量", ["edge-tts", "volume"]), bound(ctx, "Edge 代理（可留空）", ["edge-tts", "proxy"]), bound(ctx, "Edge 边收边播", ["edge-tts", "streaming"], { kind: "checkbox", fallback: false })));
    root.append(note("Edge 边收边播同时用于选择 Edge 的小鲸鱼，保留各自音色。需要当前锁定的 Edge 7.3.1 和 FFmpeg；保存后重新运行核心生效。"));
    const fish = el("details");
    fish.append(el("summary", "", "Fish Audio 设置"));
    fish.append(grid(bound(ctx, "Fish Key", ["fish_audio", "api_key"], { kind: "secret" }), bound(ctx, "音色 reference_id", ["fish_audio", "reference_id"]), bound(ctx, "Fish 模型", ["fish_audio", "model"], { options: { "s2.1-pro-free": "s2.1-pro-free（免费开发型号）" } }), bound(ctx, "Fish 语速", ["fish_audio", "speed"], { kind: "number", min: 0.5, max: 2, step: ".05" }), bound(ctx, "Fish 边收边播", ["fish_audio", "streaming"], { kind: "checkbox", fallback: false }), bound(ctx, "Fish 延迟模式", ["fish_audio", "latency"], { options: { normal: "普通", balanced: "平衡", low: "低延迟" }, fallback: "normal" })));
    fish.append(note("边收边播复用原播放器，适合直播短回复；整段台词审核后才播放。保存后重启能力链生效，关闭即可恢复完整文件播放。"));
    root.append(fish);
    const pet = el("details");
    pet.append(el("summary", "", "小鲸鱼声音资料"));
    pet.append(grid(bound(ctx, "小角色语音服务", ["small_character", "speech", "provider"]), bound(ctx, "小角色音色", ["small_character", "speech", "voice"])));
    root.append(pet, note("试听会使用已保存的主讲语音服务；测试音不联网，在线 TTS 会向当前服务发送试听文本。"));
    const speech = el("textarea");
    speech.rows = 2;
    speech.value = "大家好，我是大鲸鱼。这是一段本地语音测试。";
    const result = output("试听结果");
    root.append(field("试听文本", speech), row(button("试听当前已保存音色", async () => {
      if (ctx.dirty()) {
        ctx.notice("请先保存声音配置，并重新运行核心。", "info");
        return;
      }
      const value = await ctx.task(() => api("/api/speech", "POST", { content: speech.value, username: "本地试听" }));
      if (value !== undefined)
        showResult(result, value);
    })), result);
    return root;
  }

  // ui/admin/src/views/safety.ts
  function termList(ctx, label, key, help) {
    const input = el("textarea");
    input.rows = 6;
    input.spellcheck = false;
    input.value = array(getPath(ctx.draft.value, ["content_safety", key])).filter((value) => typeof value === "string").join(`
`);
    input.addEventListener("input", () => {
      ctx.draft.change(["content_safety", key], input.value.split(/\r?\n/).map((value) => value.trim()).filter(Boolean));
      ctx.changed();
    });
    return field(label, input, help);
  }
  function contentSafetyPage(ctx) {
    const root = el("div", "page-stack");
    const rules = card("共用防护规则", "大鲸鱼与小鲸鱼共用同一套直播内容防护规则。保存后重新运行核心生效。");
    rules.append(note("账号密钥/内部资料硬禁默认启用，不由白名单解除。大鲸鱼、小鲸鱼、DeepSeek 和 AI 身份可以正常谈论。"));
    const lists = card("黑白名单", "一行一个词或短语，空行会忽略；留空表示不添加自定义词条。");
    lists.append(termList(ctx, "私人词（硬禁）", "private_terms", "补充不可公开的私人词或内部资料名称，始终优先于白名单。无需在此填写账号密钥，已有硬禁防护。"), grid(termList(ctx, "普通黑名单（软禁）", "blocked_terms", "补充不希望公开的词或短语；白名单可纠正这类词条的误判。"), termList(ctx, "白名单（仅软禁例外）", "allowed_terms", "仅解除普通黑名单的误判，不能解除私人词、账号密钥或内部资料的硬禁。")));
    root.append(rules, lists);
    return root;
  }

  // ui/admin/src/views/stage.ts
  function stagePage(ctx) {
    const root = el("div", "page-stack");
    const display = card("直播画面", "保存公告、出镜角色和自动反馈后，画面会读取新设置。");
    display.append(grid(bound(ctx, "出镜角色", ["stage", "cast"], { options: { main: "仅大鲸鱼", pet: "仅小鲸鱼", both: "两个一起" } }), bound(ctx, "直播公告", ["stage", "announcement"]), bound(ctx, "自动表情与状态反馈", ["stage", "reactions"], { kind: "checkbox" })));
    const links = object(ctx.status.links);
    const portrait = string(links.portrait, "http://127.0.0.1:12345/Live2D/stage-portrait.html");
    const landscape = string(links.landscape, "http://127.0.0.1:12345/Live2D/stage-landscape.html");
    display.append(row(link("打开竖屏画面", portrait), link("打开横屏画面", landscape), link("打开角色控制画面", string(links.model, "http://127.0.0.1:12345/Live2D/index.html?model=DeepSeekChan"))));
    const preview = el("div", "stage-preview");
    const previewButton = button("在此显示横屏预览", () => {
      if (preview.childElementCount) {
        preview.replaceChildren();
        previewButton.textContent = "在此显示横屏预览";
        return;
      }
      const frame = el("iframe");
      frame.src = landscape;
      frame.title = "双角色横屏画面预览";
      frame.loading = "lazy";
      preview.append(frame);
      previewButton.textContent = "关闭此处预览";
    });
    display.append(row(previewButton), preview);
    const controls = card("角色动作与表情", "手动控制优先；恢复模型默认后交回自动表演。");
    const status = el("p", "muted", "正在读取本机角色清单…");
    const actor = select("控制角色", { main: "大鲸鱼", pet: "小鲸鱼" }, "main");
    const expression = select("表情", {}), motion = select("动作", {});
    const performance = select("状态表演", { welcome: "欢迎", happy: "开心", confused: "疑惑", sad: "失落" }, "welcome");
    let catalogs = {};
    const buttons = [];
    const send = async (kind, name = "") => {
      await ctx.task(() => api("/api/stage/control", "POST", { actor: actor.input.value, kind, name }), "控制已发送，请在角色画面查看");
    };
    for (const [label, kind, source] of [["应用表情", "expression", expression.input], ["取消表情", "clear", expression.input], ["播放动作", "motion", motion.input], ["预览状态", "performance", performance.input]]) {
      buttons.push(button(label, () => send(kind, source.value)));
    }
    const reset = button("恢复模型默认", () => send("reset"));
    controls.append(status, grid(actor.wrapper, expression.wrapper, motion.wrapper, performance.wrapper), row(...buttons, reset));
    function selectActor() {
      const catalog = catalogs[actor.input.value];
      for (const [control, key] of [[expression.input, "expressions"], [motion.input, "motions"]]) {
        control.replaceChildren();
        for (const item of array(catalog?.[key])) {
          const name = string(object(item).name);
          if (!name)
            continue;
          const option = el("option", "", name);
          option.value = name;
          control.append(option);
        }
      }
      const available = !!catalog && !catalog.error;
      status.textContent = available ? `${actor.input.selectedOptions[0]?.textContent || ""}：${expression.input.options.length} 个表情、${motion.input.options.length} 个动作。` : string(catalog?.error, "角色素材尚未就绪。");
      for (const [index, item] of buttons.entries()) {
        const empty = index < 2 ? !expression.input.options.length : index === 2 ? !motion.input.options.length : false;
        setDisabled(item, !available || empty);
      }
      setDisabled(reset, !available);
    }
    selectActor();
    actor.input.addEventListener("change", selectActor);
    controls.append(row(button("刷新角色清单", async () => {
      const result = await ctx.task(() => api("/api/models/catalog"));
      if (result) {
        catalogs = result;
        selectActor();
      }
    })));
    api("/api/models/catalog").then((result) => {
      if (controls.isConnected) {
        catalogs = result;
        selectActor();
      }
    }).catch((error) => {
      status.textContent = error instanceof Error ? error.message : "角色清单读取失败";
    });
    const rights = el("details");
    rights.append(el("summary", "", "素材来源与公开使用范围"));
    rights.append(note("DeepSeek-chan：神宫凉子（原画及拆分）、霓虹猫_NeonNeko（Live2D）。小鲸鱼：上善无形、ZipZipPipe、氵六青。"));
    controls.append(rights);
    root.append(display, controls, speechSettings(ctx));
    return root;
  }

  // ui/admin/src/views/tools.ts
  var GAME_FAILURES = {
    rpc_provider_failed: "游戏模型请求未完成",
    game_frame_rejected: "游戏画面未通过校验",
    game_session_unavailable: "游戏会话暂不可用",
    thinking_invalid_completion_message: "游戏模型未给出可执行操作"
  };
  function toolsPage(ctx) {
    const root = el("div", "page-stack");
    const music = card("网易云歌曲小站", "直播间发送「点歌 歌名 歌手」，也支持「点歌 网易云链接」或「点歌 歌曲编号」。切歌不打断聊天。");
    const current = el("p", "large-status", "正在连接歌曲状态…");
    const queue = el("p", "preline muted");
    const musicError = el("p", "field-error");
    const recommendationStatus = el("p", "muted");
    const keyword = input("歌曲链接 / 编号 / 歌名", "", "text", "建议优先使用网易云歌曲链接或编号。");
    keyword.input.maxLength = 120;
    async function refreshMusic() {
      try {
        const value = object(await api("/api/music/status"));
        if (!current.isConnected)
          return;
        const title = string(value.current_title);
        current.textContent = value.stopping || value.cancelling ? "正在切换歌曲…" : value.playing === true && title ? `正在播放：${title}` : value.preparing === true && title ? `正在准备：${title}` : value.resolving ? `正在获取：${string(value.resolving)}` : "当前没有播放歌曲";
        const waiting = [...array(value.queued_titles), ...array(value.pending_requests)].map((value) => string(value));
        queue.textContent = waiting.length ? `歌曲队列
${waiting.map((title, index) => `${index + 1}. ${title}`).join(`
`)}` : "歌曲队列：空";
        const daily = object(value.recommendations);
        const source = value.recommendations_source === "popular" ? "大众流行热歌" : "每日推荐";
        recommendationStatus.textContent = value.recommendations_paused ? `${source}已暂停；再次点歌后会接着播放。` : !value.recommendations_enabled ? "自动音乐未开启" : daily.blocked_today ? "今日推荐暂没有可播放曲目，观众点歌仍可使用。" : Number(daily.retry_seconds) > 0 ? `${source}稍候 ${Number(daily.retry_seconds)} 秒再试，观众点歌优先。` : `${source}：${Number(daily.cached_songs) || 0} 首已就绪 · 有点歌先播点歌，无人点歌再回推荐`;
        musicError.textContent = string(value.last_error);
      } catch (error) {
        current.textContent = "歌曲核心未连接";
        musicError.textContent = error instanceof Error ? error.message : "状态读取失败";
      }
    }
    async function control(action) {
      const result = await ctx.task(() => api("/api/music/control", "POST", { action, keyword: action === "request" ? keyword.input.value : "" }));
      if (result !== undefined) {
        if (action === "request")
          keyword.input.value = "";
        await refreshMusic();
      }
    }
    music.append(current, queue, recommendationStatus, musicError, keyword.wrapper, row(button("点播这首", () => control("request"), "primary"), button("下一首", () => control("skip")), button("停止歌曲并清空队列", () => control("stop")), button("刷新歌曲状态", refreshMusic)));
    const settings = el("details");
    settings.append(el("summary", "", "点歌与音乐工具设置"));
    settings.append(grid(bound(ctx, "启用点歌", ["choose_song", "enable"], { kind: "checkbox" }), bound(ctx, "无人点歌时自动播放", ["choose_song", "daily_recommendations", "enabled"], {
      kind: "checkbox",
      fallback: false,
      help: "播放选定曲单，观众点歌优先插播。保存后重新运行核心生效。"
    }), bound(ctx, "自动音乐曲单", ["choose_song", "daily_recommendations", "source"], {
      fallback: "daily",
      options: { popular: "大众流行 · 网易云热歌榜", daily: "会员每日推荐" },
      help: "热歌榜使用网易云官方榜单；每日推荐按你的账号喜好。沿用账号实际播放权限。"
    }), bound(ctx, "允许主播调用音乐工具", ["game_agent", "broadcast_tools", "enable"], { kind: "checkbox" }), bound(ctx, "队列上限", ["choose_song", "queue_limit"], { kind: "number", min: 1, max: 20 }), bound(ctx, "点歌间隔（秒）", ["choose_song", "request_cooldown"], { kind: "number", min: 0, max: 60 }), bound(ctx, "音乐基础音量（保存后重启）", ["choose_song", "volume"], {
      kind: "number",
      min: 0,
      max: 1,
      step: ".05",
      help: "0.10 表示10%。它只控制歌曲，不改变人声、游戏或电脑扬声器；主播的临时音乐微调在此基础上相乘。"
    }), bound(ctx, "说话时保留的音乐比例", ["choose_song", "duck_ratio"], {
      kind: "number",
      min: 0,
      max: 1,
      step: ".05",
      help: "1 表示音乐保持恒定，不随说话自动升降；小于1才启用自动压低。保存后重新运行核心生效。"
    })));
    music.append(settings);
    const account = card("网易云登录态", "读取只显示配置状态，现有 MUSIC_U 不会回传浏览器。");
    const accountState = el("p", "muted", "正在检查登录态…");
    const credential = input("新的 MUSIC_U 登录凭据", "", "password", "留空不修改。它相当于登录钥匙，请不要发到聊天。");
    async function refreshCredential() {
      const value = await ctx.task(() => api("/api/music/credential"));
      if (value !== undefined)
        accountState.textContent = object(value).configured ? "已保存登录态；实际会员播放权限需点歌验证。" : "尚未保存登录态。";
    }
    account.append(accountState, credential.wrapper, row(button("保存登录态", async () => {
      if (!credential.input.value.trim()) {
        ctx.notice("请输入新的 MUSIC_U。", "info");
        return;
      }
      const value = await ctx.task(() => api("/api/music/credential", "PUT", { value: credential.input.value }), "登录态已保存在本机");
      if (value !== undefined) {
        credential.input.value = "";
        await refreshCredential();
      }
    })));
    const game = card("自主游戏与直播工具", "由当前角色依据游戏画面、目标和记忆选择操作；新弹幕优先，人工接管和急停随时有效。");
    const gameStatus = output("游戏工具状态");
    const gameFailure = el("p", "badge warning");
    gameFailure.hidden = true;
    gameFailure.setAttribute("role", "status");
    gameFailure.setAttribute("aria-label", "自主游玩暂停原因");
    const refreshGame = async () => {
      try {
        const value = object(await api("/api/game/status"));
        if (!gameStatus.isConnected)
          return;
        const error = value.autonomy_last_error;
        const failed = error !== undefined && error !== null && error !== "";
        const code = typeof error === "string" ? error : "";
        const known = Object.prototype.hasOwnProperty.call(GAME_FAILURES, code);
        gameFailure.hidden = !failed;
        gameFailure.textContent = !failed ? "" : `${value.mode === "manual" ? "自主游玩已暂停" : "游戏运行提醒"}：${known ? GAME_FAILURES[code] : "遇到异常，请查看运行记录"}。排查后点「恢复游戏工具」手动继续，不会自动恢复。`;
        showResult(gameStatus, failed && !known ? { ...value, autonomy_last_error: "unclassified_game_error" } : value);
      } catch (error) {
        gameStatus.textContent = error instanceof Error ? error.message : "游戏状态读取失败";
      }
    };
    game.append(grid(bound(ctx, "启用游戏工具", ["game_agent", "enable"], { kind: "checkbox" }), bound(ctx, "允许工具使用在线模型", ["game_agent", "allow_network_llm"], { kind: "checkbox" })), grid(bound(ctx, "启用自主游玩", ["game_agent", "autonomy", "enabled"], { kind: "checkbox" }), bound(ctx, "安静多久后自主决策（秒）", ["game_agent", "autonomy", "interval_seconds"], { kind: "number", min: 1, max: 300, fallback: 10 }), bound(ctx, "启动人声增益（%）", ["game_agent", "broadcast_tools", "initial_mix", "speech"], {
      kind: "number",
      min: 0,
      max: 100,
      fallback: 100,
      help: "保存后重新运行核心生效，只控制回复人声，不改变角色音色。"
    }), bound(ctx, "启动音乐微调（%）", ["game_agent", "broadcast_tools", "initial_mix", "music"], {
      kind: "number",
      min: 0,
      max: 100,
      fallback: 100,
      help: "音乐基础音量×此比例。例如基础10%、微调100%时仍为10%。保存后重启生效；运行中的工具调整仅对本次有效。"
    }), bound(ctx, "每次启动游戏操作上限", ["game_agent", "session_action_limit"], { kind: "number", min: 1, max: 200 })), bound(ctx, "当前游戏目标", ["game_agent", "autonomy", "goal"], {
      kind: "textarea",
      rows: 4,
      help: "描述目标，由角色自己观察和规划。不要填后台资料、逐点脚本或账户信息。"
    }), note("直播音量仅调节原播放器的虚拟通道，不改变电脑实体扬声器。保存后重新运行核心生效。"), gameFailure, gameStatus, row(...[["resume", "恢复游戏工具"], ["pause", "暂停游戏工具"], ["takeover", "人工接管"], ["estop", "游戏急停"]].map(([action, title]) => button(title, async () => {
      await ctx.task(() => api("/api/game/control", "POST", { action }));
      await refreshGame();
    }, action === "estop" ? "danger" : "secondary"))));
    root.append(music, grid(account, game));
    ctx.refreshers.push(refreshMusic, refreshGame);
    refreshCredential();
    return root;
  }

  // ui/admin/src/views/memory.ts
  function memoryPage(ctx) {
    const root = el("div", "page-stack");
    const summary = card("角色记忆与原数据库", "上下文窗口只限制模型本轮读取多少历史；完整已保存问答继续留档。");
    const database = el("p", "path muted", "正在读取数据库…");
    const counts = el("div", "memory-counts");
    const stats = el("p", "muted");
    async function refresh() {
      const data = await ctx.task(() => api("/api/memory"));
      if (data === undefined || !database.isConnected)
        return;
      const value = object(data);
      database.textContent = `数据库：${string(value.database_path, "未配置")}`;
      stats.textContent = `数据库 ${formatBytes(value.database_bytes)} · 历史归档 ${value.archives ?? 0} 份 · 媒体原文件由索引管理`;
      counts.replaceChildren();
      for (const raw of array(value.memory_counts)) {
        const item = object(raw), entry = el("div", "process-row");
        const name = item.character_id === "main" ? "大鲸鱼" : item.character_id === "pet" ? "小鲸鱼" : string(item.character_id);
        entry.append(el("strong", "", name), el("span", "muted", `${string(item.channel)} · ${item.count ?? 0} 轮`));
        counts.append(entry);
      }
      if (!counts.childElementCount)
        counts.append(el("p", "empty", "还没有持久化的成功对话。两角色人设与词库仍按配置保存。"));
    }
    summary.append(database, stats, counts, row(button("刷新记忆统计", refresh)));
    const backup = card("备份与换机", "便携包包含两角色资料、稳定身份和完整 SQLite；原模型、音频、视频需要另外迁移。");
    const result = output("记忆备份操作结果");
    const stopped = () => {
      if (ctx.dirty()) {
        ctx.notice("请先保存人设与记忆配置。", "info");
        return false;
      }
      if (object(object(ctx.status.children).core).running === true) {
        ctx.notice("请先停止能力链，再进行备份或恢复。", "info");
        return false;
      }
      return true;
    };
    backup.append(note("包可能含私人对话和历史日志，请私下保管。当前接口凭据和浏览器登录态不随角色配置导出。"), row(button("导出两角色记忆包", async () => {
      if (!stopped())
        return;
      const value = await ctx.task(() => api("/api/memory/export", "POST", {}, 60000), "便携记忆包已生成");
      if (value !== undefined)
        showResult(result, value);
    }, "primary"), button("只备份完整数据库", async () => {
      if (!stopped())
        return;
      const value = await ctx.task(() => api("/api/memory/backup", "POST", {}, 60000), "数据库快照已生成");
      if (value !== undefined)
        showResult(result, value);
    })), result);
    const restore = card("校验与独立恢复", "恢复只写全新目录，原配置和数据库保留；不会自动切换正在使用的记忆库。");
    const archive = input("记忆包绝对路径", "", "text", "例如 /home/用户名/备份/my-memories.zip");
    const destination = input("全新的恢复目录", "", "text", "目标目录必须尚不存在；恢复配置初始暂停、无接口凭据。");
    const restored = output("校验与恢复结果");
    restore.append(grid(archive.wrapper, destination.wrapper), row(button("校验记忆包", async () => {
      if (!archive.input.value.trim()) {
        ctx.notice("请输入记忆包路径。", "info");
        return;
      }
      const value = await ctx.task(() => api("/api/memory/inspect", "POST", { archive_path: archive.input.value }, 60000), "记忆包校验通过");
      if (value !== undefined)
        showResult(restored, value);
    }), button("恢复到新目录", async () => {
      if (!stopped())
        return;
      if (!archive.input.value.trim() || !destination.input.value.trim()) {
        ctx.notice("请填写记忆包与全新恢复目录。", "info");
        return;
      }
      const value = await ctx.task(() => api("/api/memory/restore", "POST", { archive_path: archive.input.value, destination: destination.input.value }, 60000), "独立恢复完成，当前记忆库未替换");
      if (value !== undefined)
        showResult(restored, value);
    })), restored);
    const cleanup = card("手动整理运行记录", "角色对话记忆、积分、礼物、模型和用户作品不在清理类别中。先预览，再由你确认。");
    const category = select("清理类型", { log: "运行日志", chat: "后台聊天记录副本", exchange: "问答运行记录副本", speech: "生成的临时语音及索引", archive: "旧日志归档（原文件保留）" }, "log");
    const days = input("保留最近天数（0 为全部旧记录）", "30", "number");
    days.input.min = "0";
    days.input.step = "1";
    const preview = output("清理预览");
    let plan = null;
    const remove = button("删除所预览的数据…", async () => {
      if (!plan || !stopped())
        return;
      if (!window.confirm(`确认删除此次预览的 ${plan.count} 项${category.input.selectedOptions[0]?.textContent || "记录"}？
仅处理此预览；删除不可撤销。角色对话记忆不在范围内。`))
        return;
      const value = await ctx.task(() => api("/api/storage/clean", "POST", { token: plan?.token, confirm: true }, 60000), "预览范围已清理");
      if (value !== undefined) {
        showResult(preview, value);
        plan = null;
        setDisabled(remove, true);
        await refresh();
      }
    }, "danger");
    setDisabled(remove, true);
    const invalidate = () => {
      plan = null;
      setDisabled(remove, true);
      preview.textContent = "范围已改变，请重新预览。";
    };
    category.input.addEventListener("change", invalidate);
    days.input.addEventListener("input", invalidate);
    cleanup.append(grid(category.wrapper, days.wrapper), row(button("登记媒体与归档旧日志", async () => {
      if (!stopped())
        return;
      const value = await ctx.task(() => api("/api/storage/collect", "POST", {}, 60000), "登记与归档完成，原文件保留");
      if (value !== undefined) {
        invalidate();
        showResult(preview, value);
        await refresh();
      }
    }), button("预览清理范围", async () => {
      const count = Number(days.input.value);
      if (!Number.isInteger(count) || count < 0) {
        ctx.notice("请输入非负整数天数。", "info");
        return;
      }
      const requestedCategory = category.input.value, requestedDays = days.input.value;
      const value = await ctx.task(() => api("/api/storage/preview", "POST", { category: requestedCategory, days: count }));
      if (category.input.value !== requestedCategory || days.input.value !== requestedDays)
        return;
      if (value !== undefined) {
        plan = value;
        showResult(preview, value);
        setDisabled(remove, value.count === 0);
      }
    }), remove), preview);
    root.append(summary, backup, restore, cleanup);
    refresh();
    return root;
  }

  // ui/admin/src/views/operations.ts
  function operationsPage(ctx) {
    const root = el("div", "page-stack");
    const audio = card("夜间声音路由", "启用静音采集后，OBS 可采集声音，实体扬声器保持静音。");
    const audioState = output("声音路由状态");
    const refreshAudio = async () => {
      const data = await ctx.task(() => api("/api/audio/status"));
      if (data !== undefined)
        showResult(audioState, data);
    };
    audio.append(row(button("启用静音采集", async () => {
      const value = await ctx.task(() => api("/api/audio/control", "POST", { action: "quiet" }));
      if (value !== undefined)
        showResult(audioState, value);
    }), button("恢复实体播放", async () => {
      const value = await ctx.task(() => api("/api/audio/control", "POST", { action: "restore" }));
      if (value !== undefined)
        showResult(audioState, value);
    }), button("刷新声音状态", refreshAudio)), audioState);
    const obs = card("OBS 画面与节能", "暂停会隐藏节目中的主播画面。录制或开播前请先恢复；活动输出期间拒绝隐藏。");
    const obsState = output("OBS 状态");
    const refreshOBS = async () => {
      const value = await ctx.task(() => api("/api/obs/status"));
      if (value !== undefined)
        showResult(obsState, value);
    };
    obs.append(row(...[[false, "暂停舞台绘制"], [true, "恢复舞台绘制"]].map(([enabled, title]) => button(title, async () => {
      const value = await ctx.task(() => api("/api/obs/preview", "POST", { enabled }), `${title}操作已完成`);
      if (value !== undefined)
        showResult(obsState, value);
    })), button("刷新 OBS 状态", refreshOBS)), obsState);
    const film = card("OpenFilm 素材编辑器", "使用已经安装的可选本地工具；不自动安装、不自动导出、不接入直播队列。");
    film.append(row(button("打开本地编辑器", async () => {
      const opened = window.open("about:blank", "_blank");
      const value = await ctx.task(() => api("/api/openfilm/control", "POST", { action: "open" }, 60000));
      const address = string(object(value).url);
      try {
        const parsed = new URL(address);
        if (parsed.protocol !== "http:" || parsed.hostname !== "127.0.0.1" || parsed.username)
          throw new Error("编辑器未返回有效本机地址");
        if (opened) {
          opened.opener = null;
          opened.location.href = address;
        } else
          ctx.notice("浏览器阻止了编辑器窗口，请允许本机页面弹出窗口后再试。", "info");
      } catch {
        opened?.close();
        if (value !== undefined)
          ctx.notice("编辑器未返回有效本机地址。", "error");
      }
    }), button("停止编辑器", async () => {
      await ctx.task(() => api("/api/openfilm/control", "POST", { action: "stop" }), "编辑器停止请求已处理");
    })));
    const logs = card("运行记录", "按需读取最近记录，不自动清理。");
    const kind = select("记录类型", { log: "运行日志", exchange: "问答运行记录", chat: "后台聊天记录" }, "log");
    const content = output("运行记录");
    const refreshLogs = async () => {
      const value = await ctx.task(() => api(`/api/records?kind=${encodeURIComponent(kind.input.value)}&limit=100`));
      if (value !== undefined)
        showResult(content, array(object(value).items));
    };
    logs.append(row(kind.wrapper, button("读取最近记录", refreshLogs)), content);
    root.append(grid(audio, obs), film, logs, note("平台登录、正式直播与 DSH 自主活动仍需单独接入。当前后台不自动启用这些通道。"));
    refreshAudio();
    refreshOBS();
    return root;
  }

  // ui/admin/src/app.ts
  var PAGES = [
    { id: "overview", title: "总览", description: "运行状态、能力进程与人工接管", icon: "◉" },
    { id: "chat", title: "聊天", description: "人工输入与原主播对话记录", icon: "◇" },
    { id: "brain", title: "人设与大脑", description: "模型接口、两角色资料与记忆设置", icon: "◎" },
    { id: "safety", title: "直播内容防护", description: "共用防护规则、私人词与黑白名单", icon: "◈" },
    { id: "stage", title: "声音与画面", description: "语音服务、角色表情和动作", icon: "◒" },
    { id: "tools", title: "音乐与游戏", description: "点歌、音乐队列与受限游戏工具", icon: "♫" },
    { id: "memory", title: "记忆与数据", description: "原数据库、私人备份与换机恢复", icon: "▤" },
    { id: "operations", title: "运维", description: "声音路由、OBS、本地工具与运行记录", icon: "⌘" },
    { id: "advanced", title: "高级配置", description: "完整保留原平台和供应商配置", icon: "⋯" }
  ];

  class Admin {
    draft = new ConfigDraft;
    status = {};
    runtime = null;
    refreshers = [];
    rawBuffer = null;
    rawInvalid = false;
    fieldBuffers = new Map;
    invalidFields = new Set;
    loaded = false;
    saving = false;
    polling = false;
    timer;
    page = "overview";
    main = el("main", "main");
    content = el("div", "content");
    title = el("h1");
    subtitle = el("p", "muted page-description");
    badge = el("span", "badge neutral", "正在读取配置");
    connection = el("span", "connection", "正在连接主控…");
    alert = el("div", "alert");
    alertText = el("span");
    nav = el("nav", "navigation");
    saveButton = button("保存配置", () => this.save(), "primary");
    start() {
      this.main.id = "main-content";
      this.main.tabIndex = -1;
      this.title.tabIndex = -1;
      const shell = el("div", "app-shell");
      const sidebar = el("aside", "sidebar");
      const brand = el("div", "brand");
      brand.append(el("span", "brand-mark", "鱼"), el("div", "", "大肥鱼控制台"));
      this.nav.setAttribute("aria-label", "管理页面");
      for (const item of PAGES) {
        const nav = button(item.title, () => this.navigate(item.id), "nav-button");
        nav.dataset.page = item.id;
        const icon = el("span", "nav-icon", item.icon);
        icon.setAttribute("aria-hidden", "true");
        nav.prepend(icon);
        this.nav.append(nav);
      }
      sidebar.append(brand, el("p", "sidebar-caption", "本地主播 · 角色记忆保留"), this.nav, el("p", "sidebar-foot", "Rust 核心 / Go 主控 / TS 界面"));
      const top = el("header", "topbar");
      top.append(this.connection, row(this.badge, button("重新读取配置", () => this.reload()), this.saveButton, button("紧急停止", async () => {
        await this.task(() => api("/api/runtime/control", "POST", { action: "estop" }), "已请求紧急停止");
        await this.refreshStatus();
      }, "danger")));
      const heading = el("div", "page-heading");
      heading.append(this.title, this.subtitle);
      this.alert.setAttribute("role", "alert");
      this.alert.hidden = true;
      const close = button("关闭提示", () => {
        this.alert.hidden = true;
      }, "plain");
      close.classList.add("alert-close");
      this.alert.append(this.alertText, close);
      this.main.append(top, heading, this.alert, this.content);
      shell.append(sidebar, this.main);
      document.getElementById("app")?.replaceChildren(shell);
      document.querySelector(".skip-link")?.addEventListener("click", (event) => {
        event.preventDefault();
        this.main.focus();
      });
      window.addEventListener("beforeunload", (event) => {
        if (this.dirty()) {
          event.preventDefault();
          event.returnValue = "";
        }
      });
      window.addEventListener("hashchange", () => this.readHash());
      window.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
          event.preventDefault();
          this.save();
        }
      });
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden) {
          clearTimeout(this.timer);
          this.poll();
        }
      });
      this.readHash();
      this.loadInitial();
      this.poll();
    }
    dirty() {
      return this.draft.dirty || this.rawInvalid || this.invalidFields.size > 0;
    }
    changed(keepRaw = false) {
      if (!keepRaw && !this.rawInvalid)
        this.rawBuffer = null;
      this.badge.textContent = this.dirty() ? "有未保存修改" : this.loaded ? "配置已保存" : "正在读取配置";
      this.badge.className = `badge ${this.dirty() ? "warning" : "good"}`;
      setDisabled(this.saveButton, !this.loaded || !this.dirty() || this.saving);
      this.saveButton.textContent = this.saving ? "正在保存…" : "保存配置";
      this.content.inert = this.saving;
      this.content.setAttribute("aria-busy", String(this.saving));
    }
    notice(message, kind = "info") {
      this.alert.className = `alert ${kind}`;
      this.alertText.textContent = message;
      this.alert.hidden = false;
    }
    async task(work, success) {
      try {
        const result = await work();
        if (success)
          this.notice(success, "success");
        return result;
      } catch (error) {
        this.notice(error instanceof Error ? error.message : "操作未完成，请刷新核对。", "error");
        return;
      }
    }
    async loadInitial() {
      try {
        this.draft.load(await api("/api/config"));
        this.loaded = true;
        this.changed();
        this.render();
      } catch (error) {
        this.notice(error instanceof Error ? error.message : "配置读取失败", "error");
        const failed = card("配置尚未读取", "草稿和运行记录没有被修改。请检查本地主控与管理能力服务。");
        failed.append(row(button("重试读取", () => this.loadInitial(), "primary")));
        this.content.replaceChildren(failed);
      }
    }
    async save() {
      if (this.saving || !this.loaded)
        return;
      if (this.rawInvalid || this.invalidFields.size) {
        this.notice("还有无效的 JSON 字段，请先修正；草稿已保留。", "error");
        return;
      }
      if (!this.draft.dirty) {
        this.notice("没有需要保存的配置修改。");
        return;
      }
      this.saving = true;
      this.changed();
      try {
        const result = await api("/api/config", "PUT", this.draft.payload());
        this.draft.saved(result);
        this.rawBuffer = null;
        this.rawInvalid = false;
        this.fieldBuffers.clear();
        this.invalidFields.clear();
        this.notice("配置已保存并备份原版本。新版能力链接口切换在下次请求生效；人设、声音与内容防护需重新运行核心，舞台公告可直接更新。", "success");
        this.render();
      } catch (error) {
        this.notice(error instanceof ApiError && error.status === 409 ? "配置已被其他页面或进程修改。本地草稿完整保留；请先核对，重新读取会要求你确认放弃草稿。" : error instanceof Error ? error.message : "保存失败，草稿保留。", "error");
      } finally {
        this.saving = false;
        this.changed();
      }
    }
    async reload() {
      if (this.saving) {
        this.notice("配置正在保存，请等待完成后再读取。");
        return;
      }
      if (this.dirty() && !window.confirm("重新读取会放弃此页面所有未保存的配置草稿。确定继续？"))
        return;
      const result = await this.task(() => api("/api/config"));
      if (!result)
        return;
      this.draft.load(result, true);
      this.loaded = true;
      this.rawBuffer = null;
      this.rawInvalid = false;
      this.fieldBuffers.clear();
      this.invalidFields.clear();
      this.changed();
      this.render();
      this.notice("已读取当前保存的配置。", "success");
    }
    navigate(page) {
      if (!PAGES.some((item) => item.id === page))
        return;
      if (this.rawInvalid && page !== "advanced") {
        this.notice("高级配置有无效 JSON，请先修正；文本仍保留在编辑器中。", "error");
        return;
      }
      if (location.hash === `#${page}`)
        return;
      location.hash = page;
    }
    readHash() {
      const next = location.hash.slice(1);
      if (this.rawInvalid && next !== "advanced") {
        location.hash = "advanced";
        return;
      }
      this.page = PAGES.find((item) => item.id === next)?.id || "overview";
      this.render();
    }
    render() {
      const selected = PAGES.find((item) => item.id === this.page) || PAGES[0];
      this.title.textContent = selected.title;
      this.subtitle.textContent = selected.description;
      for (const item of this.nav.querySelectorAll("button")) {
        if (item.dataset.page === this.page)
          item.setAttribute("aria-current", "page");
        else
          item.removeAttribute("aria-current");
      }
      this.refreshers = [];
      if (!this.loaded) {
        this.content.replaceChildren(note("正在读取配置与能力状态…"));
        this.changed();
        return;
      }
      const pages = { overview: overviewPage, chat: chatPage, brain: brainPage, safety: contentSafetyPage, stage: stagePage, tools: toolsPage, memory: memoryPage, operations: operationsPage, advanced: advancedPage };
      this.content.replaceChildren(pages[this.page](this));
      this.changed();
      this.title.focus({ preventScroll: true });
      for (const refresh of this.refreshers)
        refresh();
    }
    async refreshStatus() {
      try {
        this.status = object(await api("/api/status", "GET", undefined, 5000));
        this.runtime = this.status.runtime && typeof this.status.runtime === "object" ? object(this.status.runtime) : null;
        this.connection.textContent = this.status.error ? "主控已连接 · 能力异常" : this.runtime?.mode === "paused" ? "主控已连接 · AI已暂停" : this.runtime?.mode === "estopped" ? "主控已连接 · AI紧急停止" : "主控已连接";
        this.connection.className = this.status.error ? "connection warning" : "connection online";
      } catch {
        this.status = {};
        this.runtime = null;
        this.connection.textContent = "主控未连接";
        this.connection.className = "connection offline";
      }
    }
    async poll() {
      if (this.polling)
        return;
      this.polling = true;
      try {
        if (!document.hidden) {
          await this.refreshStatus();
          await Promise.allSettled(this.refreshers.map((refresh) => refresh()));
        }
      } finally {
        this.polling = false;
        this.timer = window.setTimeout(() => void this.poll(), document.hidden ? 5000 : 2000);
      }
    }
  }
  new Admin().start();
})();
