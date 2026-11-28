"""Deterministic local website for functional tests and benchmarks (US-40 / US-42).

Static fixture pages live in ``fixtures/site``. Dynamic routes:
  /g/collect            GA4 collect endpoint (204)
  /gtm.js, /gtag/js     fake GTM / gtag libraries
  /status/<code>        respond with that status (hit counts recorded)
  /flaky/<n>            500 for the first n hits per path, then a tracked page
  /redirect?to=<url>    302 redirect
  /longpoll             never-ending-ish long poll (5 s)
  /gen/<i>.html         synthetic benchmark page (variant chosen by i)
"""
from __future__ import annotations

import collections
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SITE = (Path(__file__).resolve().parent / "fixtures" / "site")
HITS: collections.Counter = collections.Counter()

GEN_ITEMS = [{"item_id": f"SKU-{i}", "item_name": f"Product {i}", "item_brand": "Acme", "price": 10 + i, "quantity": 1} for i in range(4)]


def synthetic_page(i: int) -> str:
    """Synthetic pages cycle through realistic variants so benchmarks exercise every code path."""
    v = i % 5
    pushes = [f"dataLayer.push({{event:'page_meta',page_type:'v{v}',page_index:{i}}});"]
    if v in (0, 2):
        pushes.append("dataLayer.push({ecommerce:null});dataLayer.push({event:'view_item_list',ecommerce:{item_list_id:'l',items:%s}});"
                      % json.dumps(GEN_ITEMS))
    if v == 1:
        pushes.append("dataLayer.push({event:'purchase',ecommerce:{transaction_id:'T%d',value:46,currency:'USD',items:%s}});"
                      % (i, json.dumps(GEN_ITEMS)))
    if v == 3:
        pushes.append("setTimeout(function(){dataLayer.push({event:'late_widget',widget:'reco'})},400);")
    cfg = {"mid": "G-BENCH0001", "forward": "*"}
    if v == 4:
        cfg["transform"] = {"multiplyValue": 0.5}
        pushes.append("dataLayer.push({event:'add_to_cart',ecommerce:{value:10,currency:'USD',items:%s}});" % json.dumps(GEN_ITEMS[:1]))
    body = "".join(f"<p>Paragraph {n} of synthetic page {i}. " + "Lorem ipsum dolor sit amet. " * 8 + "</p>" for n in range(12))
    body += "<img src='/img/hero.png' alt=''><button type=button onclick=\"dataLayer.push({event:'cta_click'})\">More</button>"
    return (f"<!doctype html><html><head><meta charset=utf-8><title>Synthetic {i}</title>"
            f"<script>window.__FAKE_GTM__={json.dumps(cfg)};</script><script src='/fake-ga-common.js'></script>"
            "<script>(function(w,d,s,l,i){w[l]=w[l]||[];w[l].push({'gtm.start':Date.now(),event:'gtm.js'});var f=d.getElementsByTagName(s)[0],"
            "j=d.createElement(s);j.async=true;j.src='/gtm.js?id='+i;f.parentNode.insertBefore(j,f);})(window,document,'script','dataLayer','GTM-BENCH1');"
            f"</script><script>{''.join(pushes)}</script></head><body>{body}</body></html>")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # silence
        pass

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", headers: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        self.do_GET()

    def do_GET(self):  # noqa: C901
        u = urlsplit(self.path)
        path = u.path
        HITS[path] += 1
        if path == "/g/collect":
            return self._send(204, b"", "text/plain")
        if path == "/gtm.js":
            return self._send(200, (SITE / "gtm.js").read_bytes(), "application/javascript")
        if path == "/gtag/js":
            return self._send(200, (SITE / "gtag.js").read_bytes(), "application/javascript")
        if path.startswith("/status/"):
            code = int(path.rsplit("/", 1)[-1])
            return self._send(code, f"<html><body>status {code}</body></html>".encode())
        if path.startswith("/flaky/"):
            fails = int(path.rsplit("/", 1)[-1])
            if HITS[path] <= fails:
                return self._send(503, b"<html>temporarily unavailable</html>")
            return self._send(200, (SITE / "normal.html").read_bytes())
        if path == "/redirect":
            to = parse_qs(u.query).get("to", ["/normal.html"])[0]
            return self._send(302, b"", headers={"Location": to})
        if path == "/longpoll":
            time.sleep(5)
            return self._send(200, b"{}", "application/json")
        if path == "/slow":
            time.sleep(int(parse_qs(u.query).get("ms", ["2000"])[0]) / 1000)
            return self._send(200, (SITE / "normal.html").read_bytes())
        if path.startswith("/gen/"):
            i = int(path.rsplit("/", 1)[-1].split(".")[0])
            return self._send(200, synthetic_page(i).encode())
        if path in ("/beacon-noise", "/ws"):
            return self._send(204 if path == "/beacon-noise" else 400, b"")
        f = (SITE / path.lstrip("/")).resolve()
        if SITE in f.parents and f.is_file():
            ctype = "application/javascript" if f.suffix == ".js" else "text/html; charset=utf-8"
            return self._send(200, f.read_bytes(), ctype)
        if path.endswith((".png", ".jpg", ".woff2")):
            return self._send(200, b"\x89PNG" + b"0" * 2048, "image/png")
        return self._send(404, b"<html>not found</html>")

    do_HEAD = do_GET


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):  # browsers abort long polls / beacons; not an error
        pass


class FixtureServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.httpd = _QuietServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        h, p = self.httpd.server_address[:2]
        return f"http://{h}:{p}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    import sys
    with FixtureServer(port=int(sys.argv[1]) if len(sys.argv) > 1 else 8765) as s:
        print("serving", s.base, flush=True)
        threading.Event().wait()
