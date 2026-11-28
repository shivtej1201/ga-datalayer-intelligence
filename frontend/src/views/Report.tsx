import { Download, Printer } from 'lucide-react';
import { exportUrl, qs } from '../api';
import { useQuery } from '../hooks';
import { Badge, ErrorBox, Loading, Mini, PanelHead } from '../components/ui';

const EXPORTS: [string, string][] = [['pages', 'Pages'], ['datalayer', 'Data Layer Events'], ['ga4', 'GA4 Events'], ['mappings', 'Event Mapping'],
  ['parameters', 'Parameters'], ['issues', 'Issues'], ['ecommerce', 'Ecommerce'], ['interactions', 'Interactions'], ['timeline', 'Timeline']];

export default function Report({ jobId, open }: { jobId: number | null; open: (id: number) => void }) {
  const q = useQuery<any>('/api/audit/report' + qs({ job_id: jobId ?? undefined }), [jobId]);
  const r = q.data;
  const scope = jobId ? { job_id: jobId } : {};
  return <section className="panel report" data-testid="report">
    <PanelHead label="AUDIT REPORT" title={jobId ? `Job #${jobId}` : 'All audited pages'}
      right={<button onClick={() => window.print()}><Printer size={14} /> Print</button>} />
    {q.error && <ErrorBox error={q.error} retry={q.reload} />}
    {!r && !q.error && <Loading />}
    {r && <>
      <div className="mini wide">
        <Mini n="Total URLs" v={r.total_urls} /><Mini n="Processed" v={r.processed} /><Mini n="Failed" v={r.failed} />
        <Mini n="Average health" v={r.average_health_score} />
        <Mini n="Data Layer coverage" v={`${r.data_layer_coverage}%`} /><Mini n="GA4 coverage" v={`${r.ga4_coverage}%`} />
        <Mini n="GTM coverage" v={`${r.gtm_coverage}%`} /><Mini n="Measurement ID coverage" v={`${r.measurement_id_coverage}%`} />
        <Mini n="Matched events" v={r.matched_events} /><Mini n="Unmatched events" v={r.unmatched_events} />
        <Mini n="Parameter mismatches" v={r.parameter_mismatches} /><Mini n="Critical issues" v={r.critical_issues} />
        <Mini n="Ecommerce issues" v={r.ecommerce_issues} />
      </div>
      <section className="grid two" style={{ marginTop: 16 }}>
        <div><h3>Top issues</h3><div className="table">{r.top_issues.map((i: any) => (
          <div className="row" key={i.issue_code + i.severity}><span>{i.issue_code}</span><span><Badge status={i.severity} /></span><span>{i.n}</span></div>))}</div></div>
        <div><h3>Lowest health pages</h3><div className="table">{r.lowest_health_pages.map((p: any) => (
          <div className="row clickable" key={p.id} onClick={() => open(p.id)}><span className="url">{p.url}</span><span>{p.health_score}</span>
            <span>{p.issue_count} issues</span></div>))}</div></div>
      </section>
      <h3>CSV exports</h3>
      <div className="exports wrap">{EXPORTS.map(([k, label]) => <a key={k} className="btn" href={exportUrl(k, scope)}><Download size={13} /> {label}</a>)}</div>
    </>}
  </section>;
}
