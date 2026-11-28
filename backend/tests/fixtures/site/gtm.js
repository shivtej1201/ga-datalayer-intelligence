// Fake gtm.js: registers google_tag_manager, overrides dataLayer.push by chaining (like GTM),
// emits gtm.dom / gtm.load and forwards configured Data Layer events to GA4.
(function () {
  var id = (document.currentScript && new URL(document.currentScript.src).searchParams.get('id')) || 'GTM-UNKNOWN';
  var cfg = window.__FAKE_GTM__ || { mid: 'G-FIXTURE01', forward: '*' };
  window.google_tag_manager = window.google_tag_manager || {};
  window.google_tag_manager[id] = { dataLayer: { name: 'dataLayer' } };
  window.google_tag_manager[cfg.mid] = {};
  var dl = window.dataLayer = window.dataLayer || [];
  function forwardable(ev) { return cfg.forward === '*' ? ev.indexOf('gtm.') !== 0 : (cfg.forward || []).indexOf(ev) >= 0; }
  function handle(item) {
    if (!item || typeof item !== 'object' || !item.event || !forwardable(item.event)) return;
    var params = {};
    Object.keys(item).forEach(function (k) { if (k !== 'event' && k !== 'ecommerce' && k.indexOf('gtm') !== 0) params[k] = item[k]; });
    if (item.ecommerce && typeof item.ecommerce === 'object') Object.keys(item.ecommerce).forEach(function (k) { params[k] = item.ecommerce[k]; });
    window.__FAKE_GA__.send(cfg.mid, item.event, params, cfg.transform || {});
  }
  for (var i = 0; i < dl.length; i++) handle(dl[i]);
  var prev = dl.push;
  dl.push = function () { var r = prev.apply(dl, arguments); for (var j = 0; j < arguments.length; j++) handle(arguments[j]); return r; };
  if (cfg.pageView !== false) window.__FAKE_GA__.send(cfg.mid, 'page_view', {}, {});
  dl.push({ event: 'gtm.dom' });
  window.addEventListener('load', function () { dl.push({ event: 'gtm.load' }); });
})();
