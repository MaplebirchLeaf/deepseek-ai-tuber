import {api, ApiError} from './api';
import type {Context} from './context';
import {button, card, el, note, row, setDisabled} from './dom';
import {ConfigDraft} from './state';
import {object, type ConfigSnapshot, type JsonObject, type Page, type RuntimeState} from './types';
import {overviewPage, chatPage} from './views/runtime';
import {brainPage, advancedPage} from './views/settings';
import {contentSafetyPage} from './views/safety';
import {stagePage} from './views/stage';
import {toolsPage} from './views/tools';
import {memoryPage} from './views/memory';
import {operationsPage} from './views/operations';

const PAGES: {id: Page; title: string; description: string; icon: string}[] = [
  {id: 'overview', title: '总览', description: '运行状态、能力进程与人工接管', icon: '◉'},
  {id: 'chat', title: '聊天', description: '人工输入与原主播对话记录', icon: '◇'},
  {id: 'brain', title: '人设与大脑', description: '模型接口、两角色资料与记忆设置', icon: '◎'},
  {id: 'safety', title: '直播内容防护', description: '共用防护规则、私人词与黑白名单', icon: '◈'},
  {id: 'stage', title: '声音与画面', description: '语音服务、角色表情和动作', icon: '◒'},
  {id: 'tools', title: '音乐与游戏', description: '点歌、音乐队列与受限游戏工具', icon: '♫'},
  {id: 'memory', title: '记忆与数据', description: '原数据库、私人备份与换机恢复', icon: '▤'},
  {id: 'operations', title: '运维', description: '声音路由、OBS、本地工具与运行记录', icon: '⌘'},
  {id: 'advanced', title: '高级配置', description: '完整保留原平台和供应商配置', icon: '⋯'},
];

class Admin implements Context {
  draft = new ConfigDraft();
  status: JsonObject = {};
  runtime: RuntimeState | null = null;
  refreshers: (() => Promise<void>)[] = [];
  rawBuffer: string | null = null;
  rawInvalid = false;
  fieldBuffers = new Map<string, string>();
  invalidFields = new Set<string>();
  private loaded = false;
  private saving = false;
  private polling = false;
  private timer: number | undefined;
  private page: Page = 'overview';
  private main = el('main', 'main');
  private content = el('div', 'content');
  private title = el('h1');
  private subtitle = el('p', 'muted page-description');
  private badge = el('span', 'badge neutral', '正在读取配置');
  private connection = el('span', 'connection', '正在连接主控…');
  private alert = el('div', 'alert');
  private alertText = el('span');
  private nav = el('nav', 'navigation');
  private saveButton = button('保存配置', () => this.save(), 'primary');

  start(): void {
    this.main.id = 'main-content'; this.main.tabIndex = -1;
    this.title.tabIndex = -1;
    const shell = el('div', 'app-shell');
    const sidebar = el('aside', 'sidebar');
    const brand = el('div', 'brand'); brand.append(el('span', 'brand-mark', '鱼'), el('div', '', '大肥鱼控制台'));
    this.nav.setAttribute('aria-label', '管理页面');
    for (const item of PAGES) {
      const nav = button(item.title, () => this.navigate(item.id), 'nav-button'); nav.dataset.page = item.id;
      const icon = el('span', 'nav-icon', item.icon); icon.setAttribute('aria-hidden', 'true'); nav.prepend(icon); this.nav.append(nav);
    }
    sidebar.append(brand, el('p', 'sidebar-caption', '本地主播 · 角色记忆保留'), this.nav, el('p', 'sidebar-foot', 'Rust 核心 / Go 主控 / TS 界面'));
    const top = el('header', 'topbar');
    top.append(this.connection, row(this.badge, button('重新读取配置', () => this.reload()), this.saveButton,
      button('紧急停止', async () => {await this.task(() => api('/api/runtime/control', 'POST', {action: 'estop'}), '已请求紧急停止'); await this.refreshStatus();}, 'danger')));
    const heading = el('div', 'page-heading'); heading.append(this.title, this.subtitle);
    this.alert.setAttribute('role', 'alert'); this.alert.hidden = true;
    const close = button('关闭提示', () => {this.alert.hidden = true;}, 'plain'); close.classList.add('alert-close');
    this.alert.append(this.alertText, close);
    this.main.append(top, heading, this.alert, this.content); shell.append(sidebar, this.main);
    document.getElementById('app')?.replaceChildren(shell);
    document.querySelector('.skip-link')?.addEventListener('click', event => {event.preventDefault(); this.main.focus();});
    window.addEventListener('beforeunload', event => {if (this.dirty()) {event.preventDefault(); event.returnValue = '';}});
    window.addEventListener('hashchange', () => this.readHash());
    window.addEventListener('keydown', event => {if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {event.preventDefault(); void this.save();}});
    document.addEventListener('visibilitychange', () => {if (!document.hidden) {clearTimeout(this.timer); void this.poll();}});
    this.readHash(); void this.loadInitial(); void this.poll();
  }

  dirty(): boolean { return this.draft.dirty || this.rawInvalid || this.invalidFields.size > 0; }

  changed(keepRaw = false): void {
    if (!keepRaw && !this.rawInvalid) this.rawBuffer = null;
    this.badge.textContent = this.dirty() ? '有未保存修改' : this.loaded ? '配置已保存' : '正在读取配置';
    this.badge.className = `badge ${this.dirty() ? 'warning' : 'good'}`;
    setDisabled(this.saveButton, !this.loaded || !this.dirty() || this.saving);
    this.saveButton.textContent = this.saving ? '正在保存…' : '保存配置';
    this.content.inert = this.saving;
    this.content.setAttribute('aria-busy', String(this.saving));
  }

  notice(message: string, kind: 'error' | 'success' | 'info' = 'info'): void {
    this.alert.className = `alert ${kind}`; this.alertText.textContent = message; this.alert.hidden = false;
  }

  async task<T>(work: () => Promise<T>, success?: string): Promise<T | undefined> {
    try {const result = await work(); if (success) this.notice(success, 'success'); return result;}
    catch (error) {this.notice(error instanceof Error ? error.message : '操作未完成，请刷新核对。', 'error'); return undefined;}
  }

  private async loadInitial(): Promise<void> {
    try {
      this.draft.load(await api<ConfigSnapshot>('/api/config')); this.loaded = true;
      this.changed(); this.render();
    } catch (error) {
      this.notice(error instanceof Error ? error.message : '配置读取失败', 'error');
      const failed = card('配置尚未读取', '草稿和运行记录没有被修改。请检查本地主控与管理能力服务。');
      failed.append(row(button('重试读取', () => this.loadInitial(), 'primary'))); this.content.replaceChildren(failed);
    }
  }

  private async save(): Promise<void> {
    if (this.saving || !this.loaded) return;
    if (this.rawInvalid || this.invalidFields.size) {this.notice('还有无效的 JSON 字段，请先修正；草稿已保留。', 'error'); return;}
    if (!this.draft.dirty) {this.notice('没有需要保存的配置修改。'); return;}
    this.saving = true; this.changed();
    try {
      const result = await api<ConfigSnapshot>('/api/config', 'PUT', this.draft.payload());
      this.draft.saved(result); this.rawBuffer = null; this.rawInvalid = false; this.fieldBuffers.clear(); this.invalidFields.clear();
      this.notice('配置已保存并备份原版本。新版能力链接口切换在下次请求生效；人设、声音与内容防护需重新运行核心，舞台公告可直接更新。', 'success');
      this.render();
    } catch (error) {
      this.notice(error instanceof ApiError && error.status === 409 ? '配置已被其他页面或进程修改。本地草稿完整保留；请先核对，重新读取会要求你确认放弃草稿。' : error instanceof Error ? error.message : '保存失败，草稿保留。', 'error');
    } finally {this.saving = false; this.changed();}
  }

  private async reload(): Promise<void> {
    if (this.saving) {this.notice('配置正在保存，请等待完成后再读取。'); return;}
    if (this.dirty() && !window.confirm('重新读取会放弃此页面所有未保存的配置草稿。确定继续？')) return;
    const result = await this.task(() => api<ConfigSnapshot>('/api/config'));
    if (!result) return;
    this.draft.load(result, true); this.loaded = true; this.rawBuffer = null; this.rawInvalid = false; this.fieldBuffers.clear(); this.invalidFields.clear();
    this.changed(); this.render(); this.notice('已读取当前保存的配置。', 'success');
  }

  navigate(page: string): void {
    if (!PAGES.some(item => item.id === page)) return;
    if (this.rawInvalid && page !== 'advanced') {this.notice('高级配置有无效 JSON，请先修正；文本仍保留在编辑器中。', 'error'); return;}
    if (location.hash === `#${page}`) return;
    location.hash = page;
  }

  private readHash(): void {
    const next = location.hash.slice(1);
    if (this.rawInvalid && next !== 'advanced') {location.hash = 'advanced'; return;}
    this.page = PAGES.find(item => item.id === next)?.id || 'overview'; this.render();
  }

  private render(): void {
    const selected = PAGES.find(item => item.id === this.page) || PAGES[0];
    this.title.textContent = selected.title; this.subtitle.textContent = selected.description;
    for (const item of this.nav.querySelectorAll<HTMLButtonElement>('button')) {
      if (item.dataset.page === this.page) item.setAttribute('aria-current', 'page'); else item.removeAttribute('aria-current');
    }
    this.refreshers = [];
    if (!this.loaded) {this.content.replaceChildren(note('正在读取配置与能力状态…')); this.changed(); return;}
    const pages = {overview: overviewPage, chat: chatPage, brain: brainPage, safety: contentSafetyPage, stage: stagePage, tools: toolsPage, memory: memoryPage, operations: operationsPage, advanced: advancedPage};
    this.content.replaceChildren(pages[this.page](this)); this.changed(); this.title.focus({preventScroll: true});
    for (const refresh of this.refreshers) void refresh();
  }

  async refreshStatus(): Promise<void> {
    try {
      this.status = object(await api('/api/status', 'GET', undefined, 5000));
      this.runtime = this.status.runtime && typeof this.status.runtime === 'object' ? object(this.status.runtime) : null;
      this.connection.textContent = this.status.error ? '主控已连接 · 能力异常'
        : this.runtime?.mode === 'paused' ? '主控已连接 · AI已暂停'
        : this.runtime?.mode === 'estopped' ? '主控已连接 · AI紧急停止' : '主控已连接';
      this.connection.className = this.status.error ? 'connection warning' : 'connection online';
    } catch {
      this.status = {}; this.runtime = null; this.connection.textContent = '主控未连接'; this.connection.className = 'connection offline';
    }
  }

  private async poll(): Promise<void> {
    if (this.polling) return;
    this.polling = true;
    try {
      if (!document.hidden) {
        await this.refreshStatus();
        await Promise.allSettled(this.refreshers.map(refresh => refresh()));
      }
    } finally {this.polling = false; this.timer = window.setTimeout(() => void this.poll(), document.hidden ? 5000 : 2000);}
  }
}

new Admin().start();
