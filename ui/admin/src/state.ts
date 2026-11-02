import type {ConfigSnapshot, JsonObject} from './types';

const blocked = new Set(['__proto__', 'constructor', 'prototype']);

export function getPath(value: JsonObject, path: string[]): unknown {
  let current: unknown = value;
  for (const key of path) {
    if (!current || typeof current !== 'object' || Array.isArray(current)) return undefined;
    current = (current as JsonObject)[key];
  }
  return current;
}

export function setPath(value: JsonObject, path: string[], next: unknown): void {
  if (!path.length || path.some(key => blocked.has(key))) throw new Error('配置路径无效');
  let current = value;
  for (const key of path.slice(0, -1)) {
    const previous = current[key];
    if (!previous || typeof previous !== 'object' || Array.isArray(previous)) current[key] = {};
    current = current[key] as JsonObject;
  }
  current[path[path.length - 1]] = next;
}

export function parseObject(text: string): JsonObject {
  const value: unknown = JSON.parse(text);
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('配置必须是 JSON 对象');
  function validate(item: unknown): void {
    if (!item || typeof item !== 'object') return;
    for (const [key, child] of Object.entries(item)) {
      if (blocked.has(key)) throw new Error('配置包含不允许的字段');
      validate(child);
    }
  }
  validate(value);
  return value as JsonObject;
}

export class ConfigDraft {
  value: JsonObject = {};
  revision = '';
  private baseline = '{}';
  private secrets = new Map<string, {path: string[]; value: unknown}>();
  get dirty(): boolean { return this.secrets.size > 0 || JSON.stringify(this.value) !== this.baseline; }
  load(snapshot: ConfigSnapshot, force = false): void {
    if (this.dirty && !force) throw new Error('有未保存的配置，已保留草稿');
    if (typeof snapshot.revision !== 'string' || !snapshot.config || typeof snapshot.config !== 'object' || Array.isArray(snapshot.config)) {
      throw new Error('配置响应格式无效');
    }
    this.value = structuredClone(snapshot.config);
    this.revision = snapshot.revision;
    this.baseline = JSON.stringify(this.value);
    this.secrets.clear();
  }
  change(path: string[], value: unknown): void { setPath(this.value, path, value); }
  changeSecret(path: string[], value: unknown): void {
    if (!path.length || path.some(key => blocked.has(key))) throw new Error('配置路径无效');
    const key = JSON.stringify(path);
    if (value === undefined) this.secrets.delete(key);
    else this.secrets.set(key, {path: [...path], value: structuredClone(value)});
  }
  hasPendingSecret(path: string[]): boolean { return this.secrets.has(JSON.stringify(path)); }
  replace(value: JsonObject): void {
    for (const [key, pending] of this.secrets) {
      if (JSON.stringify(getPath(value, pending.path)) !== JSON.stringify(getPath(this.value, pending.path))) this.secrets.delete(key);
    }
    this.value = structuredClone(value);
  }
  saved(snapshot: ConfigSnapshot): void { this.load(snapshot, true); }
  payload(): ConfigSnapshot {
    const config = structuredClone(this.value);
    for (const pending of this.secrets.values()) setPath(config, pending.path, structuredClone(pending.value));
    return {revision: this.revision, config};
  }
}

export function runtimeLabel(value: unknown): string {
  if (!value || typeof value !== 'object') return '核心未连接';
  const mode = (value as JsonObject).mode;
  return ({running: '运行中', paused: '已暂停生成', estopped: '紧急停止'} as Record<string, string>)[String(mode)] || '状态未知';
}

export function formatBytes(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '—';
  if (value < 1024) return `${value} B`;
  if (value < 1048576) return `${(value / 1024).toFixed(1)} KiB`;
  if (value < 1073741824) return `${(value / 1048576).toFixed(1)} MiB`;
  return `${(value / 1073741824).toFixed(1)} GiB`;
}
