// Shared hit encoder for the fake gtag.js / gtm.js fixtures. Mirrors the GA4 wire format:
// ep.* string params, epn.* numeric params, cu currency, prN items encoded as key~value pairs.
(function () {
  var ITEM = { item_id: 'id', item_name: 'nm', affiliation: 'af', coupon: 'cp', discount: 'ds', index: 'lp', item_brand: 'br',
    item_category: 'ca', item_category2: 'c2', item_variant: 'va', price: 'pr', quantity: 'qt', item_list_name: 'ln', item_list_id: 'li' };
  function enc(v) { return encodeURIComponent(String(v)); }
  function encodeEvent(name, params, opts) {
    opts = opts || {};
    var parts = ['en=' + enc(name)];
    Object.keys(params || {}).forEach(function (k) {
      var v = params[k];
      if (v === undefined || v === null || k === 'send_to' || k === 'event_callback') return;
      if (k === 'items' && Array.isArray(v)) {
        v.forEach(function (it, i) {
          var s = [];
          Object.keys(it).forEach(function (f) {
            if (opts.dropItemFields && opts.dropItemFields.indexOf(f) >= 0) return;
            if (ITEM[f]) s.push(ITEM[f] + it[f]);
          });
          parts.push('pr' + (i + 1) + '=' + enc(s.join('~')));
        });
        return;
      }
      if (k === 'currency') { parts.push('cu=' + enc(v)); return; }
      if (k === 'value' && opts.multiplyValue) v = Math.round(v * opts.multiplyValue * 100) / 100;
      if (typeof v === 'number' && !(k === 'value' && opts.valueAsString)) parts.push('epn.' + k + '=' + enc(v));
      else if (typeof v !== 'object') parts.push('ep.' + k + '=' + enc(v));
    });
    return parts.join('&');
  }
  var queue = [], timer = null, hitSeq = 0;
  function shared(tid) { return 'v=2&tid=' + enc(tid) + '&gtm=45je0&_p=1&cid=111.222&ul=en-us&sid=1&sct=1&_s=' + (++hitSeq) + '&dl=' + enc(location.href); }
  function send(tid, name, params, opts) {
    opts = opts || {};
    var line = encodeEvent(name, params, opts);
    if (opts.batch) {
      queue.push({ tid: tid, line: line });
      if (!timer) timer = setTimeout(function () {
        var q = queue; queue = []; timer = null;
        fetch('/g/collect?' + shared(q[0].tid), { method: 'POST', body: q.map(function (x) { return x.line; }).join('\n'), keepalive: true });
      }, 60);
      return;
    }
    var url = '/g/collect?' + shared(tid) + '&' + line;
    if (navigator.sendBeacon && !opts.useFetch) navigator.sendBeacon(url); else fetch(url, { method: 'POST', keepalive: true });
  }
  window.__FAKE_GA__ = { send: send, encodeEvent: encodeEvent };
})();
