const BASE = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '');
const KEY_STORAGE = 'nori-access-key';
export function getAccessKey(): string { try { return localStorage.getItem(KEY_STORAGE) || ''; } catch { return ''; } }
export function setAccessKey(value: string) { try { if (value.trim()) localStorage.setItem(KEY_STORAGE, value.trim()); else localStorage.removeItem(KEY_STORAGE); } catch { /* Storage may be disabled. */ } }
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const key = getAccessKey();
  const headers: Record<string, string> = { 'Content-Type': 'application/json', ...(options.headers as Record<string, string> || {}) };
  if (key) headers['X-Access-Key'] = key;
  const response = await fetch(`${BASE}${path}`, { ...options, headers });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new ApiError(typeof data?.detail === 'string' ? data.detail : `Không thực hiện được yêu cầu (${response.status}).`, response.status);
  }
  return response.status === 204 ? undefined as T : await response.json() as T;
}
export function workspace(tenant: string) { return tenant ? `?tenant_id=${encodeURIComponent(tenant)}` : ''; }
