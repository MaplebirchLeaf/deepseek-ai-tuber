import {api} from '../api';
import type {Context} from '../context';
import {button, card, el, grid, input, note, output, row, select, showResult, setDisabled} from '../dom';
import {array, object, string, type Preview} from '../types';
import {formatBytes} from '../state';

export function memoryPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const summary = card('角色记忆与原数据库', '上下文窗口只限制模型本轮读取多少历史；完整已保存问答继续留档。');
  const database = el('p', 'path muted', '正在读取数据库…');
  const counts = el('div', 'memory-counts');
  const stats = el('p', 'muted');
  async function refresh(): Promise<void> {
    const data = await ctx.task(() => api('/api/memory'));
    if (data === undefined || !database.isConnected) return;
    const value = object(data);
    database.textContent = `数据库：${string(value.database_path, '未配置')}`;
    stats.textContent = `数据库 ${formatBytes(value.database_bytes)} · 历史归档 ${value.archives ?? 0} 份 · 媒体原文件由索引管理`;
    counts.replaceChildren();
    for (const raw of array(value.memory_counts)) {
      const item = object(raw), entry = el('div', 'process-row');
      const name = item.character_id === 'main' ? '大鲸鱼' : item.character_id === 'pet' ? '小鲸鱼' : string(item.character_id);
      entry.append(el('strong', '', name), el('span', 'muted', `${string(item.channel)} · ${item.count ?? 0} 轮`)); counts.append(entry);
    }
    if (!counts.childElementCount) counts.append(el('p', 'empty', '还没有持久化的成功对话。两角色人设与词库仍按配置保存。'));
  }
  summary.append(database, stats, counts, row(button('刷新记忆统计', refresh)));
  const backup = card('备份与换机', '便携包包含两角色资料、稳定身份和完整 SQLite；原模型、音频、视频需要另外迁移。');
  const result = output('记忆备份操作结果');
  const stopped = () => {
    if (ctx.dirty()) {ctx.notice('请先保存人设与记忆配置。', 'info'); return false;}
    if (object(object(ctx.status.children).core).running === true) {ctx.notice('请先停止能力链，再进行备份或恢复。', 'info'); return false;}
    return true;
  };
  backup.append(note('包可能含私人对话和历史日志，请私下保管。当前接口凭据和浏览器登录态不随角色配置导出。'), row(
    button('导出两角色记忆包', async () => {if (!stopped()) return; const value = await ctx.task(() => api('/api/memory/export', 'POST', {}, 60000), '便携记忆包已生成'); if (value !== undefined) showResult(result, value);}, 'primary'),
    button('只备份完整数据库', async () => {if (!stopped()) return; const value = await ctx.task(() => api('/api/memory/backup', 'POST', {}, 60000), '数据库快照已生成'); if (value !== undefined) showResult(result, value);})
  ), result);
  const restore = card('校验与独立恢复', '恢复只写全新目录，原配置和数据库保留；不会自动切换正在使用的记忆库。');
  const archive = input('记忆包绝对路径', '', 'text', '例如 /home/用户名/备份/my-memories.zip');
  const destination = input('全新的恢复目录', '', 'text', '目标目录必须尚不存在；恢复配置初始暂停、无接口凭据。');
  const restored = output('校验与恢复结果');
  restore.append(grid(archive.wrapper, destination.wrapper), row(
    button('校验记忆包', async () => {
      if (!archive.input.value.trim()) {ctx.notice('请输入记忆包路径。', 'info'); return;}
      const value = await ctx.task(() => api('/api/memory/inspect', 'POST', {archive_path: archive.input.value}, 60000), '记忆包校验通过');
      if (value !== undefined) showResult(restored, value);
    }),
    button('恢复到新目录', async () => {
      if (!stopped()) return;
      if (!archive.input.value.trim() || !destination.input.value.trim()) {ctx.notice('请填写记忆包与全新恢复目录。', 'info'); return;}
      const value = await ctx.task(() => api('/api/memory/restore', 'POST', {archive_path: archive.input.value, destination: destination.input.value}, 60000), '独立恢复完成，当前记忆库未替换');
      if (value !== undefined) showResult(restored, value);
    })
  ), restored);
  const cleanup = card('手动整理运行记录', '角色对话记忆、积分、礼物、模型和用户作品不在清理类别中。先预览，再由你确认。');
  const category = select('清理类型', {log: '运行日志', chat: '后台聊天记录副本', exchange: '问答运行记录副本', speech: '生成的临时语音及索引', archive: '旧日志归档（原文件保留）'}, 'log');
  const days = input('保留最近天数（0 为全部旧记录）', '30', 'number'); days.input.min = '0'; days.input.step = '1';
  const preview = output('清理预览');
  let plan: Preview | null = null;
  const remove = button('删除所预览的数据…', async () => {
    if (!plan || !stopped()) return;
    if (!window.confirm(`确认删除此次预览的 ${plan.count} 项${category.input.selectedOptions[0]?.textContent || '记录'}？\n仅处理此预览；删除不可撤销。角色对话记忆不在范围内。`)) return;
    const value = await ctx.task(() => api('/api/storage/clean', 'POST', {token: plan?.token, confirm: true}, 60000), '预览范围已清理');
    if (value !== undefined) {showResult(preview, value); plan = null; setDisabled(remove, true); await refresh();}
  }, 'danger');
  setDisabled(remove, true);
  const invalidate = () => {plan = null; setDisabled(remove, true); preview.textContent = '范围已改变，请重新预览。';};
  category.input.addEventListener('change', invalidate); days.input.addEventListener('input', invalidate);
  cleanup.append(grid(category.wrapper, days.wrapper), row(
    button('登记媒体与归档旧日志', async () => {
      if (!stopped()) return;
      const value = await ctx.task(() => api('/api/storage/collect', 'POST', {}, 60000), '登记与归档完成，原文件保留');
      if (value !== undefined) {invalidate(); showResult(preview, value); await refresh();}
    }),
    button('预览清理范围', async () => {
      const count = Number(days.input.value);
      if (!Number.isInteger(count) || count < 0) {ctx.notice('请输入非负整数天数。', 'info'); return;}
      const requestedCategory = category.input.value, requestedDays = days.input.value;
      const value = await ctx.task(() => api<Preview>('/api/storage/preview', 'POST', {category: requestedCategory, days: count}));
      if (category.input.value !== requestedCategory || days.input.value !== requestedDays) return;
      if (value !== undefined) {plan = value; showResult(preview, value); setDisabled(remove, value.count === 0);}
    }), remove
  ), preview);
  root.append(summary, backup, restore, cleanup); void refresh(); return root;
}
