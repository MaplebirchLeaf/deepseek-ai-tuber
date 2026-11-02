import {api} from '../api';
import type {Context} from '../context';
import {bound} from '../forms';
import {button, card, el, grid, link, note, row, select, setDisabled} from '../dom';
import {array, object, string, type Catalog} from '../types';
import {speechSettings} from './settings';

export function stagePage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const display = card('直播画面', '保存公告、出镜角色和自动反馈后，画面会读取新设置。');
  display.append(grid(bound(ctx, '出镜角色', ['stage', 'cast'], {options: {main: '仅大鲸鱼', pet: '仅小鲸鱼', both: '两个一起'}}),
    bound(ctx, '直播公告', ['stage', 'announcement']), bound(ctx, '自动表情与状态反馈', ['stage', 'reactions'], {kind: 'checkbox'})));
  const links = object(ctx.status.links);
  const portrait = string(links.portrait, 'http://127.0.0.1:12345/Live2D/stage-portrait.html');
  const landscape = string(links.landscape, 'http://127.0.0.1:12345/Live2D/stage-landscape.html');
  display.append(row(link('打开竖屏画面', portrait), link('打开横屏画面', landscape), link('打开角色控制画面', string(links.model, 'http://127.0.0.1:12345/Live2D/index.html?model=DeepSeekChan'))));
  const preview = el('div', 'stage-preview');
  const previewButton = button('在此显示横屏预览', () => {
    if (preview.childElementCount) {preview.replaceChildren(); previewButton.textContent = '在此显示横屏预览'; return;}
    const frame = el('iframe'); frame.src = landscape; frame.title = '双角色横屏画面预览'; frame.loading = 'lazy';
    preview.append(frame); previewButton.textContent = '关闭此处预览';
  });
  display.append(row(previewButton), preview);
  const controls = card('角色动作与表情', '手动控制优先；恢复模型默认后交回自动表演。');
  const status = el('p', 'muted', '正在读取本机角色清单…');
  const actor = select('控制角色', {main: '大鲸鱼', pet: '小鲸鱼'}, 'main');
  const expression = select('表情', {}), motion = select('动作', {});
  const performance = select('状态表演', {welcome: '欢迎', happy: '开心', confused: '疑惑', sad: '失落'}, 'welcome');
  let catalogs: Catalog = {};
  const buttons: HTMLButtonElement[] = [];
  const send = async (kind: string, name = '') => {
    await ctx.task(() => api('/api/stage/control', 'POST', {actor: actor.input.value, kind, name}), '控制已发送，请在角色画面查看');
  };
  for (const [label, kind, source] of [['应用表情', 'expression', expression.input], ['取消表情', 'clear', expression.input], ['播放动作', 'motion', motion.input], ['预览状态', 'performance', performance.input]] as const) {
    buttons.push(button(label, () => send(kind, source.value)));
  }
  const reset = button('恢复模型默认', () => send('reset'));
  controls.append(status, grid(actor.wrapper, expression.wrapper, motion.wrapper, performance.wrapper), row(...buttons, reset));
  function selectActor(): void {
    const catalog = catalogs[actor.input.value as 'main' | 'pet'];
    for (const [control, key] of [[expression.input, 'expressions'], [motion.input, 'motions']] as const) {
      control.replaceChildren();
      for (const item of array(catalog?.[key])) {const name = string(object(item).name); if (!name) continue; const option = el('option', '', name); option.value = name; control.append(option);}
    }
    const available = !!catalog && !catalog.error;
    status.textContent = available ? `${actor.input.selectedOptions[0]?.textContent || ''}：${expression.input.options.length} 个表情、${motion.input.options.length} 个动作。` : string(catalog?.error, '角色素材尚未就绪。');
    for (const [index, item] of buttons.entries()) {
      const empty = index < 2 ? !expression.input.options.length : index === 2 ? !motion.input.options.length : false;
      setDisabled(item, !available || empty);
    }
    setDisabled(reset, !available);
  }
  selectActor();
  actor.input.addEventListener('change', selectActor);
  controls.append(row(button('刷新角色清单', async () => {
    const result = await ctx.task(() => api<Catalog>('/api/models/catalog'));
    if (result) {catalogs = result; selectActor();}
  })));
  void api<Catalog>('/api/models/catalog').then(result => {if (controls.isConnected) {catalogs = result; selectActor();}})
    .catch(error => {status.textContent = error instanceof Error ? error.message : '角色清单读取失败';});
  const rights = el('details'); rights.append(el('summary', '', '素材来源与公开使用范围'));
  rights.append(note('DeepSeek-chan：神宫凉子（原画及拆分）、霓虹猫_NeonNeko（Live2D）。小鲸鱼：上善无形、ZipZipPipe、氵六青；随附 CC BY-NC-SA 4.0。当前双角色场景只用于本地非商业预览，公开或商业使用需分别核实许可。'));
  controls.append(rights);
  root.append(display, controls, speechSettings(ctx)); return root;
}
