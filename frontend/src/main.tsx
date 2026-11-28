import React, { Suspense, lazy, useCallback, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { RefreshCw, Settings, Tag } from 'lucide-react';
import { getJson, postJson } from './api';
import { GASettings } from './components/GASettings';
import { ErrorBoundary, Loading } from './components/ui';
import { Overview } from './views/Overview';
import { Issues, Jobs, Mapping, Pages } from './views/Lists';
import './styles.css';

// Heavy, less frequently used views are code-split and loaded on demand.
const PageDetail = lazy(() => import('./views/PageDetail'));
const Report = lazy(() => import('./views/Report'));

type Route = { view: string; id: number | null };
const NAV: [string, string][] = [['overview', 'Overview'], ['mapping', 'Event Mapping'], ['pages', 'Page Audit'], ['issues', 'Issues'],
  ['jobs', 'Jobs'], ['report', 'Report']];

function parseHash(): Route {
  const m = window.location.hash.replace(/^#/, '').match(/^([a-z]+)(?:-(\d+))?$/);
  return m ? { view: m[1], id: m[2] ? Number(m[2]) : null } : { view: 'overview', id: null };
}

function App() {
  const [route, setRoute] = useState<Route>(parseHash);
  const [jobId, setJobIdState] = useState<number | null>(() => Number(sessionStorageGet('jobId')) || null);
  const [syncing, setSyncing] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [gaConfigured, setGaConfigured] = useState<boolean | null>(null);
  const refreshGa = useCallback(() => { getJson('/api/ga/status').then(r => setGaConfigured(r.configured)).catch(() => setGaConfigured(null)); }, []);
  useEffect(refreshGa, [refreshGa]);
  const closeSettings = useCallback(() => { setShowSettings(false); refreshGa(); }, [refreshGa]);
  useEffect(() => {
    const on = () => setRoute(parseHash());
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  const go = useCallback((view: string, id?: number | null) => { window.location.hash = id ? `${view}-${id}` : view; }, []);
  const open = useCallback((id: number) => go('page', id), [go]);
  const setJobId = useCallback((id: number) => { setJobIdState(id); sessionStorageSet('jobId', String(id)); }, []);
  const sync = async () => { setSyncing(true); try { await postJson('/api/ga/sync'); } catch { /* shown in GA status */ } setSyncing(false); };
  const reportJob = route.view === 'report' ? route.id ?? jobId : null;

  return <div className="app">
    <aside>
      <div className="brand"><div className="logo">DL</div><div><b>GA Intelligence</b><small>RUNTIME IMPLEMENTATION</small></div></div>
      <nav aria-label="Main">{NAV.map(([k, v]) => <button key={k} className={route.view === k ? 'active' : ''} onClick={() => go(k)}>{v}</button>)}
        <button onClick={() => setShowSettings(true)}><Settings size={14} /> GA4 / GA360 settings</button></nav>
      <div className="side-note"><Tag size={14} /><span>GA4 remains the source of truth. Runtime Data Layer evidence is the implementation layer.</span></div>
      <footer>v0.6.0 • standalone</footer>
    </aside>
    <main>
      <header>
        <div><label>IMPLEMENTATION INTELLIGENCE</label><h1>GA Data Layer Command Center</h1>
          <p>See what the page pushes, what GA receives, how it was triggered, and exactly where the two diverge.</p></div>
        <div className="actions">
          <button onClick={() => setShowSettings(true)} data-testid="open-ga-settings">
            <span className={'dot-status ' + (gaConfigured ? 'on' : 'off')} aria-hidden /> <Settings size={15} /> GA settings</button>
          <button onClick={sync} disabled={syncing || !gaConfigured} title={gaConfigured ? '' : 'Configure GA4 keys first'}><RefreshCw size={15} className={syncing ? 'spin' : ''} /> Sync GA4</button></div>
      </header>
      <ErrorBoundary resetKey={route.view + route.id}>
        <Suspense fallback={<Loading />}>
          {route.view === 'overview' && <Overview jobId={jobId} setJobId={setJobId} open={open} />}
          {route.view === 'mapping' && <Mapping />}
          {route.view === 'pages' && <Pages open={open} />}
          {route.view === 'issues' && <Issues open={open} />}
          {route.view === 'jobs' && <Jobs select={id => { setJobId(id); go('overview'); }} />}
          {route.view === 'report' && <Report jobId={reportJob} open={open} />}
          {route.view === 'page' && route.id && <PageDetail key={route.id} pageId={route.id} onBack={() => window.history.back()} />}
        </Suspense>
      </ErrorBoundary>
      {showSettings && <GASettings onClose={closeSettings} />}
      <div className="bottom"><span>Runtime evidence is captured before page JavaScript executes.</span><span>Never stores GA credentials in the browser.</span></div>
    </main>
  </div>;
}

function sessionStorageGet(k: string) { try { return window.sessionStorage.getItem(k); } catch { return null; } }
function sessionStorageSet(k: string, v: string) { try { window.sessionStorage.setItem(k, v); } catch { /* private mode */ } }

createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>);
