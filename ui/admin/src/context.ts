import type {ConfigDraft} from './state';
import type {JsonObject, RuntimeState} from './types';

export interface Context {
  draft: ConfigDraft;
  status: JsonObject;
  runtime: RuntimeState | null;
  dirty(): boolean;
  changed(keepRaw?: boolean): void;
  notice(message: string, kind?: 'error' | 'success' | 'info'): void;
  task<T>(work: () => Promise<T>, success?: string): Promise<T | undefined>;
  refreshStatus(): Promise<void>;
  refreshers: (() => Promise<void>)[];
  navigate(page: string): void;
  rawBuffer: string | null;
  rawInvalid: boolean;
  fieldBuffers: Map<string, string>;
  invalidFields: Set<string>;
}
