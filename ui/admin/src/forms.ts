import type {Context} from './context';
import {el, field} from './dom';
import {getPath} from './state';
import {string} from './types';

type Kind = 'text' | 'number' | 'textarea' | 'checkbox' | 'secret' | 'secret-list';
interface Settings {kind?: Kind; help?: string; min?: number; max?: number; step?: string; options?: Record<string, string>; rows?: number; fallback?: unknown}

export function bound(ctx: Context, label: string, path: string[], settings: Settings = {}): HTMLElement {
  const {kind = 'text'} = settings;
  const saved = getPath(ctx.draft.value, path);
  const value = saved === undefined ? settings.fallback : saved;
  let control: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
  if (settings.options) {
    control = el('select');
    for (const [key, title] of Object.entries(settings.options)) {const option = el('option', '', title); option.value = key; control.append(option);}
    if (value !== undefined && !Object.prototype.hasOwnProperty.call(settings.options, String(value))) {
      const option = el('option', '', `当前：${String(value)}`); option.value = String(value); control.append(option);
    }
    control.value = string(value);
  } else if (kind === 'textarea') {
    control = el('textarea'); control.rows = settings.rows || 4; control.value = string(value);
  } else {
    control = el('input');
    control.type = kind === 'checkbox' ? 'checkbox' : kind.startsWith('secret') ? 'password' : kind === 'number' ? 'number' : 'text';
    if (kind === 'checkbox') control.checked = value === true;
    else if (kind.startsWith('secret')) {
      control.value = '';
      const configured = Array.isArray(value) ? value.some(item => typeof item === 'string' && item.length > 0) : !!value;
      control.placeholder = ctx.draft.hasPendingSecret(path) ? '有待保存的新凭据（不再次显示）' : configured ? '已配置；留空保持原值' : '尚未配置';
      control.autocomplete = 'new-password';
    } else control.value = value === undefined || value === null ? '' : String(value);
    if (settings.min !== undefined) control.min = String(settings.min);
    if (settings.max !== undefined) control.max = String(settings.max);
    if (settings.step) control.step = settings.step;
  }
  const node = field(label, control, settings.help || '');
  if (kind === 'checkbox') node.classList.add('check-field');
  control.addEventListener('input', () => {
    if (kind.startsWith('secret')) {
      ctx.draft.changeSecret(path, !control.value ? undefined : kind === 'secret-list' ? [control.value] : control.value);
      ctx.changed(); return;
    }
    const next = kind === 'checkbox' ? (control as HTMLInputElement).checked :
      kind === 'number' ? (control.value === '' ? null : Number(control.value)) :
      control.value;
    ctx.draft.change(path, next); ctx.changed();
  });
  return node;
}
