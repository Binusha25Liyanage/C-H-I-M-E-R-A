"""
fake_itinerary_sfa.py
A stand-in for SFA's itinerary pages, served on 127.0.0.1, for testing Itinerary Update in a real browser.
Modelled on the screenshots of the real pages:

  /it/month-template                 VIEW MONTH TEMPLATE: Year, Month, SEARCH -> YEAR | MONTH | ... table
  /it/month-template/create          Year, Month -> a WORKING DAY / HOLIDAY / POYA DAY dropdown per day -> SAVE ->
                                     "Confirmation Alert !" Yes / No -> "Good job!" OK
  /it/month-itinerary                VIEW SR INDIVIDUAL ITINERARY: Year, Month, Territory, SEARCH -> eye -> calendar
  /it/month-itinerary/create         Distributor, Sales Rep, Year, Month -> calendar (WD / H / PD buttons, a route
                                     dropdown with a filter box on working days; no month template = no calendar) ->
                                     SAVE -> "Confirmation Alert !" Yes -> "Good job! Month Itinerary successfully
                                     added!" OK -> back to the view page
  /it/Itinerary/Approval/index       Year, Month, Distributor, Sales Rep, Status, SEARCH -> APPROVE -> "Are you sure?"
                                     Yes, approve it! -> "Good job! Requested Itinerary Approved!" OK
Made-up distributors, reps and routes only.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER",
          "NOVEMBER", "DECEMBER"]

LOGIN = b"""<!doctype html><html><body><h3>Sign in</h3><form method="post" action="/login">
<input name="username" type="text"><input name="password" type="password"><button type="submit">LOGIN</button>
</form></body></html>"""

COMMON = r"""
<style>body{font-family:sans-serif} .row{margin:6px 0} .cell{display:inline-block;width:150px;height:96px;margin:3px;
vertical-align:top;background:#f1f7fd;padding:4px} .tb{border:1px solid #1a8a4a;background:#fff;color:#1a8a4a;margin:1px;
font-size:11px} .tb.on{background:#1a8a4a;color:#fff} .num{font-size:22px;font-weight:bold}
.p-dropdown{border:1px solid #aaa;min-width:120px;min-height:20px;cursor:pointer;display:inline-block;background:#fff}
.p-dropdown-panel{position:absolute;background:#fff;border:1px solid #888;z-index:50;padding:4px}
.p-dropdown-item{list-style:none;padding:3px;cursor:pointer}
.swal2-popup,.confirm{position:fixed;left:30%;top:20%;width:400px;background:#fff;border:2px solid #333;z-index:1000;padding:16px}</style>
<script>
const MONTHS = __MONTHS__;
const api = (path, body) => { const x = new XMLHttpRequest(); x.open(body ? 'POST' : 'GET', path, false);
  x.send(body ? JSON.stringify(body) : null); return JSON.parse(x.responseText || '{}'); };
const closePanels = () => document.querySelectorAll('.p-dropdown-panel').forEach(p => p.remove());
document.addEventListener('keydown', e => { if (e.key === 'Escape') closePanels(); });
function pdd(options, placeholder, onPick) {          // a PrimeNG-like dropdown with a filter box
  const el = document.createElement('div'); el.className = 'p-dropdown';
  el.innerHTML = `<span class="p-dropdown-label">${placeholder}</span>`;
  el.onclick = () => { closePanels();
    const p = document.createElement('div'); p.className = 'p-dropdown-panel';
    const r = el.getBoundingClientRect(); p.style.left = (r.left + scrollX) + 'px'; p.style.top = (r.bottom + scrollY) + 'px';
    p.innerHTML = '<input class="p-dropdown-filter" placeholder="SELECT ROUTE"><ul style="margin:0;padding:0"></ul>';
    document.body.appendChild(p);
    const ul = p.querySelector('ul'), f = p.querySelector('input');
    const draw = () => { ul.innerHTML = options.filter(o => o.toLowerCase().includes(f.value.toLowerCase()))
        .map(o => `<li class="p-dropdown-item" role="option">${o}</li>`).join('');
      ul.querySelectorAll('li').forEach(li => li.onclick = (e) => { e.stopPropagation();
        el.querySelector('.p-dropdown-label').textContent = li.textContent; el.dataset.value = li.textContent; p.remove();
        if (onPick) onPick(li.textContent); }); };
    f.oninput = draw; draw(); };
  return el;
}
function swal(title, text, buttons) {                 // SweetAlert-like box -> Promise(label)
  return new Promise(res => { const d = document.createElement('div'); d.className = 'swal2-popup';
    d.innerHTML = `<h2 class="swal2-title">${title}</h2><div class="swal2-html-container">${text}</div>` +
      buttons.map(b => `<button class="swal2-btn">${b}</button>`).join(' ');
    document.body.appendChild(d);
    d.querySelectorAll('button').forEach(b => b.onclick = () => { d.remove(); res(b.textContent); }); });
}
function confirmAlert() {                             // SFA's own "Confirmation Alert !" box (not SweetAlert)
  return new Promise(res => { const d = document.createElement('div'); d.className = 'confirm';
    d.innerHTML = '<h3>Confirmation Alert !</h3><p>Do you want to submit this record</p><button>Yes</button> <button>No</button>';
    document.body.appendChild(d);
    d.querySelectorAll('button').forEach(b => b.onclick = () => { d.remove(); res(b.textContent === 'Yes'); }); });
}
const monthSelect = (id) => `<select id="${id}"><option value=""></option>${MONTHS.map((m, i) => `<option value="${i + 1}">${m}</option>`).join('')}</select>`;
</script>"""


def _page(body):
    return ('<!doctype html><html><head><meta charset="utf-8"></head><body>' + COMMON.replace("__MONTHS__", json.dumps(MONTHS)) + body
            + "</body></html>").encode()


TEMPLATE_VIEW = _page(r"""<h2>VIEW MONTH TEMPLATE</h2>
<div class="row"><label for="y">Year</label><input id="y" value="2026"></div>
<div class="row"><label for="m">Month</label>__MS__</div>
<button id="go">SEARCH</button><div id="out"></div>
<script>document.getElementById('m').outerHTML = monthSelect('m');
document.getElementById('go').onclick = () => {
  const y = document.getElementById('y').value, m = document.getElementById('m').value, s = api('/api/state');
  const rows = Object.keys(s.templates).filter(k => k === `${y}-${m}`);
  document.getElementById('out').innerHTML = rows.length ? `<table><thead><tr><th>YEAR</th><th>MONTH ↓↑</th><th>CREATED BY</th><th>ACTION</th></tr></thead><tbody>` +
    rows.map(k => `<tr><td>${y}</td><td>${MONTHS[m - 1]}</td><td>Tester</td><td>👁</td></tr>`).join('') + '</tbody></table>'
    : '<table><thead><tr><th>YEAR</th><th>MONTH</th></tr></thead><tbody></tbody></table><p>No records found</p>';
};</script>""".replace("__MS__", "<select id='m'></select>"))

TEMPLATE_CREATE = _page(r"""<h2>ADD MONTH TEMPLATE</h2>
<div class="row"><label for="y">Year</label><input id="y" value="2026"></div>
<div class="row"><label for="m">Month</label><select id="m"></select></div>
<div id="cal"></div><button id="close">CLOSE</button> <button id="save">SAVE</button>
<script>document.getElementById('m').outerHTML = monthSelect('m');
const draw = () => { const y = +document.getElementById('y').value, m = +document.getElementById('m').value;
  if (!y || !m) return; const n = new Date(y, m, 0).getDate(); let h = '';
  for (let d = 1; d <= n; d++) h += `<div class="cell"><div class="num">${d}</div><select class="dt" data-d="${d}">
    <option>WORKING DAY</option><option>HOLIDAY</option><option>POYA DAY</option></select></div>`;
  document.getElementById('cal').innerHTML = h; };
document.getElementById('m').addEventListener('change', draw); document.getElementById('y').addEventListener('change', draw);
document.getElementById('save').onclick = async () => {
  if (!await confirmAlert()) return;
  const days = {}; document.querySelectorAll('.dt').forEach(s => days[s.dataset.d] = {'WORKING DAY': 'WD', 'HOLIDAY': 'H', 'POYA DAY': 'PD'}[s.value]);
  api('/api/template', {year: +document.getElementById('y').value, month: +document.getElementById('m').value, days});
  await swal('Good job!', 'Month Template successfully added!', ['OK']);
  location.href = '/it/month-template';
};</script>""")

ITIN_VIEW = _page(r"""<h2>VIEW SR INDIVIDUAL ITINERARY</h2>
<div class="row"><label for="y">Year</label><input id="y" value="2026"></div>
<div class="row"><label for="m">Month</label><select id="m"></select></div>
<div class="row"><label for="t">Territory</label><select id="t"></select></div>
<button id="go">SEARCH</button><div id="out"></div>
<script>document.getElementById('m').outerHTML = monthSelect('m');
const st = api('/api/state');
document.getElementById('t').innerHTML = '<option value=""></option>' + Object.values(st.distributors).map(d => `<option>${d.territory}</option>`).join('');
document.getElementById('go').onclick = () => {
  const y = +document.getElementById('y').value, m = +document.getElementById('m').value, t = document.getElementById('t').value;
  const s = api('/api/state');
  const rows = s.itineraries.filter(i => i.year === y && i.month === m && s.distributors[i.distributor].territory === t);
  document.getElementById('out').innerHTML = rows.length ? `<table><thead><tr><th>YEAR</th><th>MONTH</th><th>SALES REP</th><th>DISTRIBUTOR</th><th>ACTION</th></tr></thead><tbody>` +
    rows.map(i => `<tr><td>${i.year}</td><td>${MONTHS[i.month - 1]}</td><td>${i.rep}</td><td>${i.distributor}</td>
      <td><a href="/it/month-itinerary/${i.id}/false" title="View"><i class="pi pi-eye">o</i></a></td></tr>`).join('') + '</tbody></table>'
    : '<p>No records found</p>';
};</script>""")

ITIN_CAL = _page(r"""<h2>SR INDIVIDUAL ITINERARY</h2><div id="h"></div><div id="cal"></div>
<script>const id = +location.pathname.split('/')[3], s = api('/api/state'), it = s.itineraries.find(i => i.id === id);
document.getElementById('h').innerHTML = `<div class="row"><label>Year</label><input value="${it.year}" disabled></div>
  <div class="row"><label>Month</label><input value="${MONTHS[it.month - 1]}" disabled></div>
  <div class="row"><label>Sales Rep</label><input value="${it.rep}" disabled></div>
  <div class="row"><label>Distributor</label><input value="${it.distributor}" disabled></div>`;
document.getElementById('cal').innerHTML = Object.keys(it.days).map(d => { const [t, r] = it.days[d];
  return `<div class="cell"><span>${t}</span><div class="num">${d}</div>${t === 'WD' ? `<div>${r || '-'}</div>` : ''}</div>`; }).join('');
</script>""")

ITIN_CREATE = _page(r"""<h2>ADD SR INDIVIDUAL ITINERARY</h2>
<div class="row"><label for="dist">Distributor</label><select id="dist"></select></div>
<div class="row"><label for="rep">Sales Rep</label><select id="rep"><option value=""></option></select></div>
<div class="row"><label for="y">Year</label><input id="y" value="2026"></div>
<div class="row"><label for="m">Month</label><select id="m"></select></div>
<div id="cal"></div><div id="btns" style="display:none"><button id="close">CLOSE</button> <button id="save">SAVE</button></div>
<script>document.getElementById('m').outerHTML = monthSelect('m');
const st = api('/api/state'), DAY = {};
document.getElementById('dist').innerHTML = '<option value=""></option>' + Object.keys(st.distributors).map(d => `<option>${d}</option>`).join('');
document.getElementById('dist').addEventListener('change', () => { const d = st.distributors[document.getElementById('dist').value];
  document.getElementById('rep').innerHTML = '<option value=""></option>' + (d ? d.reps.map(r => `<option>${r}</option>`).join('') : ''); draw(); });
const routesOf = () => (st.distributors[document.getElementById('dist').value] || {}).routes || [];
function cell(y, m, d) {
  const c = document.createElement('div'); c.className = 'cell';
  const t = DAY[d].type;
  c.innerHTML = `<div>${['WD', 'H', 'PD'].map(k => `<button class="tb ${k === t ? 'on' : ''}" data-k="${k}">${k}</button>`).join('')}</div><div class="num">${d}</div>`;
  if (t === 'WD') { const dd = pdd(routesOf(), DAY[d].route || 'SELECT ROUTE', v => { DAY[d].route = v; }); c.appendChild(dd); }
  c.querySelectorAll('.tb').forEach(b => b.onclick = () => { DAY[d].type = b.dataset.k; if (b.dataset.k !== 'WD') DAY[d].route = '';
    c.replaceWith(cell(y, m, d)); });
  return c;
}
function draw() {
  const y = +document.getElementById('y').value, m = +document.getElementById('m').value;
  const dist = document.getElementById('dist').value, rep = document.getElementById('rep').value;
  const cal = document.getElementById('cal'); cal.innerHTML = '';
  if (!y || !m || !dist || !rep) return;
  const tpl = api('/api/state').templates[`${y}-${m}`]; if (!tpl) return;      // no month template: no calendar
  const n = new Date(y, m, 0).getDate();
  for (let d = 1; d <= n; d++) { DAY[d] = {type: tpl[d], route: ''}; cal.appendChild(cell(y, m, d)); }
  document.getElementById('btns').style.display = '';
}
['rep', 'y', 'm'].forEach(id => document.getElementById(id).addEventListener('change', draw));
document.getElementById('save').onclick = async () => {
  if (!await confirmAlert()) return;
  const body = {distributor: document.getElementById('dist').value, rep: document.getElementById('rep').value,
                year: +document.getElementById('y').value, month: +document.getElementById('m').value,
                days: Object.fromEntries(Object.entries(DAY).map(([d, v]) => [d, [v.type, v.route]]))};
  const r = api('/api/itinerary', body);
  if (!r.ok) { await swal('Error', r.message, ['OK']); return; }
  await swal('Good job!', 'Month Itinerary successfully added!', ['OK']);
  location.href = '/it/month-itinerary';
};</script>""")

APPROVAL = _page(r"""<h2>ITINERARY APPROVAL</h2>
<div class="row"><label for="y">Year</label><input id="y" value="2026"></div>
<div class="row"><label for="m">Month</label><select id="m"></select></div>
<div class="row"><label for="dist">Distributor</label><select id="dist"></select></div>
<div class="row"><label for="rep">Sales Rep</label><select id="rep"></select></div>
<div class="row"><label for="s">Status</label><select id="s"><option value=""></option><option>PENDING</option><option>APPROVED</option><option>REJECTED</option></select></div>
<button id="go">SEARCH</button><div id="out"></div>
<script>document.getElementById('m').outerHTML = monthSelect('m');
const st = api('/api/state');
document.getElementById('dist').innerHTML = '<option value=""></option>' + Object.keys(st.distributors).map(d => `<option>${d}</option>`).join('');
document.getElementById('rep').innerHTML = '<option value=""></option>' + Object.values(st.distributors).flatMap(d => d.reps).map(r => `<option>${r}</option>`).join('');
function search() {
  const y = +document.getElementById('y').value, m = +document.getElementById('m').value, s = document.getElementById('s').value;
  const d = document.getElementById('dist').value, r = document.getElementById('rep').value;
  const rows = api('/api/state').itineraries.filter(i => i.year === y && i.month === m && (!s || i.status === s) && (!d || i.distributor === d) && (!r || i.rep === r));
  document.getElementById('out').innerHTML = `<table><thead><tr><th>#</th><th>SALES REPRESENTATIVE</th><th>DISTRIBUTOR</th><th>YEAR - MONTH</th><th>STATUS</th><th>ACTION</th></tr></thead><tbody>` +
    (rows.map((i, k) => `<tr><td>${k + 1}</td><td>${i.rep}</td><td>${i.distributor}</td><td>${i.year} - ${i.month}</td>
      <td><button class="ap" data-id="${i.id}">APPROVE</button> <button>REJECT</button></td><td>👁</td></tr>`).join('')
     || '<tr><td colspan="6">NO ITINERARY APPROVELS FOUND</td></tr>') + '</tbody></table>';
  document.querySelectorAll('.ap').forEach(b => b.onclick = async () => {
    const a = await swal('Are you sure?', 'Do you want to approve this itinerary?', ['Yes, approve it!', 'Cancel']);
    if (a !== 'Yes, approve it!') return;
    api('/api/approve', {id: +b.dataset.id});
    await swal('Good job!', 'Requested Itinerary Approved!', ['OK']);
    search(); });
}
document.getElementById('go').onclick = search;</script>""")


class FakeItinerarySFA:
    def __init__(self, distributors, templates=None):
        """distributors = {name: {"territory": ..., "reps": [...], "routes": [...]}};
        templates = {"YYYY-M": {day: 'WD'|'H'|'PD'}} already in SFA."""
        self.state = {"distributors": distributors, "templates": dict(templates or {}), "itineraries": []}
        self.saves, self.approvals, self.template_saves = [], [], []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body, ctype="text/html; charset=utf-8", extra=None, code=200):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj):
                return self._send(json.dumps(obj).encode(), "application/json")

            def _in(self):
                return "chimera_test=1" in (self.headers.get("Cookie") or "")

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode()
                path = urlparse(self.path).path
                if path == "/login":
                    if "username=tester" in raw and "password=secret" in raw:
                        return self._send(b"", extra={"Set-Cookie": "chimera_test=1; Path=/", "Location": "/home"}, code=302)
                    return self._send(LOGIN)
                body = json.loads(raw or "{}")
                s = me.state
                if path == "/api/template":
                    s["templates"][f"{body['year']}-{body['month']}"] = {int(k): v for k, v in body["days"].items()}
                    me.template_saves.append(body)
                    return self._json({"ok": True})
                if path == "/api/itinerary":
                    if any(i["rep"] == body["rep"] and i["year"] == body["year"] and i["month"] == body["month"]
                           for i in s["itineraries"]):
                        return self._json({"ok": False, "message": "Itinerary already exists for this sales rep."})
                    it = dict(body, id=len(s["itineraries"]) + 1, status="PENDING",
                              days={int(k): v for k, v in body["days"].items()})
                    s["itineraries"].append(it)
                    me.saves.append(it)
                    return self._json({"ok": True})
                if path == "/api/approve":
                    for i in s["itineraries"]:
                        if i["id"] == body["id"]:
                            i["status"] = "APPROVED"
                            me.approvals.append(i["id"])
                    return self._json({"ok": True})
                return self._json({"ok": False})

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/login" or not self._in():
                    return self._send(LOGIN)
                if path == "/home":
                    return self._send(b"<html><body><h1>Dashboard</h1></body></html>")
                if path == "/api/state":
                    s = me.state
                    return self._json({"distributors": s["distributors"],
                                       "templates": {k: {str(d): t for d, t in v.items()} for k, v in s["templates"].items()},
                                       "itineraries": [dict(i, days={str(d): v for d, v in i["days"].items()})
                                                       for i in s["itineraries"]]})
                if path == "/it/month-template":
                    return self._send(TEMPLATE_VIEW)
                if path == "/it/month-template/create":
                    return self._send(TEMPLATE_CREATE)
                if path == "/it/month-itinerary":
                    return self._send(ITIN_VIEW)
                if path == "/it/month-itinerary/create":
                    return self._send(ITIN_CREATE)
                if path.startswith("/it/month-itinerary/"):
                    return self._send(ITIN_CAL)
                if path == "/it/Itinerary/Approval/index":
                    return self._send(APPROVAL)
                return self._send(b"<html><body>Not found</body></html>", code=404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
