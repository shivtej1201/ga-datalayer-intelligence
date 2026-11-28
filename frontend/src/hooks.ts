import { useCallback, useEffect, useRef, useState } from 'react';
import { API, getJson, Paged, qs } from './api';

/** Debounced value (filters hit the server at most once per pause in typing). */
export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export interface QueryState<T> { data: T | undefined; error: Error | null; loading: boolean; reload: () => void }

/** Fetch with abort on change/unmount, so stale responses never overwrite fresh ones. */
export function useQuery<T = any>(path: string | null, deps: unknown[] = [], refreshMs?: number): QueryState<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState(!!path);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick(t => t + 1), []);
  useEffect(() => {
    if (!path) return;
    const ctl = new AbortController();
    setLoading(true);
    getJson<T>(path, ctl.signal)
      .then(d => { setData(d); setError(null); })
      .catch(e => { if (e.name !== 'AbortError') setError(e); })
      .finally(() => { if (!ctl.signal.aborted) setLoading(false); });
    return () => ctl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, tick, ...deps]);
  useEffect(() => {
    if (!refreshMs) return;
    const t = setInterval(reload, refreshMs);
    return () => clearInterval(t);
  }, [refreshMs, reload]);
  return { data, error, loading, reload };
}

/** Server-side paginated list that grows incrementally as the user scrolls (never thousands of rows at once). */
export function usePaged<T = any>(base: string, params: Record<string, any>, pageSize = 100) {
  const key = base + qs(params);
  const [items, setItems] = useState<T[]>([]);
  const [total, setTotal] = useState<number | undefined>();
  const [next, setNext] = useState<number | null>(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const inflight = useRef<AbortController | null>(null);
  const keyRef = useRef(key);

  const load = useCallback(async (offset: number, replace: boolean) => {
    inflight.current?.abort();
    const ctl = new AbortController();
    inflight.current = ctl;
    setLoading(true);
    try {
      const r = await getJson<Paged<T>>(base + qs({ ...params, limit: pageSize, offset }), ctl.signal);
      if (keyRef.current !== key) return;
      setItems(prev => (replace ? r.items : prev.concat(r.items)));
      setTotal(r.total);
      setNext(r.next_offset);
      setError(null);
    } catch (e: any) {
      if (e.name !== 'AbortError') setError(e);
    } finally {
      if (!ctl.signal.aborted) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, pageSize]);

  useEffect(() => {
    keyRef.current = key;
    setItems([]);
    setNext(0);
    load(0, true);
    return () => inflight.current?.abort();
  }, [key, load]);

  const loadMore = useCallback(() => {
    if (!loading && next !== null && next > 0) load(next, false);
  }, [loading, next, load]);
  const reload = useCallback(() => load(0, true), [load]);
  return { items, total, loading, error, loadMore, hasMore: next !== null && next > 0, reload };
}

/** Live job status over Server-Sent Events, falling back to polling if SSE is unavailable. */
export function useJobStream(jobId: number | null) {
  const [job, setJob] = useState<any>(null);
  useEffect(() => {
    if (!jobId) return;
    let closed = false;
    let poll: ReturnType<typeof setInterval> | undefined;
    const startPolling = () => {
      poll = setInterval(async () => {
        try {
          const j = await getJson(`/api/jobs/${jobId}`);
          if (!closed) setJob(j);
          if (['COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED'].includes(j.status) && !j.live?.in_memory) clearInterval(poll);
        } catch { /* keep trying */ }
      }, 1500);
    };
    let es: EventSource | null = null;
    if (typeof EventSource !== 'undefined') {
      es = new EventSource(`${API}/api/jobs/${jobId}/events`);
      es.addEventListener('status', e => !closed && setJob(JSON.parse((e as MessageEvent).data)));
      es.addEventListener('done', () => es?.close());
      es.onerror = () => { es?.close(); if (!closed && !poll) startPolling(); };
    } else startPolling();
    return () => { closed = true; es?.close(); if (poll) clearInterval(poll); };
  }, [jobId]);
  return job;
}
