import {api} from '../api';
import type {Context} from '../context';
import {button, card, el, field, grid, input, note, row, select, setDisabled} from '../dom';
import {runtimeLabel} from '../state';
import {array, object, string} from '../types';
import {bound} from '../forms';

const RUNTIME_ACTIONS: [string, string][] = [['resume', '恢复生成'], ['pause', '暂停生成'], ['clear_chat', '清理聊天队列'], ['estop', '紧急停止'], ['reset', '复位到暂停']];

function controls(ctx: Context): HTMLElement {
  const node = el('div', 'row controls');
  for (const [action, label] of RUNTIME_ACTIONS) {
    const item = button(label, async () => {
      await ctx.task(() => api('/api/runtime/control', 'POST', {action}), `${label}指令已处理`);
      await ctx.refreshStatus();
    }, action === 'estop' ? 'danger' : 'secondary');
    const update = () => {
      const mode = ctx.runtime?.mode;
      const circuits = object(ctx.runtime?.provider_circuit_open);
      const recoverable = mode === 'running' && (circuits.main === true || circuits.pet === true);
      setDisabled(item, !mode || ({resume: mode !== 'paused' && !recoverable, pause: mode !== 'running', clear_chat: mode === 'estopped', estop: mode === 'estopped', reset: mode !== 'estopped'} as Record<string, boolean>)[action]);
    };
    update(); ctx.refreshers.push(async () => update()); node.append(item);
  }
  return node;
}

export function overviewPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const overview = card('运行总览', 'Rust 核心负责对话、调度和记忆；Go 管理进程，原媒体能力负责语音与播放。');
  const state = el('strong', 'large-status'); state.id = 'runtime-state';
  const pending = el('span', 'muted');
  const metrics = el('div', 'metrics');
  const livePause = el('p', 'badge warning'); livePause.setAttribute('role', 'status'); livePause.hidden = true;
  const providerHealth = el('p', 'badge warning'); providerHealth.setAttribute('role', 'status'); providerHealth.hidden = true;
  overview.append(row(state, pending), livePause, providerHealth, controls(ctx), metrics);
  const usageCard = card('Token 用量', '输入与输出详情保留在管理面板，直播画面显示今日合计。按接口实际回执统计。');
  const usageMetrics = el('div', 'metrics');
  const usageNote = el('p', 'muted');
  usageCard.append(usageMetrics, usageNote);
  const processes = card('能力进程', '只有本主控拥有或已核验接管的进程才会被停止。');
  const processRows = el('div', 'process-list');
  processes.append(processRows, row(
    button('启动能力链', async () => {
      if (ctx.dirty()) {ctx.notice('请先保存配置，再启动能力链。', 'info'); return;}
      await ctx.task(() => api('/api/process', 'POST', {action: 'start'}, 60000), '能力链启动请求已完成'); await ctx.refreshStatus();
    }, 'primary'),
    button('停止能力链', async () => {await ctx.task(() => api('/api/process', 'POST', {action: 'stop'}, 60000), '能力链已停止'); await ctx.refreshStatus();}),
    button('重启能力链', async () => {
      if (ctx.dirty()) {ctx.notice('请先保存配置，再重新运行核心。', 'info'); return;}
      await ctx.task(() => api('/api/process', 'POST', {action: 'restart'}, 60000), '能力链重启请求已完成'); await ctx.refreshStatus();
    })
  ));
  const memory = card('记忆继续留在原数据库', '切换管理界面不会新建角色记忆库。完整成功问答、角色资料和媒体索引仍由原项目保存。');
  memory.append(row(button('查看记忆与备份', () => ctx.navigate('memory'))), note('换机先导出角色资料和数据库，模型、音频、视频原文件按原目录单独迁移。'));
  const boundary = card('当前接入状态');
  boundary.append(el('p', '', '《深空当铺》已接入；真实弹幕与礼物反馈正在打磨。DSH、社区自主浏览和 QQ 尚未接入。'));
  root.append(overview, usageCard, processes, grid(memory, boundary));
  const update = async () => {
    state.textContent = runtimeLabel(ctx.runtime);
    const runtime = ctx.runtime || {};
    const circuits = object(runtime.provider_circuit_open);
    const blocked = [['main', '大鲸鱼'], ['pet', '小鲸鱼']].filter(([key]) => circuits[key] === true).map(([, label]) => label);
    const retry = object(runtime.provider_retry_after_seconds);
    const waits = [retry.main, retry.pet].filter((value): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0);
    const recovery = runtime.mode === 'running' ? `正在短暂冷却${waits.length ? `，约 ${Math.ceil(Math.max(...waits))} 秒后尝试恢复` : '，到期后尝试恢复'}。` : '当前已暂停，不会自动恢复生成。';
    providerHealth.hidden = blocked.length === 0;
    providerHealth.textContent = blocked.length === 0 ? '' : `${blocked.join('、')}连续模型异常，${recovery}也可检查服务后点「恢复生成」手动重试；各角色独立处理，礼物与进场保留短接待。`;
    livePause.hidden = runtime.public_source_state !== 'live' || runtime.mode === 'running';
    livePause.textContent = runtime.mode === 'estopped'
      ? '平台已开播，AI处于紧急停止。先排除问题，再复位并恢复生成。'
      : '平台已开播，AI回复已暂停。恢复生成后才会说话、回复观众和处理点歌。';
    pending.textContent = ctx.runtime ? `待处理 ${runtime.pending ?? 0} / ${runtime.max_pending ?? '—'}` : '启动后可查看聊天队列';
    metrics.replaceChildren();
    for (const [label, value] of [['运行模式', runtimeLabel(ctx.runtime)], ['最小间隔', ctx.runtime ? `${runtime.min_interval_seconds ?? '—'} 秒` : '—'], ['拒绝请求', String(runtime.rejected_count ?? '—')]]) {
      const metric = el('div', 'metric'); metric.append(el('span', 'muted', label), el('strong', '', value)); metrics.append(metric);
    }
    const usage = object(runtime.token_usage);
    usageMetrics.replaceChildren();
    const number = (value: unknown): string => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString('zh-CN') : '—';
    for (const [label, key] of [['本次运行', 'session'], ['今日累计', 'today']]) {
      const totals = object(usage[key]);
      const unknown = typeof totals.unknown_responses === 'number' ? totals.unknown_responses : 0;
      const measured = typeof totals.measured_responses === 'number' ? totals.measured_responses : 0;
      const partial = unknown > 0 || (key === 'today' && usage.today_partial === true);
      const metric = el('div', 'metric');
      const reported = (value: unknown): string => usage.available !== true || (unknown > 0 && measured === 0) ? '—' : `${partial ? '≥ ' : ''}${number(value)}`;
      const total = reported(totals.total_tokens);
      metric.append(el('span', 'muted', label), el('strong', '', `${total} tokens`),
        el('span', 'muted', `输入 ${reported(totals.input_tokens)} · 输出 ${reported(totals.output_tokens)}`),
        el('span', 'muted', `已回报 ${number(totals.measured_responses)} 次 · 用量未回报 ${number(totals.unknown_responses)} 次`));
      usageMetrics.append(metric);
    }
    usageNote.textContent = usage.available === true
      ? '今日按北京时间累计并保存；本次随核心重启重新计数。仅包含启用统计后的接口回执，缺失部分不作零用量，金额以服务商账单为准。'
      : '启动核心后查看用量；统计暂不可用时保留“—”，不显示为零消耗。';
    processRows.replaceChildren();
    const children = object(ctx.status.children);
    for (const [key, label] of [['worker', '管理能力服务'], ['core', 'Rust 主播核心'], ['stage', 'Live2D 画面服务']]) {
      const process = object(children[key]);
      const item = el('div', 'process-row');
      item.append(el('span', '', label), el('span', process.running === true ? 'badge good' : 'badge neutral', process.running === true ? `运行中 · PID ${process.pid ?? '—'}` : process.running === false ? '未运行' : '状态未取得'));
      processRows.append(item);
    }
  };
  ctx.refreshers.push(update); void update(); return root;
}

export function chatPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const history = card('对话记录', '读取原数据库的最近记录；此窗口的显示上限不会删除角色记忆。');
  const messages = el('div', 'chat-history'); messages.setAttribute('role', 'log'); messages.setAttribute('aria-label', '主播聊天记录');
  const connection = el('p', 'muted', '正在读取记录…');
  history.append(messages, connection);
  const composer = card('人工输入');
  const name = input('显示名称', string(object(ctx.draft.value.talk).username, '主人'));
  const type = select('消息处理方式', {comment: '对话（调用已配置模型）', reread: '直接语音播报（不调用模型）', reread_top_priority: '优先语音播报', tuning: '原调教入口'}, 'comment');
  const text = el('textarea'); text.rows = 4; text.placeholder = '输入内容。Ctrl / Command + Enter 发送。';
  const send = async () => {
    if (!text.value.trim()) {ctx.notice('请输入消息内容。', 'info'); return;}
    const result = await ctx.task(() => api('/api/chat', 'POST', {type: type.input.value, data: {username: name.input.value || '主人', content: text.value}}), '消息已交给原处理队列');
    if (result !== undefined) {text.value = ''; await refresh();}
  };
  text.addEventListener('keydown', event => {if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {event.preventDefault(); void send();}});
  composer.append(grid(name.wrapper, type.wrapper), field('消息内容', text), row(button('发送消息', send, 'primary')), controls(ctx));
  const settings = el('details'); settings.append(el('summary', '', '聊天设置'));
  settings.append(grid(bound(ctx, '后台显示聊天回显', ['talk', 'show_chat_log'], {kind: 'checkbox'}), bound(ctx, '默认显示名称', ['talk', 'username'])));
  composer.append(settings);
  root.append(history, composer);
  let previous = '';
  async function refresh(): Promise<void> {
    try {
      const data = object(await api('/api/records?kind=chat&limit=100'));
      if (!messages.isConnected) return;
      const entries = array(data.items), signature = JSON.stringify(entries);
      if (signature !== previous) {
        const atBottom = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 80;
        previous = signature; messages.replaceChildren();
        for (const raw of entries) {
          const item = object(raw), entry = el('article', item.avatar ? 'chat-entry assistant' : 'chat-entry');
          entry.append(row(el('strong', '', string(item.name, '消息')), el('time', 'muted', string(item.stamp))),
            el('p', 'chat-content', Array.isArray(item.content) ? item.content.map(value => string(value)).join('\n') : string(item.content)));
          messages.append(entry);
        }
        if (!entries.length) messages.append(el('p', 'empty', '还没有聊天记录。发送消息后，原核心的实际回显会出现在这里。'));
        if (atBottom) messages.scrollTop = messages.scrollHeight;
      }
      connection.textContent = '历史已连接 · 最多显示最近 100 条';
    } catch (error) {connection.textContent = error instanceof Error ? error.message : '记录读取失败';}
  }
  ctx.refreshers.push(refresh); return root;
}
