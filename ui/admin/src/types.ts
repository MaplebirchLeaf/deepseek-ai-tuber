export type JsonObject = Record<string, unknown>;
export interface ConfigSnapshot { revision: string; config: JsonObject }
export interface RuntimeState extends JsonObject { mode?: string }
export type Page = 'overview' | 'chat' | 'brain' | 'safety' | 'stage' | 'tools' | 'memory' | 'operations' | 'advanced';
export interface CatalogEntry extends JsonObject { name: string }
export interface ActorCatalog extends JsonObject { expressions?: CatalogEntry[]; motions?: CatalogEntry[]; error?: string }
export type Catalog = Partial<Record<'main' | 'pet', ActorCatalog>>;
export interface Preview extends JsonObject { token: string; category: string; count: number; samples: unknown[] }

export const object = (value: unknown): JsonObject => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as JsonObject : {};
export const string = (value: unknown, fallback = ''): string => typeof value === 'string' ? value : fallback;
export const array = (value: unknown): unknown[] => Array.isArray(value) ? value : [];
