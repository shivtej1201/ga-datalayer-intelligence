import { memo, useMemo, useState } from 'react';
import { Activity, AlertTriangle, Clock3, Database, Download, Radio } from 'lucide-react';
import { exportUrl } from '../api';
import { usePaged, useQuery } from '../hooks';
import { Column, VirtualTable } from '../components/VirtualTable';
import { Badge, ErrorBox, Loading, Metric, PanelHead, fmtClock, fmtMs, parseJson } from '../components/ui';

const TABS = ['Overview', 'Data Layer', 'GA4', 'Parameters', 'Timeline', 'Interactions', 'Issues', 'Ecommerce'] as const;
type Tab = typeof TABS[number];

export default function PageDetail({ pageId, onBack }: { pageId: number; onBack: () => void }) {
  const [tab, setTab] = useState<Tab>('Overview');
  const [seen, setSeen] = useState<Set<Tab>>(new Set(['Overview']));
  const ov = useQuery<any>(`/api/pages/${pageId}/overview`);
  const select = (t: Tab) => { setTab(t); setSeen(s => new Set(s).add(t)); };
  const p = ov.data?.page;
  return <div className="detail">
    <button className="back" onClick={onBack}>← Back</button>
    {ov.error && <ErrorBox error={ov.error} retry={ov.reload} />}
    {!p && !ov.error && <Loading />}
    {p && <>
      <section className="panel hero">
        <label>PAGE DETAIL</label><h2>{p.url}</h2>
        {p.error_code && <p className="badText">{p.error_code}: {p.error}</p>}
        <div className="detail-metrics">
          <Metric icon={<Activity />} label="HEALTH" value={p.health_score ?? 0} />
          <Metric icon={<Database />} label="DATA LAYER" value={p.dl_count} />
          <Metric icon={<Radio />} label="GA OBSERVATIONS" value={p.ga_count} />
          <Metric icon={<AlertTriangle />} label="ISSUES" value={p.issue_count} />
        </div>
      </section>
      <nav className="tabs" role="tablist">{TABS.map(t => (
        <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? 'active' : ''} onClick={() => select(t)}>{t}</button>))}
        <a className="btn" href={exportUrl('timeline', { page_id: pageId })}><Download size={13} /> Timeline CSV</a></nav>
      {/* Tabs mount on first visit only and stay mounted (cached) afterwards: each loads independently. */}
      {Array.from(seen).map(t => <div key={t} hidden={t !== tab} role="tabpanel">{renderTab(t, pageId, ov.data)}</div>)}
    </>}
  </div>;
}

function renderTab(t: Tab, id: number, ov: any) {
  switch (t) {
    case 'Overview': return <OverviewTab ov={ov} />;
    case 'Data Layer': return <DataLayerTab id={id} />;
    case 'GA4': return <GATab id={id} />;
    case 'Parameters': return <ParamsTab id={id} />;
    case 'Timeline': return <TimelineTab id={id} />;
    case 'Interactions': return <InteractionsTab id={id} />;
    case 'Issues': return <IssuesTab id={id} />;
    case 'Ecommerce': return <EcommerceTab id={id} />;
  }
}

const OverviewTab = memo(function OverviewTab({ ov }: { ov: any }) {
  const p = ov.page, hb = p.health_breakdown;
  return <>
    <section className="signal-strip">{ov.signals.map((x: any, i: number) => (
      <div key={i} title={x.evidence}><small>{x.signal_type}</small><b>{x.signal_value}</b></div>))}</section>
    <section className="grid two">
      <div className="panel"><PanelHead label="HEALTH SCORE" title={`Why this page scores ${p.health_score}`} />
        {hb?.dimensions?.length ? <div className="table">{hb.dimensions.map((d: any) => (
          <div className="row dims" key={d.dimension}><span>{d.dimension.replace(/_/g, ' ')}</span>
            <span>{d.points}/{d.weight}</span><span className="muted">{d.explanation}</span></div>))}
          <small className="reason">{hb.explanation}</small></div> : <p className="muted">{hb?.explanation || 'No breakdown.'}</p>}
      </div>
      <div className="panel"><PanelHead label="RUN" title="Execution" />
        <div className="kv">
          <span>Status code</span><b>{p.status_code ?? '—'}</b><span>Attempts</span><b>{p.attempts}</b>
          <span>Duration</span><b>{fmtMs(p.duration_ms)}</b><span>Navigation</span><b>{fmtMs(p.timings?.navigation_ms)}</b>
          <span>Observation</span><b>{fmtMs(p.timings?.observe_ms)}</b><span>Probe</span><b>{fmtMs(p.timings?.probe_ms)}</b>
          <span>GTM</span><b><Badge status={p.gtm_status} /></b><span>Measurement IDs</span><b>{p.measurement_ids || '—'}</b>
        </div></div>
    </section>
  </>;
});

function useSection(id: number, section: string, params: Record<string, any> = {}) {
  return usePaged<any>(`/api/pages/${id}/${section}`, params, 200);
}

function Section({ title, label, p, cols, rowHeight }: { title: string; label: string; p: ReturnType<typeof useSection>; cols: Column<any>[]; rowHeight?: number }) {
  return <section className="panel"><PanelHead label={label} title={title} />
    <VirtualTable rows={p.items} columns={cols} rowKey={r => r.id} loading={p.loading} error={p.error} retry={p.reload}
      hasMore={p.hasMore} onLoadMore={p.loadMore} total={p.total} rowHeight={rowHeight} /></section>;
}

const Json = ({ s }: { s: string }) => <code className="json" title={s}>{s}</code>;

const DataLayerTab = ({ id }: { id: number }) => {
  const p = useSection(id, 'datalayer');
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'seq', label: '#', width: '45px', render: r => r.seq },
    { key: 'ts', label: 'Time', width: '105px', render: r => fmtClock(r.timestamp_ms) },
    { key: 'name', label: 'Event', width: 'minmax(0,1fr)', render: r => <>{r.event_name}{r.is_lifecycle ? <small className="muted"> lifecycle</small> : null}</> },
    { key: 'trig', label: 'Trigger', width: '150px', render: r => <Badge status={r.trigger_type} /> },
    { key: 'payload', label: 'Payload', width: 'minmax(0,2.5fr)', hideMobile: true, render: r => <Json s={r.payload_json} /> },
  ], []);
  return <Section label="DATA LAYER" title="Captured pushes" p={p} cols={cols} />;
};

const GATab = ({ id }: { id: number }) => {
  const p = useSection(id, 'ga');
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'ts', label: 'Time', width: '105px', render: r => fmtClock(r.timestamp_ms) },
    { key: 'name', label: 'Event', width: 'minmax(0,1fr)', render: r => r.event_name },
    { key: 'mid', label: 'Measurement ID', width: '130px', render: r => r.measurement_id },
    { key: 'trig', label: 'Trigger', width: '150px', hideMobile: true, render: r => <Badge status={r.trigger_type} /> },
    { key: 'type', label: 'Transport', width: '90px', hideMobile: true, render: r => `${r.request_type || ''} ${r.response_status ?? ''}` },
    { key: 'params', label: 'Parameters', width: 'minmax(0,2fr)', hideMobile: true, render: r => <Json s={r.params_json} /> },
  ], []);
  return <Section label="GA4" title="Network observations" p={p} cols={cols} />;
};

const ParamsTab = ({ id }: { id: number }) => {
  const [status, setStatus] = useState('');
  const p = useSection(id, 'parameters', { status });
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'ev', label: 'Event', width: 'minmax(0,1fr)', render: r => r.event_name },
    { key: 'name', label: 'Parameter', width: 'minmax(0,1.3fr)', render: r => r.parameter_name },
    { key: 'dl', label: 'Data Layer', width: 'minmax(0,1fr)', render: r => <Json s={r.dl_value_json} /> },
    { key: 'ga', label: 'GA4', width: 'minmax(0,1fr)', render: r => <Json s={r.ga_value_json} /> },
    { key: 'types', label: 'Types', width: '120px', hideMobile: true, render: r => `${r.dl_type ?? '—'} / ${r.ga_type ?? '—'}` },
    { key: 'st', label: 'Status', width: '170px', render: r => <Badge status={r.status} /> },
  ], []);
  return <section className="panel"><PanelHead label="PARAMETERS" title="Data Layer → normalized → GA4 comparison"
    right={<select aria-label="Parameter status" className="select" value={status} onChange={e => setStatus(e.target.value)}>
      <option value="">All statuses</option>{['COMMON', 'MISSING_IN_GA', 'MISSING_IN_DATA_LAYER', 'VALUE_MISMATCH', 'TYPE_MISMATCH']
        .map(s => <option key={s}>{s}</option>)}</select>} />
    <VirtualTable rows={p.items} columns={cols} rowKey={r => r.id} loading={p.loading} error={p.error} retry={p.reload}
      hasMore={p.hasMore} onLoadMore={p.loadMore} total={p.total} empty="No correlated events to compare." /></section>;
};

const TimelineTab = ({ id }: { id: number }) => {
  const p = useSection(id, 'timeline');
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'ts', label: 'Time', width: '110px', render: r => <><Clock3 size={12} /> {fmtClock(r.timestamp_ms)}</> },
    { key: 'type', label: 'Type', width: '170px', render: r => <span className={'tl-type t-' + r.event_type}>{r.event_type}</span> },
    { key: 'name', label: 'Event', width: 'minmax(0,1fr)', render: r => r.event_name || '—' },
    { key: 'src', label: 'Source', width: '150px', hideMobile: true, render: r => r.source },
    { key: 'rel', label: 'Linked', width: 'minmax(0,1fr)', hideMobile: true,
      render: r => parseJson<any[]>(r.related_json, []).map(x => `${x.kind}${x.id ?? x.seq ?? ''}`).join(', ') || '—' },
  ], []);
  return <Section label="RUNTIME TIMELINE" title="What happened on the page (ms precision)" p={p} cols={cols} rowHeight={36} />;
};

const InteractionsTab = ({ id }: { id: number }) => {
  const p = useSection(id, 'interactions');
  const cols = useMemo<Column<any>[]>(() => [
    { key: 'type', label: 'Type', width: '80px', render: r => r.interaction_type },
    { key: 'st', label: 'Probe', width: '110px', render: r => r.probe_status ? <Badge status={r.probe_status} /> : <span className="muted">user/page</span> },
    { key: 'label', label: 'Label', width: 'minmax(0,1fr)', render: r => r.label || '—' },
    { key: 'sel', label: 'Selector', width: 'minmax(0,1fr)', hideMobile: true, render: r => <code>{r.selector}</code> },
    { key: 'reason', label: 'Reason / category', width: '180px', render: r => r.probe_reason || r.category || '—' },
  ], []);
  return <Section label="SAFE INTERACTION PROBE" title="Every probe decision is recorded" p={p} cols={cols} />;
};

const IssuesTab = ({ id }: { id: number }) => {
  const p = useSection(id, 'issues');
  const [open, setOpen] = useState<number | null>(null);
  return <section className="panel"><PanelHead label="FINDINGS" title="Why this page needs attention" />
    {p.error && <ErrorBox error={p.error} retry={p.reload} />}{p.loading && <Loading />}
    {p.items.map(x => (
      <div className="finding" key={x.id}>
        <Badge status={x.severity} />
        <div><b>{x.title}</b><small>{x.issue_code}{x.event_name ? ` · ${x.event_name}` : ''}{x.parameter ? `.${x.parameter}` : ''}
          {x.occurrences > 1 ? ` · ×${x.occurrences}` : ''} · {x.description}</small>
          <button className="link" onClick={() => setOpen(open === x.id ? null : x.id)}>{open === x.id ? 'Hide' : 'Show'} evidence</button>
          {open === x.id && <pre className="evidence">{JSON.stringify(parseJson(x.evidence_json, {}), null, 2)}</pre>}</div>
      </div>))}
    {!p.loading && !p.items.length && <div className="state-msg empty">No issues on this page.</div>}
  </section>;
};

const EcommerceTab = ({ id }: { id: number }) => {
  const p = useSection(id, 'ecommerce');
  return <section className="panel"><PanelHead label="ECOMMERCE" title="Ecommerce validation" />
    {p.error && <ErrorBox error={p.error} retry={p.reload} />}{p.loading && <Loading />}
    {p.items.map(e => <div className="comparison" key={e.id}>
      <div className="comp-head"><div><b>{e.event_name}</b><span>{e.finding_count} findings</span></div><Badge status={e.status} /></div>
      {parseJson<any[]>(e.findings_json, []).map((f, i) => <div className="finding" key={i}><Badge status={f.severity} />
        <div><b>{f.code}</b><small>{f.message}</small></div></div>)}
    </div>)}
    {!p.loading && !p.items.length && <div className="state-msg empty">No ecommerce events on this page.</div>}
  </section>;
};
