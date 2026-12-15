"""
fake_sfa.py
A tiny stand-in for an SFA page, served on 127.0.0.1, for testing Data Sync in a real browser:
a login form (username + password, Enter), and a "View Route"-like page with a Status dropdown, a Territory box,
SEARCH and an Excel button that downloads an .xlsx with SFA's title/filter banner above the header row.
Made-up routes only.
"""

import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROUTES = [
    {"ROUTE CODE": "RT001", "ROUTE NAME": "Sample Town", "TERRITORY": "Test Territory A", "STATUS": "ACTIVE"},
    {"ROUTE CODE": "RT002", "ROUTE NAME": "River Road", "TERRITORY": "Test Territory A", "STATUS": "ACTIVE"},
    {"ROUTE CODE": "RT003", "ROUTE NAME": "Hill Side", "TERRITORY": "Test Territory B", "STATUS": "ACTIVE"},
    {"ROUTE CODE": "RT004", "ROUTE NAME": "Old Market", "TERRITORY": "Test Territory A", "STATUS": "INACTIVE"},
]

LOGIN = b"""<!doctype html><html><body><h3>Sign in</h3><form method="post" action="/login">
<input name="username" type="text"><input name="password" type="password"><button type="submit">LOGIN</button>
</form></body></html>"""

PAGE = b"""<!doctype html><html><body><h2>VIEW ROUTE</h2>
<div><label for="st">Status</label><select id="st"><option value=""></option><option>Active</option><option>Inactive</option></select></div>
<div><label for="te">Territory</label><input id="te" type="text"></div>
<button id="go">SEARCH</button><div id="out"></div>
<script>
document.getElementById('go').onclick = () => {
  const st = document.getElementById('st').value, te = document.getElementById('te').value;
  const q = new URLSearchParams({status: st, territory: te});
  fetch('/count?' + q).then(r => r.text()).then(n => {
    if (n === '0') { document.getElementById('out').innerHTML = '<p>No records found</p>'; return; }
    document.getElementById('out').innerHTML = `<p>${n} routes</p><a id="xl" title="Excel" href="/export?${q}"><i class="pi pi-file-excel"></i></a>`;
  });
};
</script></body></html>"""


def _rows(status, territory):
    return [r for r in ROUTES if (not status or r["STATUS"] == status.upper())
            and (not territory or r["TERRITORY"].lower() == territory.lower())]


def _xlsx(rows, status):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["VIEW ROUTE"])                       # SFA's banner above the header
    ws.append([f"Status : {status or 'Not Selected'}"])
    ws.append([])
    ws.append(list(ROUTES[0].keys()))
    for r in rows:
        ws.append(list(r.values()))
    ws.append([])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class FakeSFA:
    def __init__(self):
        self.logins, self.exports = 0, []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body, ctype="text/html", extra=None, code=200):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _in(self):
                return "chimera_test=1" in (self.headers.get("Cookie") or "")

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(n).decode())
                if form.get("username") == ["tester"] and form.get("password") == ["secret"]:
                    me.logins += 1
                    return self._send(b"", extra={"Set-Cookie": "chimera_test=1; Path=/", "Location": "/home"}, code=302)
                return self._send(LOGIN)

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
                if u.path == "/login" or not self._in():
                    return self._send(LOGIN)
                if u.path == "/home":
                    return self._send(b"<html><body><h1>Dashboard</h1></body></html>")
                if u.path == "/count":
                    return self._send(str(len(_rows(q.get("status"), q.get("territory")))).encode(), "text/plain")
                if u.path == "/export":
                    me.exports.append(q)
                    data = _xlsx(_rows(q.get("status"), q.get("territory")), q.get("status"))
                    return self._send(data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                      {"Content-Disposition": 'attachment; filename="ViewRoute.xlsx"'})
                return self._send(PAGE)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
