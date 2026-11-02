import {object, string} from './types';

export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); this.name = 'ApiError'; }
}

export async function api<T = unknown>(path: string, method = 'GET', body?: unknown, timeout = 12000): Promise<T> {
  if (!path.startsWith('/api/') || path.startsWith('//') || path.includes('://')) throw new Error('不支持的接口地址');
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(path, {method, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      signal: controller.signal,
      headers: method === 'GET' ? {} : {'Content-Type': 'application/json', 'X-Dafeiyu-Operator': '1'},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let payload: Record<string, unknown>;
    try { payload = object(await response.json()); }
    catch { throw new ApiError('服务返回了无法识别的响应', response.status); }
    if (!response.ok || (payload.code !== undefined && payload.code !== 200)) {
      throw new ApiError(string(payload.message) || string(payload.detail) || `操作未完成（HTTP ${response.status}）`, response.status);
    }
    return (payload.data === undefined ? payload : payload.data) as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error instanceof DOMException && error.name === 'AbortError') throw new ApiError('等待服务响应超时；操作结果请刷新核对，未自动重试', 0);
    throw new ApiError('无法连接本地主控，请检查启动终端和服务状态', 0);
  } finally { clearTimeout(timer); }
}
