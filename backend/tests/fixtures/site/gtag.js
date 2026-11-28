// Fake gtag.js: drains the dataLayer command queue, then hooks later pushes (like the real library).
(function () {
  var mids = [], opts = window.__FAKE_GTAG_OPTS__ || {};
  window.dataLayer = window.dataLayer || [];
  function handle(cmd) {
    if (!cmd || Object.prototype.toString.call(cmd) !== '[object Arguments]') return;
    var a = Array.prototype.slice.call(cmd);
    if (a[0] === 'config' && typeof a[1] === 'string') {
      mids.push(a[1]);
      if (!(a[2] && a[2].send_page_view === false)) window.__FAKE_GA__.send(a[1], 'page_view', {}, opts);
    } else if (a[0] === 'event') {
      var targets = a[2] && a[2].send_to ? [a[2].send_to] : mids;
      targets.forEach(function (t) { window.__FAKE_GA__.send(t, a[1], a[2] || {}, opts); });
    }
  }
  var dl = window.dataLayer;
  for (var i = 0; i < dl.length; i++) handle(dl[i]);
  var prev = dl.push;
  dl.push = function () { var r = prev.apply(dl, arguments); for (var j = 0; j < arguments.length; j++) handle(arguments[j]); return r; };
})();
