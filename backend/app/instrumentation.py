"""In-page instrumentation injected with ``context.add_init_script`` (US-08).

Design notes
------------
* Runs before any application script in the top frame only.
* ``window.dataLayer`` is an accessor: late creation (``window.dataLayer = []``)
  and replacement are both observed. Items already in an assigned array are
  recorded with ``source: "assignment"``.
* ``push`` is an accessor on each instrumented array. Whoever replaces it (GTM
  does) is wrapped transparently, so capture never depends on load order and
  the original behaviour/return value are preserved. A re-entrancy set keyed by
  item identity prevents the same push being recorded twice when wrappers chain.
* ``gtag(...)`` pushes an ``Arguments`` object; these are recorded as gtag calls,
  not Data Layer events.
* Every record carries a page-wide sequence number, an epoch timestamp
  (``performance.timeOrigin + performance.now()``) comparable with network
  timestamps, ``document.readyState``, the DOM event being dispatched (strong
  trigger evidence) and the calling script URL when observable.
* All buffers are bounded; payload clones are depth/size limited and cycle and
  DOM-node safe. Truncation is reported, never silent.
"""
from __future__ import annotations

import json

_TEMPLATE = r"""(() => {
  if (window.top !== window || window.__DL_CAPTURE__) return;
  const CFG = __CFG__;
  const T = () => performance.timeOrigin + performance.now();
  let seq = 0;
  const s = { pushes: [], gtag: [], interactions: [], overflow: { pushes: 0, gtag: 0, interactions: 0 },
              replacements: [], errors: 0 };
  const instrumented = new WeakSet();
  const wrappers = new WeakSet();
  const active = new Set();
  let gtagDepth = 0;
  let current = undefined;
  let generation = 0;

  const isNode = v => typeof Node !== 'undefined' && v instanceof Node;
  function clone(v) {
    let truncated = false, budget = CFG.maxBytes;
    const seen = new WeakSet();
    const walk = (x, d) => {
      if (budget <= 0) { truncated = true; return '[truncated]'; }
      if (x === null || x === undefined) return x === undefined ? null : x;
      const t = typeof x;
      if (t === 'string') { budget -= x.length; if (x.length > CFG.maxStr) { truncated = true; return x.slice(0, CFG.maxStr); } return x; }
      if (t === 'number' || t === 'boolean') { budget -= 8; return Number.isFinite(x) || t === 'boolean' ? x : String(x); }
      if (t === 'bigint') return x.toString();
      if (t === 'function') return '[function]';
      if (t === 'symbol') return x.toString();
      if (isNode(x)) { budget -= 40; return '<' + (x.nodeName || 'node').toLowerCase() + (x.id ? '#' + x.id : '') + '>'; }
      if (x === window || x === document) return '[window]';
      if (seen.has(x)) return '[circular]';
      if (d >= CFG.maxDepth) { truncated = true; return '[max-depth]'; }
      seen.add(x);
      if (x instanceof Date) return x.toISOString();
      if (Array.isArray(x) || Object.prototype.toString.call(x) === '[object Arguments]') {
        const n = Math.min(x.length, 500); const out = new Array(n);
        for (let i = 0; i < n; i++) out[i] = walk(x[i], d + 1);
        if (x.length > n) truncated = true;
        return out;
      }
      const out = {}; let k = 0;
      for (const key in x) {
        if (!Object.prototype.hasOwnProperty.call(x, key)) continue;
        if (++k > 300) { truncated = true; break; }
        budget -= key.length;
        let val; try { val = x[key]; } catch (_) { val = '[unreadable]'; }
        out[key] = walk(val, d + 1);
      }
      return out;
    };
    let value;
    try { value = walk(v, 0); } catch (_) { value = String(v); truncated = true; }
    return { value, truncated };
  }

  function callerScript() {
    try {
      const lines = (new Error().stack || '').split('\n');
      for (let i = 1; i < lines.length; i++) {
        const m = lines[i].match(/(https?:\/\/[^\s)]+?):\d+:\d+/);
        if (m) return m[1];
      }
    } catch (_) {}
    return null;
  }

  function meta(source) {
    const ev = window.event;
    return { seq: ++seq, timestamp_ms: T(), source, ready_state: document.readyState,
             dispatch_event: ev && ev.type ? ev.type : null, dispatch_trusted: ev ? !!ev.isTrusted : null,
             probe_id: window.__DL_PROBE__ || null, script: callerScript(), generation };
  }

  function recordGtag(args, source) {
    if (s.gtag.length >= CFG.maxEvents) { s.overflow.gtag++; return; }
    const c = clone(Array.prototype.slice.call(args));
    s.gtag.push(Object.assign(meta(source), { args: c.value, truncated: c.truncated }));
  }

  function record(item, source, gen) {
    try {
      if (item && Object.prototype.toString.call(item) === '[object Arguments]') {
        if (gtagDepth > 0) return;          // already recorded by the gtag wrapper
        recordGtag(item, 'dataLayer.arguments'); return;
      }
      if (s.pushes.length >= CFG.maxEvents) { s.overflow.pushes++; return; }
      const c = clone(item);
      const m = meta(source);
      if (gen !== undefined && gen !== generation) m.detached = true;
      s.pushes.push(Object.assign(m, { payload: c.value, truncated: c.truncated }));
    } catch (_) { s.errors++; }
  }

  function instrument(arr) {
    if (!Array.isArray(arr) || instrumented.has(arr)) return arr;
    instrumented.add(arr);
    const gen = generation;
    for (let i = 0; i < arr.length; i++) record(arr[i], 'assignment', gen);
    // Each assignment of arr.push gets its own wrapper layer around the new
    // function. A replacement that chains to the push it read earlier (GTM does)
    // therefore reaches the previous layer, never loops, and the item-identity
    // re-entrancy set records each push exactly once.
    let depth = 0;
    const makeWrapper = inner => {
      const w = function () {
        const fresh = [];
        for (let i = 0; i < arguments.length; i++) {
          const it = arguments[i];
          const key = (it !== null && (typeof it === 'object' || typeof it === 'function')) ? it : null;
          if (key ? active.has(key) : depth > 0) continue;
          if (key) { active.add(key); fresh.push(key); }
          record(it, 'dataLayer.push', gen);
        }
        depth++;
        try { return inner.apply(this, arguments); }
        finally { depth--; for (const k of fresh) active.delete(k); }
      };
      wrappers.add(w);
      return w;
    };
    let top = makeWrapper(Object.prototype.hasOwnProperty.call(arr, 'push') ? arr.push : Array.prototype.push);
    try {
      Object.defineProperty(arr, 'push', { configurable: true, enumerable: false,
        get() { return top; },
        set(fn) { if (typeof fn === 'function') top = wrappers.has(fn) ? fn : makeWrapper(fn); } });
    } catch (_) { arr.push = top; }
    return arr;
  }

  try {
    const existing = window.dataLayer;
    Object.defineProperty(window, 'dataLayer', { configurable: true, enumerable: true,
      get() { return current; },
      set(v) {
        if (v !== current && Array.isArray(current) && current.length) {
          generation++;
          s.replacements.push({ timestamp_ms: T(), seq: ++seq, previous_length: current.length });
        }
        current = instrument(v);
      } });
    if (existing !== undefined) window.dataLayer = existing;
  } catch (_) {
    window.dataLayer = instrument(window.dataLayer || []);
  }

  const installGtag = () => {
    const g = window.gtag;
    if (typeof g !== 'function' || g.__dlWrapped) return;
    const w = function () { gtagDepth++; try { recordGtag(arguments, 'gtag'); return g.apply(this, arguments); } finally { gtagDepth--; } };
    w.__dlWrapped = true;
    try { window.gtag = w; } catch (_) {}
  };
  installGtag(); setTimeout(installGtag, 0); document.addEventListener('DOMContentLoaded', installGtag); setTimeout(installGtag, 1500);

  const TARGETS = 'a,button,[role="button"],[role="tab"],[role="menuitem"],summary,input[type="button"],input[type="submit"],[onclick],[data-gtm],[data-track],[data-event]';
  const mark = (type, el) => {
    if (s.interactions.length >= CFG.maxInteractions) { s.overflow.interactions++; return; }
    s.interactions.push({ seq: ++seq, timestamp_ms: T(), type, tag: el && el.tagName || '',
      text: ((el && (el.innerText || el.value || (el.getAttribute && el.getAttribute('aria-label')))) || '').trim().slice(0, 160),
      id: el && el.id || '', href: el && el.href || '', type_attr: el && el.getAttribute && el.getAttribute('type') || '',
      probe_id: window.__DL_PROBE__ || null });
  };
  document.addEventListener('click', e => { const el = e.target && e.target.closest && e.target.closest(TARGETS); if (el) mark('click', el); }, true);
  document.addEventListener('submit', e => mark('submit', e.target), true);

  // ---- safe interaction probe support (US-18) ----
  const DANGER = /\b(delete|remove|destroy|erase|logout|log out|sign out|signout|purchase|buy|pay|payment|checkout|check out|place order|order now|submit|unsubscribe|cancel|confirm|book|subscribe|login|log in|sign in|signin|register|sign up|signup|save|send|apply|reset|clear|deactivate|close account|transfer|donate|upload|download|print|share)\b/i;
  const CART = /\b(add to (cart|bag|basket|trolley)|add-to-cart|addtocart)\b/i;
  const words = v => String(v || '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ');
  const visible = el => { const r = el.getBoundingClientRect(); if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el); return cs.visibility !== 'hidden' && cs.display !== 'none' && cs.pointerEvents !== 'none'; };
  const hinted = el => Array.from(el.attributes || []).some(a => /^data-(gtm|track|analytics|event|ga|tracking)/i.test(a.name));
  const selectorOf = el => { if (el.id) return '#' + el.id; let sel = el.tagName.toLowerCase();
    const cls = (el.getAttribute('class') || '').trim().split(/\s+/).filter(Boolean).slice(0, 2); if (cls.length) sel += '.' + cls.join('.'); return sel; };
  function classify(el) {
    const tag = el.tagName.toLowerCase(); const type = (el.getAttribute('type') || '').toLowerCase();
    const text = (el.innerText || el.value || '').trim().slice(0, 120);
    const label = [text, el.getAttribute('aria-label'), el.getAttribute('title')].filter(Boolean).join(' ');
    const ident = words([el.id, el.getAttribute('name'), el.getAttribute('class'), el.getAttribute('data-action')].filter(Boolean).join(' '));
    const d = { tag, text: text.slice(0, 80), selector: selectorOf(el), hinted: hinted(el) };
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') return Object.assign(d, { decision: 'SKIPPED', reason: 'DISABLED' });
    if (!visible(el)) return Object.assign(d, { decision: 'SKIPPED', reason: 'NOT_VISIBLE' });
    if ((tag === 'input' && ['submit', 'reset', 'image', 'file'].includes(type)) || (tag === 'button' && type === 'submit') ||
        (tag === 'button' && !type && el.closest('form'))) return Object.assign(d, { decision: 'SKIPPED', reason: 'SUBMIT' });
    if (CART.test(label) || CART.test(ident)) { if (!CFG.allowCart) return Object.assign(d, { decision: 'SKIPPED', reason: 'CART_MUTATION' }); }
    else { const m = DANGER.exec(label) || DANGER.exec(ident); if (m) return Object.assign(d, { decision: 'SKIPPED', reason: 'DESTRUCTIVE:' + m[1].toLowerCase() }); }
    let category = 'BUTTON';
    if (tag === 'a') {
      const raw = (el.getAttribute('href') || '').trim();
      if (el.hasAttribute('download')) return Object.assign(d, { decision: 'SKIPPED', reason: 'DOWNLOAD' });
      if (/^(mailto|tel|sms|data|blob|file):/i.test(raw)) return Object.assign(d, { decision: 'SKIPPED', reason: 'NON_HTTP_LINK' });
      if (/^javascript:/i.test(raw) && !/^javascript:\s*(void\(0\);?|;)?\s*$/i.test(raw)) return Object.assign(d, { decision: 'SKIPPED', reason: 'SCRIPT_LINK' });
      if ((el.getAttribute('target') || '').toLowerCase() === '_blank') return Object.assign(d, { decision: 'SKIPPED', reason: 'NEW_WINDOW' });
      if (raw && !raw.startsWith('#') && !/^javascript:/i.test(raw)) {
        let u; try { u = new URL(raw, location.href); } catch (_) { return Object.assign(d, { decision: 'SKIPPED', reason: 'INVALID_LINK' }); }
        if (u.origin !== location.origin) return Object.assign(d, { decision: 'SKIPPED', reason: 'EXTERNAL_LINK' });
        if (u.pathname !== location.pathname || u.search !== location.search || !u.hash) return Object.assign(d, { decision: 'SKIPPED', reason: 'NAVIGATION' });
      }
      category = 'IN_PAGE_ANCHOR';
    }
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'tab') category = 'TAB';
    else if (tag === 'summary' || el.hasAttribute('aria-expanded') || /collapse/i.test(el.getAttribute('data-toggle') || el.getAttribute('data-bs-toggle') || '')) category = 'ACCORDION';
    else if (el.hasAttribute('aria-haspopup') || role === 'menuitem') category = 'MENU';
    else if (tag !== 'button' && tag !== 'a' && tag !== 'input') category = 'CUSTOM';
    return Object.assign(d, { decision: 'CANDIDATE', category });
  }
  s.probeCandidates = (max, maxRecorded) => {
    const els = Array.from(document.querySelectorAll(TARGETS + ',[aria-expanded],[aria-controls],[data-toggle],[data-bs-toggle]')).slice(0, 400);
    const uniq = Array.from(new Set(els));
    const rec = []; const cands = [];
    for (const el of uniq) { let d; try { d = classify(el); } catch (_) { continue; } d.el = el; if (d.decision === 'CANDIDATE') cands.push(d); else rec.push(d); }
    const rank = d => (d.hinted ? 0 : 10) + ({ TAB: 1, ACCORDION: 2, MENU: 3, BUTTON: 4, CUSTOM: 5, IN_PAGE_ANCHOR: 6 }[d.category] || 9);
    cands.sort((a, b) => rank(a) - rank(b));
    s._probeEls = cands.slice(0, max).map(d => d.el);
    const out = cands.slice(0, max).map((d, i) => ({ ...d, el: undefined, index: i }))
      .concat(cands.slice(max).map(d => ({ ...d, el: undefined, decision: 'SKIPPED', reason: 'PROBE_LIMIT' })))
      .concat(rec.map(d => ({ ...d, el: undefined })));
    return out.slice(0, max + maxRecorded);
  };

  s.activity = () => seq;
  s.snapshot = () => {
    const nav = performance.getEntriesByType('navigation')[0];
    const scripts = Array.from(document.scripts).slice(0, 300);
    const srcs = scripts.map(x => x.src).filter(Boolean).filter(u => /gtm\.js|gtag\/js|googletagmanager|google-analytics/.test(u)).slice(0, 50);
    let inline = ''; for (const sc of scripts) { if (!sc.src && inline.length < 400000) inline += (sc.textContent || '').slice(0, 40000) + '\n'; }
    const noscript = Array.from(document.querySelectorAll('noscript')).map(n => n.textContent || '').join('\n').slice(0, 20000);
    const ids = t => ({ mids: Array.from(new Set(t.match(/\bG-[A-Z0-9]{6,12}\b/g) || [])), gtm: Array.from(new Set(t.match(/\bGTM-[A-Z0-9]{4,10}\b/g) || [])) });
    const srcIds = ids(srcs.join(' ')); const inlineIds = ids(inline + '\n' + noscript);
    const gtmObj = window.google_tag_manager; const gtmKeys = gtmObj && typeof gtmObj === 'object' ? Object.keys(gtmObj).filter(k => /^(GTM|G|GT|AW)-/.test(k)).slice(0, 50) : [];
    return {
      pushes: s.pushes, gtag: s.gtag, interactions: s.interactions, overflow: s.overflow, replacements: s.replacements,
      errors: s.errors, seq,
      title: document.title, url: location.href,
      timing: { time_origin: performance.timeOrigin,
                dom_content_loaded: nav ? performance.timeOrigin + nav.domContentLoadedEventEnd : null,
                load: nav && nav.loadEventEnd ? performance.timeOrigin + nav.loadEventEnd : null },
      signals: { script_srcs: srcs, src_ids: srcIds, inline_ids: inlineIds, gtm_runtime_keys: gtmKeys,
                 has_gtm_object: !!gtmObj, gtag_defined: typeof window.gtag === 'function',
                 inline_gtm_bootstrap: /gtm\.start/.test(inline), datalayer_is_array: Array.isArray(current) }
    };
  };
  Object.defineProperty(window, '__DL_CAPTURE__', { value: s, enumerable: false, configurable: false, writable: false });
})();"""


def build_init_script(settings) -> str:
    cfg = {
        "maxEvents": settings.max_events_per_page,
        "maxInteractions": settings.max_interactions_per_page,
        "maxBytes": settings.max_payload_bytes,
        "maxStr": settings.max_string_chars,
        "maxDepth": settings.max_clone_depth,
        "allowCart": settings.probe_allow_cart,
    }
    return _TEMPLATE.replace("__CFG__", json.dumps(cfg))


SNAPSHOT_JS = "() => window.__DL_CAPTURE__ ? window.__DL_CAPTURE__.snapshot() : null"
ACTIVITY_JS = "() => window.__DL_CAPTURE__ ? window.__DL_CAPTURE__.activity() : -1"
PROBE_CANDIDATES_JS = "([max, rec]) => window.__DL_CAPTURE__ ? window.__DL_CAPTURE__.probeCandidates(max, rec) : []"
PROBE_ELEMENT_JS = "(i) => window.__DL_CAPTURE__ && window.__DL_CAPTURE__._probeEls ? window.__DL_CAPTURE__._probeEls[i] : null"
