"""
fake_invoice_sfa.py
A stand-in for SFA's invoice pages, served on 127.0.0.1, for testing Bill Cancellation in a real browser. Modelled on
the screenshots of the real pages:

  /it/invoice                                 VIEW INVOICES: Date From, Date To (date boxes), SEARCH -> the table (INV NUMBER,
                                              TERRITORY, CUSTOMER, NET AMOUNT, ... ON DELIVERY RETURN: a ↺ link, or the
                                              return type once returned, e.g. "Whole Return") with its own SEARCH box
  /it/Invoice_Delivery_Return/invoice/<id>    ADD INVOICE DELIVERY RETURN: RET. Note No, Customer, Invoice No, Return Type
                                              and Reasons (ng-select dropdowns) -> the invoice items appear and SAVE turns
                                              on -> "Confirmation Alert ! Do you want to submit this record" Yes / No ->
                                              "Good job! Invoice Delivery Return successfully inserted!" OK ->
                                              /it/Invoice_Delivery_Return/index
                                              An invoice whose outlet is still pending: after Yes, "Outlet is not approved"
                                              [OK] (SFA's pop-up, or a browser alert() with alert_style="native")
  /it/Outlet/Approval/index                   OUTLET ACTIVATION APPROVAL: SFA / Territory / Route, From Date, To Date, Status
                                              (PENDING), SEARCH -> Bulk Approve, "Show [10] Entries", the table (Select, #,
                                              TERRITORY, RSM, ASM, ASE, OUTLET NAME); the first box ticks them all; Bulk
                                              Approve -> a tall pop-up listing the approved outlets, its OK at the bottom
Made-up invoices, territories, outlets and customers only.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

LOGIN = b"""<!doctype html><html><body><h3>Sign in</h3><form method="post" action="/login">
<input name="username" type="text"><input name="password" type="password"><button type="submit">LOGIN</button>
</form></body></html>"""

HEAD = r"""<!doctype html><html><head><meta charset="utf-8"><style>body{font-family:sans-serif}
.ng-select{border:1px solid #aaa;min-width:300px;display:inline-block;background:#fff}.ng-select-container{min-height:24px;cursor:pointer;padding:3px}
.ng-dropdown-panel{position:absolute;background:#fff;border:1px solid #888;z-index:50}.ng-option{padding:4px;cursor:pointer}
.confirm{position:fixed;left:30%;top:25%;width:420px;background:#fff;border:2px solid #333;z-index:1000;padding:16px}
.swal2-popup{position:fixed;left:30%;top:25%;width:420px;background:#fff;border:2px solid #333;z-index:1001;padding:16px}
table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:3px}</style></head><body>
<script>const api = (path, body) => { const x = new XMLHttpRequest(); x.open(body ? 'POST' : 'GET', path, false);
  x.send(body ? JSON.stringify(body) : null); return JSON.parse(x.responseText || '{}'); };
const closePanels = () => document.querySelectorAll('.ng-dropdown-panel').forEach(p => p.remove());
document.addEventListener('keydown', e => { if (e.key === 'Escape') closePanels(); });
function ngs(options, onPick) {                       // an ng-select-like dropdown with a typing box
  const el = document.createElement('div'); el.className = 'ng-select';
  el.innerHTML = '<div class="ng-select-container"><span class="ng-value-label"></span><div class="ng-input"><input role="combobox" style="border:none;width:80px"></div></div>';
  const inp = el.querySelector('input');
  const open = () => { closePanels(); const p = document.createElement('div'); p.className = 'ng-dropdown-panel';
    const r = el.getBoundingClientRect(); p.style.left = (r.left + scrollX) + 'px'; p.style.top = (r.bottom + scrollY) + 'px';
    document.body.appendChild(p);
    const draw = () => { p.innerHTML = options.filter(o => o.toLowerCase().includes(inp.value.toLowerCase()))
        .map(o => `<div class="ng-option" role="option">${o}</div>`).join('');
      p.querySelectorAll('.ng-option').forEach(o => o.onclick = (e) => { e.stopPropagation();
        el.querySelector('.ng-value-label').textContent = o.textContent; el.dataset.value = o.textContent; inp.value = ''; p.remove();
        onPick(o.textContent); }); };
    inp.oninput = draw; draw(); };
  el.querySelector('.ng-select-container').onclick = open;
  return el;
}
</script>"""

LIST = HEAD + r"""<script>const RET_STYLE = '__RET__';</script><h2>VIEW INVOICES</h2>
<div><label>Date From</label><input type="date" id="df"></div>
<div><label>Date To</label><input type="date" id="dt"></div>
<div><label>Invoice Number</label><input type="text" id="inv"></div>
<button id="search"><i class="fa fa-search"></i> SEARCH</button>
<div id="out"></div>
<script>
const t = new Date().toISOString().slice(0, 10); document.getElementById('df').value = t; document.getElementById('dt').value = t;
document.getElementById('search').onclick = () => {
  const rows = api('/api/invoices?from=' + document.getElementById('df').value + '&to=' + document.getElementById('dt').value).rows;
  setTimeout(() => {
    document.getElementById('out').innerHTML = `<div class="dataTables_filter"><input type="search" placeholder="SEARCH" id="q"></div>
      <table><thead><tr><th>ALL</th><th>SO NUMBER</th><th>INV NUMBER</th><th>DELIVERY DATE</th><th>DISTRIBUTOR</th><th>SALES REP</th><th>TERRITORY</th>
      <th>ROUTE</th><th>CUSTOMER</th><th>NET AMOUNT</th><th>RETURN NOTE AMOUNT</th><th>FINAL NET AMOUNT</th><th>DELIVERY</th><th>ON DELIVERY RETURN</th></tr></thead>
      <tbody>${rows.map(r => `<tr><td><input type="checkbox"></td><td>-</td><td>${r.inv}</td><td>${r.date}</td><td>${r.dist}</td><td>${r.rep}</td>
        <td>${r.territory}</td><td>${r.route}</td><td>${r.customer}</td><td>${r.net}</td><td>${r.ret_amount}</td><td>${r.final}</td><td>Delivered</td>
        <td>${r.returned ? `<span style="color:#c60">${r.returned}</span>` : (RET_STYLE === 'newtab' ? `<button class="btn" onclick="window.open('/it/Invoice_Delivery_Return/invoice/${r.id}', '_blank')"><i class="fa fa-undo"></i></button>`
          : RET_STYLE === 'button' ? `<span class="pointer" onclick="location.href='/it/Invoice_Delivery_Return/invoice/${r.id}'"><i class="fa fa-undo"></i></span>`
          : `<a href="/it/Invoice_Delivery_Return/invoice/${r.id}"><i class="fa fa-undo">&#8634;</i></a>`)}</td></tr>`).join('')
        || '<tr><td colspan="14">No data available in table</td></tr>'}</tbody></table>`;
    const q = document.getElementById('q');
    q.oninput = () => document.querySelectorAll('#out tbody tr').forEach(tr => {
      tr.style.display = tr.innerText.toLowerCase().includes(q.value.toLowerCase()) ? '' : 'none'; });
  }, 300);
};
</script></body></html>"""

RETURN = HEAD + r"""<h2>ADD INVOICE DELIVERY RETURN</h2>
<div><label>RET. Note No</label><input readonly value="RN/1000/1/1/1/00027"></div>
<div><label>Customer</label><input readonly value="__CUST__"></div>
<div><label>Invoice No</label><input readonly value="__INV__"></div>
<div id="rt"><label>Return Type *</label></div>
<div id="rs"><label>Reasons *</label></div>
<div id="items"></div>
<button id="close">CLOSE</button> <button id="save" disabled>SAVE</button>
<script>
const ID = __ID__; let rtype = '', reason = '';
const check = () => { const ok = rtype && reason; document.getElementById('save').disabled = !ok;
  document.getElementById('items').innerHTML = ok ? '<p>Invoice Items</p><table><tr><td>Lakmee Soy 60g</td><td>6</td></tr><tr><td>GROSS TOTAL</td><td>__NET__</td></tr><tr><td>NET TOTAL</td><td>__NET__</td></tr></table>' : ''; };
document.getElementById('rt').appendChild(ngs(['Whole Invoice Based', 'Item Based'], v => { rtype = v; check(); }));
document.getElementById('rs').appendChild(ngs(['Wrong Billing', 'Customer Refused', 'Damaged Goods'], v => { reason = v; check(); }));
document.getElementById('save').onclick = () => {
  const c = document.createElement('div'); c.className = 'confirm';
  c.innerHTML = '<h3>Confirmation Alert !</h3><p>Do you want to submit this record</p><button id="yes">Yes</button><button id="no">No</button>';
  document.body.appendChild(c);
  document.getElementById('no').onclick = () => c.remove();
  document.getElementById('yes').onclick = () => { c.remove(); const ans = api('/api/return', {id: ID, type: rtype, reason});
    if (ans.error) {
      if (ans.native) { alert(ans.error); return; }
      const e = document.createElement('div'); e.className = 'swal2-popup';
      e.innerHTML = `<h2 class="swal2-title">${ans.error}</h2><button class="swal2-confirm">OK</button>`;
      document.body.appendChild(e); e.querySelector('button').onclick = () => e.remove(); return; }
    const s = document.createElement('div'); s.className = 'swal2-popup';
    s.innerHTML = '<h2 class="swal2-title">Good job!</h2><div class="swal2-content">Invoice Delivery Return successfully inserted!</div><button class="swal2-confirm">OK</button>';
    document.body.appendChild(s);
    s.querySelector('button').onclick = () => { location.href = '/it/Invoice_Delivery_Return/index'; }; };
};
</script></body></html>"""

APPROVAL = HEAD + r"""<h2>OUTLET ACTIVATION APPROVAL</h2>
<div><label>SFA</label><span id="f-sfa"></span></div><div><label>Territory</label><span id="f-terr"></span></div>
<div><label>Route</label><span id="f-route"></span></div>
<div><label>From Date</label><input type="date" id="fd"></div><div><label>To Date</label><input type="date" id="td"></div>
<div id="f-status"><label>Status</label></div>
<button id="search"><i class="fa fa-search"></i> SEARCH</button>
<div id="out"></div>
<script>
const SHOW_STYLE = '__SHOW__'; let status = 'PENDING', size = 10, ticked = new Set();
document.getElementById('f-sfa').appendChild(ngs([], () => {}));
document.getElementById('f-terr').appendChild(ngs([], () => {}));
document.getElementById('f-route').appendChild(ngs([], () => {}));
const st = ngs(['PENDING', 'APPROVED', 'REJECTED'], v => { status = v; }); st.querySelector('.ng-value-label').textContent = 'PENDING';
document.getElementById('f-status').appendChild(st);
const t = new Date().toISOString().slice(0, 10); document.getElementById('fd').value = t; document.getElementById('td').value = t;
const draw = (rows) => {
  const shown = rows.slice(0, size);
  const show = SHOW_STYLE === 'ng' ? '<span id="show-wrap">Show <span id="show-box"></span> Entries</span>'
    : `Show <select id="show">${[10, 25, 50, 100, 1000].map(n => `<option ${n === size ? 'selected' : ''}>${n}</option>`).join('')}</select> Entries`;
  document.getElementById('out').innerHTML = `<button id="bulk" class="btn">Bulk Approve</button><div>${show}</div>
    <table><thead><tr><th>Select</th><th>#</th><th>TERRITORY</th><th>RSM</th><th>ASM</th><th>ASE</th><th>OUTLET NAME</th></tr></thead>
    <tbody>${shown.map((r, k) => `<tr><td><input type="checkbox" data-id="${r.id}"></td><td>${k + 1}</td><td>${r.territory}</td><td>-</td><td>-</td><td>-</td><td>${r.name}</td></tr>`).join('')}</tbody></table>
    <p>Showing ${shown.length ? 1 : 0} - ${shown.length} of ${rows.length} entries</p>`;
  if (SHOW_STYLE === 'ng') { const b = ngs(['10', '25', '50', '100', '1000'], v => { size = +v; }); b.querySelector('.ng-value-label').textContent = String(size);
    document.getElementById('show-box').appendChild(b); }
  else document.getElementById('show').onchange = e => { size = +e.target.value; };
  const boxes = [...document.querySelectorAll('#out tbody input[type=checkbox]')];
  boxes.forEach((b, k) => b.onclick = () => { if (k === 0 && b.checked) boxes.forEach(x => x.checked = true); });   // SFA: the first ticks all
  document.getElementById('bulk').onclick = () => {
    const ids = boxes.filter(b => b.checked).map(b => +b.dataset.id); if (!ids.length) return;
    const names = api('/api/approve', {ids}).names;
    const p = document.createElement('div'); p.className = 'swal2-popup'; p.style.height = '70vh'; p.style.overflow = 'auto';
    p.innerHTML = `<h2 class="swal2-title">Approved Outlets</h2><div class="swal2-content">${names.map(n => `<p style="margin:14px 0">${n}</p>`).join('')}</div>
      <button class="swal2-confirm">OK</button>`;
    document.body.appendChild(p); p.querySelector('button').onclick = () => { p.remove(); document.getElementById('search').click(); };
  };
};
document.getElementById('search').onclick = () => {
  const rows = api('/api/outlets?from=' + document.getElementById('fd').value + '&to=' + document.getElementById('td').value + '&status=' + status).rows;
  setTimeout(() => draw(rows), 300);
};
</script></body></html>"""

INDEX = HEAD + "<h2>VIEW INVOICE RETURN NOTE</h2><div><label>Invoice No</label><input></div></body></html>"
RET_LABEL = {"Whole Invoice Based": "Whole Return", "Item Based": "Partial Return"}


class FakeInvoiceSFA:
    def __init__(self, invoices, ret_style="link", outlets=None, alert_style="popup", show_style="select"):
        """invoices: [{id, inv, date (YYYY-MM-DD), territory, customer, net, rep, dist, route, outlet}] — made-up only.
        outlets: [{id, name, territory, date, status: PENDING|APPROVED}]; an invoice whose outlet is PENDING can't be
        returned ("Outlet is not approved")."""
        self.outlets = [dict(o) for o in (outlets or [])]
        self.approved = []
        self.alert_style = alert_style        # popup (SFA's own box) | native (a browser alert())
        self.show_style = show_style          # select (<select>) | ng (an ng-select) for "Show [10] Entries"
        self.invoices = [dict(i, returned=i.get("returned", ""), ret_amount="0.00", final=i["net"]) for i in invoices]
        self.returns = []
        self.ret_style = ret_style            # link (<a href>) | newtab (button -> window.open) | button (click handler)
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body, ctype="text/html; charset=utf-8"):
                b = body if isinstance(body, bytes) else body.encode()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                u = urlparse(self.path)
                if u.path == "/login":
                    return self._send(LOGIN)
                if u.path == "/api/invoices":
                    q = dict(x.split("=", 1) for x in u.query.split("&") if "=" in x)
                    rows = [i for i in me.invoices if q.get("from", "") <= i["date"] <= q.get("to", "9999")]
                    return self._send(json.dumps({"rows": rows}), "application/json")
                if u.path == "/it/invoice":
                    return self._send(LIST.replace("__RET__", me.ret_style))
                m = re.match(r"^/it/Invoice_Delivery_Return/invoice/(\d+)$", u.path)
                if m:
                    inv = next(i for i in me.invoices if i["id"] == int(m[1]))
                    return self._send(RETURN.replace("__ID__", str(inv["id"])).replace("__INV__", inv["inv"])
                                      .replace("__CUST__", inv["customer"]).replace("__NET__", inv["net"]))
                if u.path == "/it/Invoice_Delivery_Return/index":
                    return self._send(INDEX)
                if u.path == "/it/Outlet/Approval/index":
                    return self._send(APPROVAL.replace("__SHOW__", me.show_style))
                if u.path == "/api/outlets":
                    q = dict(x.split("=", 1) for x in u.query.split("&") if "=" in x)
                    rows = [o for o in me.outlets if o["status"] == q.get("status", "PENDING")
                            and q.get("from", "") <= o["date"] <= q.get("to", "9999")]
                    return self._send(json.dumps({"rows": rows}), "application/json")
                return self._send("<html><body>Dashboard</body></html>")

            def do_POST(self):
                u = urlparse(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if u.path == "/login":
                    self.send_response(302)
                    self.send_header("Location", "/dashboard")
                    self.end_headers()
                    return
                if u.path == "/api/approve":
                    ids = json.loads(body or b"{}").get("ids", [])
                    names = []
                    for o in me.outlets:
                        if o["id"] in ids and o["status"] == "PENDING":
                            o["status"] = "APPROVED"
                            names.append(o["name"])
                    me.approved.append(names)
                    return self._send(json.dumps({"names": names}), "application/json")
                if u.path == "/api/return":
                    d = json.loads(body or b"{}")
                    inv = next((i for i in me.invoices if i["id"] == d["id"]), {})
                    out = next((o for o in me.outlets if o["name"] == inv.get("outlet")), None)
                    if out and out["status"] != "APPROVED":
                        return self._send(json.dumps({"error": "Outlet is not approved", "native": me.alert_style == "native"}),
                                          "application/json")
                    me.returns.append(d)
                    for i in me.invoices:
                        if i["id"] == d["id"]:
                            i.update(returned=RET_LABEL.get(d["type"], "Return"), ret_amount=i["net"], final="0.00")
                    return self._send("{}", "application/json")
                self._send("{}", "application/json")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
