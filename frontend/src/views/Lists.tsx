import { useMemo, useState } from 'react';
import { AlertTriangle, Download, Search } from 'lucide-react';
import { exportUrl, postJson } from '../api';
import { useDebounced, usePaged, useQuery } from '../hooks';
import { Column, VirtualTable } from '../components/VirtualTable';
import { Badge, PanelHead, fmtMs } from '../components/ui';

function SearchBox({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder: string }) {
  return <div className="search"><Search size={15} /><input aria-label={placeholder} value={value} onChange={e => onChange(e.target.value)} placeholder={placeholder} /></div>;
}

function Select({ value, onChange, options, label }: { value: string; onChange: (v: string) => void; options: string[]; label: string }) {
  return <select aria-label={label} className="select" value={value} onChange={e => onChange(e.target.value)}>
    <option value="">{label}: all</option>{options.map(o => <option key={o} value={o}>{o}</option>)}</select>;
}

export function Mapping() {
  const [q, setQ] = useState('');
  const [status, setStatus] = useState('');
  const dq = useDebounced(q);
  const params = useMemo(() => ({ q: dq, status }), [dq, status]);
  const p = usePaged<any>('/api/audit/mappings', params);
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'dl', label: 'Data Layer', width: 'minmax(0,1.2fr)', render: m => m.dl_event_name || '—' },
    { key: 'ga', label: 'GA Event', width: 'minmax(0,1.2fr)', render: m => m.ga_event_name || '—' },
    { key: 'url', label: 'Page', width: 'minmax(0,2fr)', className: 'url', hideMobile: true, render: m => m.url },
    { key: 'trigger', label: 'Trigger', width: '130px', hideMobile: true, render: m => m.trigger_type || 'UNKNOWN' },
    { key: 'status', label: 'Status', width: '150px', render: m => <Badge status={m.status} /> },
    { key: 'conf', label: 'Conf.', width: '60px', render: m => `${Math.round((m.confidence || 0) * 100)}%` },
    { key: 'dt', label: 'Δ', width: '70px', hideMobile: true, render: m => fmtMs(m.time_delta_ms) },
  ], []);
  return <section className="panel">
    <PanelHead label="CORRELATION ENGINE" title="Data Layer ↔ GA Event Mapping" right={<a className="btn" href={exportUrl('mappings')}><Download size={14} /> CSV</a>} />
    <div className="filters"><SearchBox value={q} onChange={setQ} placeholder="Filter events…" />
      <Select label="Status" value={status} onChange={setStatus} options={['MATCHED', 'PARAMETER_MISMATCH', 'UNMATCHED', 'UNCERTAIN']} /></div>
    <VirtualTable rows={p.items} columns={cols} rowKey={m => m.id} loading={p.loading} error={p.error} retry={p.reload}
      hasMore={p.hasMore} onLoadMore={p.loadMore} total={p.total} />
  </section>;
}

export function Pages({ open }: { open: (id: number) => void }) {
  const [q, setQ] = useState('');
  const [sort, setSort] = useState('-id');
  const [state, setState] = useState('');
  const dq = useDebounced(q);
  const params = useMemo(() => ({ q: dq, sort, failed: state === 'failed' ? true : state === 'ok' ? false : undefined,
    has_issues: state === 'issues' ? true : undefined }), [dq, sort, state]);
  const p = usePaged<any>('/api/audit/pages', params);
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'url', label: 'URL', width: 'minmax(0,3fr)', className: 'url', render: r => <span title={r.url}>{r.url}</span> },
    { key: 'dl', label: 'DL', width: '55px', render: r => r.dl_count },
    { key: 'ga', label: 'GA', width: '55px', render: r => r.ga_count },
    { key: 'issues', label: 'Issues', width: '60px', render: r => r.issue_count },
    { key: 'gtm', label: 'GTM', width: '110px', hideMobile: true, render: r => r.gtm_status ? <Badge status={r.gtm_status} /> : '—' },
    { key: 'dur', label: 'Time', width: '75px', hideMobile: true, render: r => fmtMs(r.duration_ms) },
    { key: 'health', label: 'Health', width: '90px', render: r => r.error_code ? <Badge status={r.error_code} />
      : <span className={r.health_score < 60 ? 'badText' : ''}>{r.health_score}</span> },
  ], []);
  return <section className="panel">
    <PanelHead label="PAGE AUDIT" title="Implementation coverage by URL" right={<a className="btn" href={exportUrl('pages')}><Download size={14} /> CSV</a>} />
    <div className="filters"><SearchBox value={q} onChange={setQ} placeholder="Filter by URL or title…" />
      <select aria-label="Page state" className="select" value={state} onChange={e => setState(e.target.value)}>
        <option value="">All pages</option><option value="ok">Succeeded</option><option value="failed">Failed</option><option value="issues">With issues</option></select>
      <select aria-label="Sort" className="select" value={sort} onChange={e => setSort(e.target.value)}>
        <option value="-id">Newest</option><option value="health_score">Lowest health</option><option value="-issue_count">Most issues</option>
        <option value="-critical_count">Most critical</option><option value="-duration_ms">Slowest</option></select></div>
    <VirtualTable rows={p.items} columns={cols} rowKey={r => r.id} onRowClick={r => open(r.id)} loading={p.loading} error={p.error}
      retry={p.reload} hasMore={p.hasMore} onLoadMore={p.loadMore} total={p.total} empty="No audited pages yet." />
  </section>;
}

const SEVERITIES = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'INFO'];

export function Issues({ open }: { open: (id: number) => void }) {
  const [sev, setSev] = useState('');
  const [code, setCode] = useState('');
  const [q, setQ] = useState('');
  const dq = useDebounced(q);
  const summary = useQuery<any>('/api/audit/issues/summary');
  const codes = useMemo(() => Array.from(new Set((summary.data?.items || []).map((r: any) => r.issue_code))).sort() as string[],
    [summary.data]);
  const params = useMemo(() => ({ severity: sev, issue_code: code, q: dq, sort: 'severity' }), [sev, code, dq]);
  const p = usePaged<any>('/api/audit/issues', params);
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'sev', label: 'Severity', width: '100px', render: i => <Badge status={i.severity} /> },
    { key: 'code', label: 'Issue', width: 'minmax(0,1.3fr)', render: i => <span title={i.description}>{i.issue_code}</span> },
    { key: 'event', label: 'Event / param', width: 'minmax(0,1fr)', hideMobile: true,
      render: i => [i.event_name, i.parameter].filter(Boolean).join(' · ') || '—' },
    { key: 'url', label: 'Page', width: 'minmax(0,2fr)', className: 'url', render: i => i.url },
    { key: 'n', label: '×', width: '40px', hideMobile: true, render: i => i.occurrences },
  ], []);
  const by = summary.data?.by_severity || {};
  return <section className="panel">
    <PanelHead label="ISSUE ENGINE" title="Implementation findings" right={<a className="btn" href={exportUrl('issues')}><Download size={14} /> CSV</a>} />
    <div className="issue-grid five">{SEVERITIES.map(s => (
      <button key={s} className={'issue ' + (s === 'CRITICAL' || s === 'HIGH' ? 'high' : s === 'MEDIUM' ? 'medium' : 'neutral') + (sev === s ? ' selected' : '')}
        onClick={() => setSev(sev === s ? '' : s)} aria-pressed={sev === s}>
        <AlertTriangle size={16} /><div><small>{s}</small><b>{by[s] ?? 0}</b></div></button>))}</div>
    <div className="filters"><SearchBox value={q} onChange={setQ} placeholder="Search issues or pages…" />
      <Select label="Issue code" value={code} onChange={setCode} options={codes} /></div>
    <VirtualTable rows={p.items} columns={cols} rowKey={i => i.id} onRowClick={i => open(i.page_id)} loading={p.loading}
      error={p.error} retry={p.reload} hasMore={p.hasMore} onLoadMore={p.loadMore} total={p.total} empty="No issues match." />
  </section>;
}

export function Jobs({ select }: { select: (id: number) => void }) {
  const q = useQuery<any>('/api/jobs?limit=50', [], 3000);
  const act = async (id: number, a: string) => { try { await postJson(`/api/jobs/${id}/${a}`); q.reload(); } catch { q.reload(); } };
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'id', label: 'Job', width: '60px', render: j => `#${j.id}` },
    { key: 'status', label: 'Status', width: '120px', render: j => <Badge status={j.status} /> },
    { key: 'p', label: 'Progress', width: 'minmax(0,1fr)', render: j => <span>{j.processed_urls}/{j.total_urls}
      <span className="bar inline"><i style={{ width: `${j.total_urls ? (100 * j.processed_urls) / j.total_urls : 0}%` }} /></span></span> },
    { key: 'f', label: 'Failed', width: '60px', render: j => j.failed_urls },
    { key: 'created', label: 'Created', width: '150px', hideMobile: true, render: j => j.created_at },
    { key: 'a', label: '', width: '170px', render: j => <span className="row-actions" onClick={e => e.stopPropagation()}>
      {['RUNNING', 'STARTING', 'QUEUED'].includes(j.status) && <button onClick={() => act(j.id, 'pause')}>Pause</button>}
      {['PAUSED', 'PARTIAL', 'CANCELLED'].includes(j.status) && <button onClick={() => act(j.id, 'resume')}>Resume</button>}
      {!['COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED'].includes(j.status) && <button onClick={() => act(j.id, 'cancel')}>Cancel</button>}
      <a className="btn" href={`#report-${j.id}`}>Report</a></span> },
  ], [q.reload]); // eslint-disable-line react-hooks/exhaustive-deps
  return <section className="panel">
    <PanelHead label="JOBS" title="Audit jobs" />
    <VirtualTable rows={q.data?.items || []} columns={cols} rowKey={j => j.id} onRowClick={j => select(j.id)} loading={q.loading && !q.data}
      error={q.error} retry={q.reload} empty="No jobs yet." height={420} />
  </section>;
}
