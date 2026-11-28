import { memo, useRef, useState } from 'react';
import { Activity, Cpu, Database, Download, Layers, Pause, Play, Radio, ShieldAlert, Square, Upload } from 'lucide-react';
import { exportUrl, getJson, postJson, uploadFile } from '../api';
import { useJobStream, useQuery } from '../hooks';
import { Badge, ErrorBox, Metric, Mini, PanelHead, fmtMs } from '../components/ui';

const TERMINAL = ['COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED'];

export function Overview({ jobId, setJobId, open }: { jobId: number | null; setJobId: (id: number) => void; open: (id: number) => void }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [upload, setUpload] = useState<{ phase: string; fraction: number } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const job = useJobStream(jobId);
  const running = job && !TERMINAL.includes(job.status);
  const summary = useQuery('/api/audit/summary', [job?.processed_urls], running ? undefined : 15000);
  const s = summary.data || {};

  const report = (r: any) => `${r.accepted_urls} accepted · ${r.duplicates} duplicates · ${r.invalid_urls} invalid` +
    (r.blank_rows ? ` · ${r.blank_rows} blank` : '') + ` (of ${r.total_rows} rows)`;

  const start = async (urls: string[]) => {
    setBusy(true); setMsg(null);
    try {
      let r: any = null;
      if (urls.length) r = await postJson('/api/urls/bulk', { urls });
      const j = await postJson('/api/jobs', {});
      setJobId(j.id);
      setMsg({ kind: 'ok', text: (r ? report(r) + ' — ' : '') + `job #${j.id} queued with ${j.total_urls} URLs` });
      setText('');
    } catch (e: any) { setMsg({ kind: 'err', text: e.message }); } finally { setBusy(false); }
  };

  const onFile = async (f: File | undefined) => {
    if (!f) return;
    setMsg(null); setUpload({ phase: 'Uploading', fraction: 0 });
    try {
      const r = await uploadFile('/api/urls/csv?async=true', f, fr => setUpload({ phase: 'Uploading', fraction: fr }));
      let st: any = r;
      while (st.status === 'RUNNING') {                 // server-side import progress (bytes processed)
        await new Promise(res => setTimeout(res, 400));
        st = await getJson(`/api/urls/imports/${r.import_id}`);
        setUpload({ phase: 'Importing', fraction: st.progress ?? 0 });
      }
      setUpload(null);
      setMsg(st.status === 'COMPLETED' ? { kind: 'ok', text: `${f.name}: ${report(st)}. Press Run to audit.` }
        : { kind: 'err', text: `${f.name}: ${st.error || 'import failed'}` });
    } catch (e: any) { setUpload(null); setMsg({ kind: 'err', text: e.message }); }
    if (fileRef.current) fileRef.current.value = '';
  };

  const list = text.split(/[\n,]/).map(x => x.trim()).filter(Boolean);
  return <>
    <section className="ingest">
      <div className="ingest-icon"><Layers /></div>
      <div className="ingest-copy"><b>Audit URLs</b>
        <small>Paste URLs or import a CSV. URLs are validated, normalized and de-duplicated before any browser work.</small></div>
      <textarea aria-label="URLs to audit" value={text} onChange={e => setText(e.target.value)}
        placeholder={'https://example.com/product\nhttps://example.com/checkout'} />
      <div className="ingest-actions">
        <button className="primary" onClick={() => start(list)} disabled={busy} data-testid="run">
          <Play size={14} /> {busy ? 'Starting…' : list.length ? `Run (${list.length})` : 'Run pending'}</button>
        <button onClick={() => fileRef.current?.click()} disabled={!!upload}><Upload size={14} /> CSV</button>
        <input ref={fileRef} type="file" accept=".csv,.txt,.tsv,text/csv" hidden data-testid="csv-input" onChange={e => onFile(e.target.files?.[0])} />
      </div>
    </section>
    {upload && <div className="progress-line" aria-label="import progress"><span>{upload.phase} {Math.round(upload.fraction * 100)}%</span>
      <div className="bar"><i style={{ width: `${upload.fraction * 100}%` }} /></div></div>}
    {msg && <div className={'notice ' + msg.kind} data-testid="notice">{msg.text}</div>}
    {job && <JobPanel job={job} />}
    {summary.error && <ErrorBox error={summary.error} retry={summary.reload} />}
    <section className="cards">
      <Metric icon={<Activity />} label="URLS" value={(s.urls ?? 0).toLocaleString()} />
      <Metric icon={<Database />} label="DATA LAYER EVENTS" value={(s.dl_events ?? 0).toLocaleString()} />
      <Metric icon={<Radio />} label="GA NETWORK EVENTS" value={(s.ga_observations ?? 0).toLocaleString()} />
      <Metric icon={<ShieldAlert />} label="AVG HEALTH" value={`${s.avg_health ?? 0}%`} />
    </section>
    <section className="grid two">
      <RecentPages open={open} refreshKey={job?.processed_urls} />
      <div className="panel">
        <PanelHead label="CORRELATION" title="Implementation health" />
        <div className="score"><strong>{s.avg_health ?? 0}</strong><span>Average health</span></div>
        <div className="mini"><Mini n="Matched" v={s.matched ?? 0} /><Mini n="Unmatched" v={s.unmatched ?? 0} />
          <Mini n="Mismatch" v={s.mismatch ?? 0} /><Mini n="Critical" v={s.critical_issues ?? 0} /></div>
        <div className="exports"><a className="btn" href={exportUrl('pages')}><Download size={14} /> Export pages</a>
          <a className="btn" href={exportUrl('issues')}><Download size={14} /> Export issues</a></div>
      </div>
    </section>
    <ResourceMonitor active={!!running} />
  </>;
}

const JobPanel = memo(function JobPanel({ job }: { job: any }) {
  const act = async (a: string) => { try { await postJson(`/api/jobs/${job.id}/${a}`); } catch { /* status stream shows outcome */ } };
  const pct = Math.round((job.progress || 0) * 100);
  const live = !TERMINAL.includes(job.status);
  const m = job.metrics || {};
  return (
    <section className="panel job" data-testid="job-panel">
      <PanelHead label={`JOB #${job.id}`} title="Live audit status" right={<Badge status={job.status} />} />
      <div className="bar big"><i style={{ width: pct + '%' }} /></div>
      <div className="job-stats">
        <span><b>{job.processed_urls}</b>/{job.total_urls} processed ({pct}%)</span>
        <span><b>{job.completed_urls}</b> completed</span><span className={job.failed_urls ? 'badText' : ''}><b>{job.failed_urls}</b> failed</span>
        <span><b>{job.skipped_urls ?? 0}</b> skipped</span>
        <span>concurrency <b>{job.live?.concurrency?.limit ?? '—'}</b> ({job.live?.active_urls ?? 0} active)</span>
        <span><b>{m.urls_per_sec ?? '—'}</b> URLs/s</span><span>avg <b>{fmtMs(m.url_duration_ms?.avg)}</b></span>
      </div>
      {live && <div className="exports">
        {job.status === 'PAUSED' ? <button onClick={() => act('resume')}><Play size={14} /> Resume</button>
          : <button onClick={() => act('pause')}><Pause size={14} /> Pause</button>}
        <button onClick={() => act('cancel')}><Square size={14} /> Cancel</button></div>}
      {!live && job.status !== 'COMPLETED' && job.url_states?.PENDING > 0 &&
        <div className="exports"><button onClick={() => act('resume')}><Play size={14} /> Resume {job.url_states.PENDING} remaining</button></div>}
    </section>
  );
});

const RecentPages = memo(function RecentPages({ open, refreshKey }: { open: (id: number) => void; refreshKey: unknown }) {
  const q = useQuery<any>('/api/audit/pages?limit=12', [refreshKey]);
  return (
    <div className="panel">
      <PanelHead label="RECENT PAGES" title="Runtime audit results" />
      {q.error && <ErrorBox error={q.error} retry={q.reload} />}
      <div className="table"><div className="row th"><span>URL</span><span>DL</span><span>GA</span><span>Health</span><span /></div>
        {(q.data?.items || []).map((p: any) => (
        <div className="row clickable" key={p.id} onClick={() => open(p.id)} tabIndex={0} onKeyDown={e => e.key === 'Enter' && open(p.id)}>
          <span className="url" title={p.url}>{p.url}</span><span>{p.dl_count}</span><span>{p.ga_count}</span>
          <span className={p.health_score < 60 ? 'badText' : ''}>{p.error_code ? <Badge status={p.error_code} /> : p.health_score ?? 0}</span><span>›</span>
        </div>))}
        {q.data && !q.data.items.length && <div className="state-msg empty">No pages audited yet.</div>}
      </div>
    </div>
  );
});

const ResourceMonitor = memo(function ResourceMonitor({ active }: { active: boolean }) {
  const q = useQuery<any>('/api/system/metrics', [], active ? 2000 : 10000);
  const m = q.data;
  if (!m) return null;
  const r = m.resources || {}, b = m.browser || {};
  return (
    <section className="panel">
      <PanelHead label="RESOURCE MONITOR" title="Crawler runtime" right={<Cpu size={16} />} />
      <div className="mini wide">
        <Mini n="CPU" v={`${r.cpu_percent ?? 0}%`} /><Mini n="RAM (api+browsers)" v={`${Math.round((r.rss_mb || 0) + (r.browser_rss_mb || 0))} MB`} />
        <Mini n="Browsers / pages" v={`${b.active_browsers ?? 0} / ${b.active_pages ?? 0}`} />
        <Mini n="Concurrency" v={`${m.concurrency?.limit ?? '—'} (max ${m.concurrency?.max ?? '—'})`} />
        <Mini n="URLs processed" v={m.urls_processed ?? 0} /><Mini n="URLs / sec" v={m.urls_per_sec ?? 0} />
        <Mini n="Avg URL" v={fmtMs(m.url_duration_ms?.avg)} /><Mini n="DB write / page" v={fmtMs(m.db?.write_per_page_ms?.avg)} />
        <Mini n="GA events" v={m.counters?.ga_events ?? 0} /><Mini n="DL events" v={m.counters?.dl_events ?? 0} />
        <Mini n="Issues" v={m.counters?.issues ?? 0} /><Mini n="Error rate" v={`${((m.error_rate || 0) * 100).toFixed(1)}%`} />
      </div>
      {m.concurrency?.reason && <small className="reason">Concurrency: {m.concurrency.reason}</small>}
    </section>
  );
});
