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
      setDisabled(item, !mode || ({resume: mode !== 'paused', pause: mode !== 'running', clear_chat: mode === 'estopped', estop: mode === 'estopped', reset: mode !== 'estopped'} as Record<string, boolean>)[action]);
    };
    update(); ctx.refreshers.push(async () => update()); node.append(item);
  }
  return node;
}

export function overviewPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const overview = card('运行总览', 'Go 主控管理进程；原 Python 核心负责模型、语音和实际播放。');
  const state = el('strong', 'large-status'); state.id = 'runtime-state';
  const pending = el('span', 'muted');
  const metrics = el('div', 'metrics');
  overview.append(row(state, pending), controls(ctx), metrics);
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
  boundary.append(el('p', '', '《深空当铺》正在本地验证鼠标控制；DSH、社区自主浏览和 QQ 尚未接入。'));
  root.append(overview, processes, grid(memory, boundary));
  const update = async () => {
    state.textContent = runtimeLabel(ctx.runtime);
    const runtime = ctx.runtime || {};
    pending.textContent = ctx.runtime ? `待处理 ${runtime.pending ?? 0} / ${runtime.max_pending ?? '—'}` : '启动后可查看聊天队列';
    metrics.replaceChildren();
    for (const [label, value] of [['运行模式', runtimeLabel(ctx.runtime)], ['最小间隔', ctx.runtime ? `${runtime.min_interval_seconds ?? '—'} 秒` : '—'], ['拒绝请求', String(runtime.rejected_count ?? '—')]]) {
      const metric = el('div', 'metric'); metric.append(el('span', 'muted', label), el('strong', '', value)); metrics.append(metric);
    }
    processRows.replaceChildren();
    const children = object(ctx.status.children);
    for (const [key, label] of [['worker', '管理能力服务'], ['core', 'Python 主播核心'], ['stage', 'Live2D 画面服务']]) {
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
