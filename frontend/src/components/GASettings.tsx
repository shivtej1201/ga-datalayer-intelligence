import { useEffect, useRef, useState } from 'react';
import { CheckCircle2, Eye, EyeOff, KeyRound, Trash2, Upload, Wifi, X } from 'lucide-react';
import { getJson, postJson } from '../api';
import { Badge } from './ui';

interface GAConfigView {
  configured: boolean; source: 'dashboard' | 'env' | 'none'; property_id: string | null; service_account: string | null;
  project_id: string | null; key_id_suffix: string | null; updated_at: string | null;
  measurement_id: string | null; api_secret_set: boolean; api_secret_suffix: string | null; measurement_protocol_configured: boolean;
}

/** GA4 / GA360 Data API keys. The key is sent once to the API, stored server-side, and never returned. */
export function GASettings({ onClose }: { onClose: () => void }) {
  const [cfg, setCfg] = useState<GAConfigView | null>(null);
  const [propertyId, setPropertyId] = useState('');
  const [keyText, setKeyText] = useState('');
  const [keyName, setKeyName] = useState('');
  const [measurementId, setMeasurementId] = useState('');
  const [apiSecret, setApiSecret] = useState('');
  const [showSecret, setShowSecret] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const first = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    getJson<GAConfigView>('/api/ga/config').then(c => { setCfg(c); setPropertyId(c.property_id || ''); setMeasurementId(c.measurement_id || ''); }).catch(e => setMsg({ kind: 'err', text: e.message }));
    first.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const pickFile = async (f?: File) => {
    if (!f) return;
    if (f.size > 20000) { setMsg({ kind: 'err', text: 'That file is too large to be a service-account key.' }); return; }
    setKeyText(await f.text()); setKeyName(f.name); setMsg(null);
  };

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label); setMsg(null);
    try { await fn(); } catch (e: any) { setMsg({ kind: 'err', text: e.message }); } finally { setBusy(null); }
  };

  const save = () => run('save', async () => {
    // Partial update: only changed fields are sent; secrets are sent once and then cleared from the page.
    const body: any = {};
    if (propertyId.trim() && (propertyId.trim() !== (cfg?.property_id || '') || keyText.trim())) body.property_id = propertyId.trim();
    if (keyText.trim()) body.credentials_json = keyText;
    if (measurementId.trim().toUpperCase() !== (cfg?.measurement_id || '')) body.measurement_id = measurementId.trim();
    if (apiSecret.trim()) body.api_secret = apiSecret.trim();
    const c = await postJson<GAConfigView>('/api/ga/config', body, 'PUT');
    setCfg(c); setKeyText(''); setKeyName(''); setApiSecret(''); setShowSecret(false);
    setMeasurementId(c.measurement_id || '');
    setMsg({ kind: 'ok', text: 'Saved on the server.' + (c.configured ? ' Use “Test connection” to verify Data API access.' : '') });
  });

  const clearSecret = () => run('clear', async () => {
    const c = await postJson<GAConfigView>('/api/ga/config', { clear_api_secret: true }, 'PUT');
    setCfg(c); setMsg({ kind: 'ok', text: 'API secret removed from the server.' });
  });

  const test = () => run('test', async () => {
    const r = await postJson<any>('/api/ga/test');
    setMsg(r.ok ? { kind: 'ok', text: `Connected to property ${r.property_id}: ${r.dimensions} dimensions, ${r.metrics} metrics` +
      ` (${r.custom_event_dimensions} custom event dimensions), ${r.events_last_7_days.toLocaleString()} events in the last 7 days.` }
      : { kind: 'err', text: r.error });
  });

  const remove = () => run('remove', async () => {
    if (!window.confirm('Remove the GA key saved on the server?')) return;
    const c = await postJson<GAConfigView>('/api/ga/config', undefined, 'DELETE');
    setCfg(c); setPropertyId(c.property_id || '');
    setMsg({ kind: 'ok', text: c.source === 'env' ? 'Removed. Falling back to the .env configuration.' : 'Removed.' });
  });

  const canSave = !!(keyText.trim() || apiSecret.trim() || measurementId.trim().toUpperCase() !== (cfg?.measurement_id || '')
    || (propertyId.trim() && propertyId.trim() !== (cfg?.property_id || '')));
  return (
    <div className="modal-backdrop" onMouseDown={e => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="ga-settings-title">
        <div className="head">
          <div><label>CONFIGURATION</label><h2 id="ga-settings-title">GA4 / GA360 settings</h2></div>
          <button aria-label="Close" onClick={onClose}><X size={15} /></button>
        </div>

        <div className="ga-status" data-testid="ga-status">
          {cfg?.configured
            ? <><CheckCircle2 size={16} className="ok-icon" /><div>
                <b>Keys configured</b> <Badge status={cfg.source === 'dashboard' ? 'SAVED' : 'FROM .ENV'} />
                <small>Property {cfg.property_id} · {cfg.service_account || '—'}{cfg.project_id ? ` · project ${cfg.project_id}` : ''}
                  {cfg.key_id_suffix ? ` · key …${cfg.key_id_suffix}` : ''}</small>
                <small>Measurement ID {cfg.measurement_id || '—'} · API secret {cfg.api_secret_set ? `••••${cfg.api_secret_suffix || ''}` : 'not set'}</small></div></>
            : <><KeyRound size={16} /><div><b>{cfg?.measurement_id || cfg?.api_secret_set ? 'Data API not configured' : 'Not configured'}</b>
                <small>Add the property ID and a service-account key.</small>
                {(cfg?.measurement_id || cfg?.api_secret_set) && <small>Measurement ID {cfg?.measurement_id || '—'} · API secret
                  {cfg?.api_secret_set ? ` ••••${cfg?.api_secret_suffix || ''}` : ' not set'}</small>}</div></>}
        </div>

        <h3 className="section-title">Data API (reports &amp; connection test)</h3>
        <label className="field">
          <span>GA4 Property ID</span>
          <input ref={first} value={propertyId} onChange={e => setPropertyId(e.target.value)} placeholder="123456789" inputMode="numeric" aria-label="GA4 Property ID"
            aria-describedby="pid-help" />
          <small id="pid-help">Numeric ID from GA Admin › Property settings (not the G-XXXX Measurement ID). GA360 uses the same ID.</small>
        </label>

        <div className="field">
          <span>Service account key (.json)</span>
          <div className="key-row">
            <button type="button" onClick={() => fileRef.current?.click()}><Upload size={14} /> Upload key file</button>
            <span className="muted">{keyName || (cfg?.source === 'dashboard' ? 'A key is saved — upload only to replace it' : 'or paste it below')}</span>
            <input ref={fileRef} type="file" accept=".json,application/json" hidden data-testid="ga-key-file"
              onChange={e => { pickFile(e.target.files?.[0]); e.target.value = ''; }} />
          </div>
          <textarea aria-label="Service account key JSON" value={keyText} onChange={e => { setKeyText(e.target.value); setKeyName(''); }}
            placeholder='{"type": "service_account", "project_id": "…", "private_key": "…", "client_email": "…"}' spellCheck={false} />
          <small>Create it in Google Cloud › IAM › Service accounts › Keys, enable the “Google Analytics Data API”, then add the
            service account’s email as <b>Viewer</b> in GA Admin › Property access management.</small>
        </div>

        <h3 className="section-title">Measurement ID &amp; Measurement Protocol</h3>
        <div className="two-fields">
          <label className="field">
            <span>Measurement ID</span>
            <input value={measurementId} onChange={e => setMeasurementId(e.target.value)} placeholder="G-XXXXXXXXXX" autoComplete="off" aria-label="Measurement ID" />
            <small>GA Admin › Data streams › your web stream. Audits flag pages tagged with a different G- ID.</small>
          </label>
          <label className="field">
            <span>API secret</span>
            <div className="secret-row">
              <input type={showSecret ? 'text' : 'password'} value={apiSecret} onChange={e => setApiSecret(e.target.value)}
                placeholder={cfg?.api_secret_set ? `Saved ••••${cfg.api_secret_suffix || ''} — enter to replace` : 'Measurement Protocol API secret'}
                autoComplete="new-password" spellCheck={false} aria-label="API secret" />
              <button type="button" onClick={() => setShowSecret(v => !v)} aria-label={showSecret ? 'Hide API secret' : 'Show API secret'}>
                {showSecret ? <EyeOff size={14} /> : <Eye size={14} />}</button>
            </div>
            <small>Data streams › your stream › Measurement Protocol API secrets. Stored server-side for Measurement Protocol use.
              {cfg?.api_secret_set && <> <button type="button" className="link" onClick={clearSecret} disabled={!!busy}>remove saved secret</button></>}</small>
          </label>
        </div>

        {msg && <div className={'notice ' + msg.kind} role={msg.kind === 'err' ? 'alert' : 'status'} data-testid="ga-msg">{msg.text}</div>}

        <div className="modal-actions">
          {cfg?.source === 'dashboard' && <button onClick={remove} disabled={!!busy}><Trash2 size={14} /> Remove</button>}
          <span style={{ flex: 1 }} />
          <button onClick={test} disabled={!!busy || !cfg?.configured}><Wifi size={14} /> {busy === 'test' ? 'Testing…' : 'Test connection'}</button>
          <button className="primary" onClick={save} disabled={!!busy || !canSave}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
        </div>
        <p className="fine">Keys and the API secret are stored only on the API server (backend/secrets, git-ignored) and are never sent back to the browser.
          They can be changed only from the machine running the API.</p>
      </div>
    </div>
  );
}
