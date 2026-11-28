import React, { Component, ReactNode, memo } from 'react';
import { AlertTriangle, Loader2 } from 'lucide-react';

export const PanelHead = memo(function PanelHead({ label, title, right }: { label: string; title: string; right?: ReactNode }) {
  return (
    <div className="head">
      <div><label>{label}</label><h2>{title}</h2></div>
      {right}
    </div>
  );
});

export const Metric = memo(function Metric({ icon, label, value, hint }: { icon: ReactNode; label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="metric" title={hint}>
      <div className="metric-icon">{icon}</div>
      <span><small>{label}</small><strong>{value}</strong></span>
    </div>
  );
});

export const Mini = ({ n, v }: { n: string; v: ReactNode }) => <div><small>{n}</small><b>{v}</b></div>;

const OK = new Set(['SAVED', 'FROM .ENV', 'MATCHED', 'COMMON', 'COMPLETED', 'DETECTED', 'VALID', 'CLICKED', 'INFO', 'RUNNING']);
const WARN = new Set(['PARAMETER_MISMATCH', 'TYPE_MISMATCH', 'MEDIUM', 'LOW', 'UNCERTAIN', 'PARTIAL', 'PAUSED', 'INCONCLUSIVE',
  'WARN', 'SKIPPED', 'QUEUED', 'STARTING', 'MISSING_IN_DATA_LAYER', 'CANCELLED']);

export const Badge = memo(function Badge({ status }: { status: string | null | undefined }) {
  const s = String(status ?? '—');
  const cls = OK.has(s) ? 'ok' : WARN.has(s) ? 'warn' : 'bad';
  return <span className={'badge ' + cls}>{s}</span>;
});

export const Loading = ({ label = 'Loading…' }: { label?: string }) => (
  <div className="state-msg" role="status"><Loader2 size={15} className="spin" /> {label}</div>
);

export const Empty = ({ children }: { children: ReactNode }) => <div className="state-msg empty">{children}</div>;

export const ErrorBox = ({ error, retry }: { error: Error; retry?: () => void }) => (
  <div className="state-msg error" role="alert">
    <AlertTriangle size={15} /> {error.message}
    {retry && <button className="link" onClick={retry}>Retry</button>}
  </div>
);

/** Error boundary: a failing view degrades to a message instead of blanking the whole app. */
export class ErrorBoundary extends Component<{ children: ReactNode; resetKey?: unknown }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  componentDidUpdate(prev: { resetKey?: unknown }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }
  componentDidCatch(error: Error, info: React.ErrorInfo) { console.error('View crashed', error, info.componentStack); }
  render() {
    if (this.state.error)
      return <section className="panel"><ErrorBox error={new Error('This view failed to render: ' + this.state.error.message)}
        retry={() => this.setState({ error: null })} /></section>;
    return this.props.children;
  }
}

export const fmtMs = (ms: number | null | undefined) => (ms == null ? '—' : ms >= 1000 ? (ms / 1000).toFixed(2) + ' s' : Math.round(ms) + ' ms');

export function fmtClock(epochMs: number | null | undefined) {
  if (epochMs == null) return '—';
  const d = new Date(epochMs);
  return d.toLocaleTimeString([], { hour12: false }) + '.' + String(d.getMilliseconds()).padStart(3, '0');
}

export function parseJson<T = any>(s: string | null | undefined, fallback: T): T {
  if (!s) return fallback;
  try { return JSON.parse(s) as T; } catch { return fallback; }
}
