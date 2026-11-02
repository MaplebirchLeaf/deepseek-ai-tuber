import {api} from '../api';
import type {Context} from '../context';
import {button, card, el, grid, note, output, row, select, showResult} from '../dom';
import {array, object, string} from '../types';

export function operationsPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const audio = card('夜间声音路由', '启用静音采集后，OBS 可采集声音，实体扬声器保持静音。');
  const audioState = output('声音路由状态');
  const refreshAudio = async () => {
    const data = await ctx.task(() => api('/api/audio/status'));
    if (data !== undefined) showResult(audioState, data);
  };
  audio.append(row(button('启用静音采集', async () => {const value = await ctx.task(() => api('/api/audio/control', 'POST', {action: 'quiet'})); if (value !== undefined) showResult(audioState, value);}),
    button('恢复实体播放', async () => {const value = await ctx.task(() => api('/api/audio/control', 'POST', {action: 'restore'})); if (value !== undefined) showResult(audioState, value);}),
    button('刷新声音状态', refreshAudio)), audioState);
  const obs = card('OBS 画面与节能', '暂停会隐藏节目中的主播画面。录制或开播前请先恢复；活动输出期间拒绝隐藏。');
  const obsState = output('OBS 状态');
  const refreshOBS = async () => {
    const value = await ctx.task(() => api('/api/obs/status'));
    if (value !== undefined) showResult(obsState, value);
  };
  obs.append(row(...([[false, '暂停舞台绘制'], [true, '恢复舞台绘制']] as const).map(([enabled, title]) => button(title, async () => {
    const value = await ctx.task(() => api('/api/obs/preview', 'POST', {enabled}), `${title}操作已完成`);
    if (value !== undefined) showResult(obsState, value);
  })), button('刷新 OBS 状态', refreshOBS)), obsState);
  const film = card('OpenFilm 素材编辑器', '使用已经安装的可选本地工具；不自动安装、不自动导出、不接入直播队列。');
  film.append(row(button('打开本地编辑器', async () => {
    const opened = window.open('about:blank', '_blank');
    const value = await ctx.task(() => api('/api/openfilm/control', 'POST', {action: 'open'}, 60000));
    const address = string(object(value).url);
    try {
      const parsed = new URL(address);
      if (parsed.protocol !== 'http:' || parsed.hostname !== '127.0.0.1' || parsed.username) throw new Error('编辑器未返回有效本机地址');
      if (opened) {opened.opener = null; opened.location.href = address;}
      else ctx.notice('浏览器阻止了编辑器窗口，请允许本机页面弹出窗口后再试。', 'info');
    } catch {opened?.close(); if (value !== undefined) ctx.notice('编辑器未返回有效本机地址。', 'error');}
  }), button('停止编辑器', async () => {await ctx.task(() => api('/api/openfilm/control', 'POST', {action: 'stop'}), '编辑器停止请求已处理');})));
  const logs = card('运行记录', '按需读取最近记录，不自动清理。');
  const kind = select('记录类型', {log: '运行日志', exchange: '问答运行记录', chat: '后台聊天记录'}, 'log');
  const content = output('运行记录');
  const refreshLogs = async () => {
    const value = await ctx.task(() => api(`/api/records?kind=${encodeURIComponent(kind.input.value)}&limit=100`));
    if (value !== undefined) showResult(content, array(object(value).items));
  };
  logs.append(row(kind.wrapper, button('读取最近记录', refreshLogs)), content);
  root.append(grid(audio, obs), film, logs,
    note('平台登录、正式直播与 DSH 自主活动仍需单独接入。当前后台不自动启用这些通道。'));
  void refreshAudio(); void refreshOBS(); return root;
}
