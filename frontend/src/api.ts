export const API: string = (import.meta.env.VITE_API_URL as string | undefined) || 'http://127.0.0.1:8010';

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function detail(body: unknown): string {
  if (body && typeof body === 'object' && 'detail' in body) {
    const d = (body as { detail: unknown }).detail;
    return typeof d === 'string' ? d : JSON.stringify(d);
  }
  return '';
}

export async function getJson<T = any>(path: string, signal?: AbortSignal): Promise<T> {
  const r = await fetch(API + path, { signal });
  const body = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, detail(body) || `Request failed (${r.status})`);
  return body as T;
}

export async function postJson<T = any>(path: string, payload?: unknown, method = 'POST'): Promise<T> {
  const r = await fetch(API + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  const body = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, detail(body) || `Request failed (${r.status})`);
  return body as T;
}

/** Upload with real progress events (fetch cannot report upload progress). */
export function uploadFile(path: string, file: File, onProgress: (fraction: number) => void): Promise<any> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', API + path);
    xhr.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: any = null;
      try { body = JSON.parse(xhr.responseText); } catch { /* not json */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body);
      else reject(new ApiError(xhr.status, detail(body) || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new ApiError(0, 'Network error during upload'));
    const fd = new FormData();
    fd.append('file', file);
    xhr.send(fd);
  });
}

export function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v));
  const s = p.toString();
  return s ? '?' + s : '';
}

export const exportUrl = (kind: string, params: Record<string, any> = {}) => `${API}/api/audit/export/${kind}.csv${qs(params)}`;

export interface Paged<T> { items: T[]; total?: number; limit: number; offset: number; next_offset: number | null }
