import { useEffect, useRef, useState } from 'react';
import { CheckCircle2, KeyRound, Trash2, Upload, Wifi, X } from 'lucide-react';
import { getJson, postJson } from '../api';
import { Badge } from './ui';

interface GAConfigView {
  configured: boolean; source: 'dashboard' | 'env' | 'none'; property_id: string | null; service_account: string | null;
  project_id: string | null; key_id_suffix: string | null; updated_at: string | null;
}

/** GA4 / GA360 Data API keys. The key is sent once to the API, stored server-side, and never returned. */
export function GASettings({ onClose }: { onClose: () => void }) {
  const [cfg, setCfg] = useState<GAConfigView | null>(null);
  const [propertyId, setPropertyId] = useState('');
  const [keyText, setKeyText] = useState('');
  const [keyName, setKeyName] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const first = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    getJson<GAConfigView>('/api/ga/config').then(c => { setCfg(c); setPropertyId(c.property_id || ''); }).catch(e => setMsg({ kind: 'err', text: e.message }));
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
    const body: any = { property_id: propertyId };
    if (keyText.trim()) body.credentials_json = keyText;
    const c = await postJson<GAConfigView>('/api/ga/config', body, 'PUT');
    setCfg(c); setKeyText(''); setKeyName('');                  // the key is not kept in the browser
    setMsg({ kind: 'ok', text: 'Saved on the server. Use “Test connection” to verify access.' });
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

  const canSave = propertyId.trim() && (keyText.trim() || cfg?.source === 'dashboard');
  return (
    <div className="modal-backdrop" onMouseDown={e => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="ga-settings-title">
        <div className="head">
          <div><label>CONFIGURATION</label><h2 id="ga-settings-title">GA4 / GA360 Data API</h2></div>
          <button aria-label="Close" onClick={onClose}><X size={15} /></button>
        </div>

        <div className="ga-status" data-testid="ga-status">
          {cfg?.configured
            ? <><CheckCircle2 size={16} className="ok-icon" /><div>
                <b>Keys configured</b> <Badge status={cfg.source === 'dashboard' ? 'SAVED' : 'FROM .ENV'} />
                <small>Property {cfg.property_id} · {cfg.service_account || '—'}{cfg.project_id ? ` · project ${cfg.project_id}` : ''}
                  {cfg.key_id_suffix ? ` · key …${cfg.key_id_suffix}` : ''}</small></div></>
            : <><KeyRound size={16} /><div><b>Not configured</b><small>Add the property ID and a service-account key.</small></div></>}
        </div>

        <label className="field">
          <span>GA4 Property ID</span>
          <input ref={first} value={propertyId} onChange={e => setPropertyId(e.target.value)} placeholder="123456789" inputMode="numeric"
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

        {msg && <div className={'notice ' + msg.kind} role={msg.kind === 'err' ? 'alert' : 'status'} data-testid="ga-msg">{msg.text}</div>}

        <div className="modal-actions">
          {cfg?.source === 'dashboard' && <button onClick={remove} disabled={!!busy}><Trash2 size={14} /> Remove</button>}
          <span style={{ flex: 1 }} />
          <button onClick={test} disabled={!!busy || !cfg?.configured}><Wifi size={14} /> {busy === 'test' ? 'Testing…' : 'Test connection'}</button>
          <button className="primary" onClick={save} disabled={!!busy || !canSave}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
        </div>
        <p className="fine">Keys are stored only on the API server (backend/secrets, git-ignored) and are never sent back to the browser.
          They can be changed only from the machine running the API.</p>
      </div>
    </div>
  );
}
