"""
bill_cancel_sfa.py
Bill Cancellation's SFA side (one browser, one tab, invoices one after another):

  find_invoice   SALES › View Invoices (/it/invoice): Date From and Date To = the day(s) asked, SEARCH, then the
                 invoice number in the table's own search box -> the row (territory, customer, rep, amounts,
                 ON DELIVERY RETURN: the ↺ icon, or the return type once it has one, e.g. "Whole Return")
  cancel         the ↺ icon -> ADD INVOICE DELIVERY RETURN (/it/Invoice_Delivery_Return/invoice/<id>): Return Type,
                 Reasons (your Setup values) -> the invoice's items appear -> SAVE -> "Confirmation Alert ! Do you want to
                 submit this record" Yes -> "Good job! Invoice Delivery Return successfully inserted!" OK -> back on
                 View Invoices the invoice must now show its return under ON DELIVERY RETURN.
  read_options   opens the Delivery Return page of any recent invoice (nothing is saved) and reads what Return Type and
                 Reasons offer, for the Setup screen.
  approve_outlets  when SFA answers SAVE with "Outlet is not approved" (a new outlet): OUTLET ACTIVATION APPROVAL
                 (/it/Outlet/Approval/index): From Date = the 1st of this month, To Date = today, Status PENDING, SEARCH,
                 Show 1000 entries, SEARCH again, the first box under Select (it ticks them all), Bulk Approve, the long
                 pop-up of approved outlets -> scrolled down, OK. Then the invoice is cancelled again (bill_cancel.py).
"""

import re
import time
import uuid
from datetime import date, timedelta

import sfa_automation as SA
import loading_create as LC
import sequence_store as SS

_TABLE_JS = r"""
([token]) => {
  // View Invoices' table: [{cells: {HEADER: text}, ret: token of the ↺ in ON DELIVERY RETURN (if it's an icon)}]
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const head = h => norm(norm(h.innerText).toUpperCase().replace(/[^A-Z0-9#\-() ]/g, ' '));
  for (const t of [...document.querySelectorAll('table')].filter(vis)) {
    let hs = [...t.querySelectorAll('thead th, thead td')].map(head);
    if (!hs.length) { const first = t.querySelector('tr'); if (first) hs = [...first.children].map(head); }
    if (!hs.some(h => h.includes('INV NUMBER') || h === 'INVOICE NO' || h.includes('INVOICE NUMBER'))) continue;
    const ri = hs.findIndex(h => h.includes('ON DELIVERY RETURN'));
    const rows = [];
    [...t.querySelectorAll('tbody tr')].forEach((r, k) => {
      const c = [...r.children]; if (c.length < 4) return;
      const cells = {}; hs.forEach((h, i) => { if (c[i] && h) cells[h] = norm(c[i].innerText); });
      let ret = '', retText = '';
      if (ri >= 0 && c[ri]) {
        retText = norm(c[ri].innerText);
        if (!/[A-Za-z]/.test(retText)) retText = '';          // only an icon (↺): no return yet
        // the ↺: the visible clickable thing in the cell (a link / button / click handler), else the icon itself
        const all = [...c[ri].querySelectorAll('a, button, [role=button], [onclick], i, svg, img, span')];
        const shown = all.filter(e => vis(e) && e.getBoundingClientRect().width > 0);
        const isBtn = e => e.matches('a, button, [role=button], [onclick]');
        const pick = shown.find(isBtn) || shown.map(e => e.closest('a, button, [role=button], [onclick]')).find(Boolean)
                     || shown[0] || all.find(isBtn) || all[0];
        if (pick && !retText) {
          const btn = (c[ri].contains(pick.closest('a, button, [role=button], [onclick]')) && pick.closest('a, button, [role=button], [onclick]')) || pick;
          btn.setAttribute('data-chimera-ret', `${token}-${k}`); ret = `${token}-${k}`;
        }
      }
      rows.push({cells, ret, retText});
    });
    return {table: true, rows, headers: hs};
  }
  const txt = document.body.innerText || '';
  return {table: false, rows: [], empty: /no (data|records?|matching|entries)|nothing found/i.test(txt)};
}
"""

_TABLE_SEARCH = ("div.dataTables_filter input, input[type=search], input[placeholder='SEARCH' i], "
                 "input[placeholder*='search' i]:not([role=combobox])")

_OPTIONS_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const panels = [...document.querySelectorAll('%PANEL%')].filter(vis);
  return panels.flatMap(p => [...p.querySelectorAll('%OPTION%')]).filter(vis).map(o => o.textContent.replace(/\s+/g, ' ').trim())
    .filter(Boolean);
}
""".replace("%PANEL%", SA.PANEL_SEL).replace("%OPTION%", SA.OPTION_SEL)


class StepError(Exception):
    def __init__(self, step, message):
        super().__init__(message)
        self.step, self.message = step, message


class OutletNotApproved(StepError):
    """SFA said "Outlet is not approved" — the invoice's outlet is new and waits in Outlet Activation Approval."""
    def __init__(self, text):
        super().__init__("cancel", f"SFA said: {text}")
        self.text = text


NOT_APPROVED = re.compile(r"outlet\W+(is\W+)?not\W+(yet\W+)?approv", re.I)


def _mdy(iso):
    y, m, d = iso.split("-")
    return f"{m}/{d}/{y}"


async def _set_date(page, label, iso, where="View Invoices"):
    ctrl, kind = await SA._find_field(page, label)
    if ctrl is None:
        raise StepError("search", f"{where} has no '{label}' box — check the page address in Bill Cancellation › Setup.")
    if kind == "date":
        await ctrl.fill(iso)
    else:
        ph = (await ctrl.get_attribute("placeholder") or "").lower()
        y, m, d = iso.split("-")
        text = f"{d}/{m}/{y}" if ph.startswith("dd") else (iso if ph.startswith("yyyy") else f"{m}/{d}/{y}")
        await ctrl.click()
        await ctrl.fill(text)
        await page.keyboard.press("Escape")
    await ctrl.evaluate("e => { e.dispatchEvent(new Event('input', {bubbles: true})); "
                        "e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }")
    await page.wait_for_timeout(250)


async def _open(page, cfg, url, timeout_ms, field, log):
    await SA.goto(page, url, timeout_ms)
    await SA._settle(page)
    if await SA._ensure_logged_in(page, cfg, timeout_ms):
        log("The SFA session had expired — logged in again.")
        await SA.goto(page, url, timeout_ms)
        await SA._settle(page)
    deadline = time.time() + timeout_ms / 1000
    while (await SA._find_field(page, field))[0] is None:
        if time.time() > deadline:
            raise StepError("open", f"{url} opened but its '{field}' box never appeared — check the page address in "
                                    "Bill Cancellation › Setup.")
        await page.wait_for_timeout(400)


async def _table(page, timeout_s):
    token = uuid.uuid4().hex[:8]
    deadline, res = time.time() + timeout_s, None
    while time.time() < deadline:
        res = await page.evaluate(_TABLE_JS, [token])
        if res["table"] and res["rows"]:
            return res
        if res.get("empty"):
            return res
        await page.wait_for_timeout(600)
    return res or {"table": False, "rows": []}


def _cell(cells, *names):
    for n in names:
        for k, v in cells.items():
            if k == n:
                return v
    for n in names:
        for k, v in cells.items():
            if n in k:
                return v
    return ""


def row_info(r):
    c = r["cells"]
    return {"invoice_no": _cell(c, "INV NUMBER", "INVOICE NUMBER", "INVOICE NO"),
            "territory": _cell(c, "TERRITORY"), "customer": _cell(c, "CUSTOMER"),
            "rep": _cell(c, "SALES REP"), "distributor": _cell(c, "DISTRIBUTOR"), "route": _cell(c, "ROUTE"),
            "net": _cell(c, "NET AMOUNT"), "final_net": _cell(c, "FINAL NET AMOUNT"),
            "return_note": _cell(c, "RETURN NOTE AMOUNT"), "delivery": _cell(c, "DELIVERY DATE"),
            "returned": r.get("retText") or "", "ret": r.get("ret") or ""}


async def find_invoice(page, cfg, st, invoice_no, day_from, day_to, log):
    """-> {'rows': [row_info...]} for that invoice number (normally one)."""
    await _open(page, cfg, st["invoice_url"], st["timeout_ms"], "Date From", log)
    await _set_date(page, "Date From", day_from)
    await _set_date(page, "Date To", day_to)
    btn, _l, seen = await SA._find_button(page, "SEARCH", 10000)
    if btn is None:
        raise StepError("search", "View Invoices has no SEARCH button. Buttons seen: " + ("; ".join(seen[:10]) or "none"))
    await btn.click()
    await SA._settle(page, 6000)
    first = await _table(page, max(20, st["timeout_ms"] / 1000))
    if not first.get("table"):
        return {"rows": [], "empty": bool(first.get("empty"))}
    box = page.locator(_TABLE_SEARCH).first
    if await box.count():
        await box.fill("")
        await box.type(invoice_no, delay=8)
        await page.wait_for_timeout(900)
    res = await _table(page, 10)
    want = SS.squash(invoice_no)
    rows = [row_info(r) for r in res.get("rows", [])]
    return {"rows": [r for r in rows if SS.squash(r["invoice_no"]) == want]}


async def _wait_field(page, label, timeout_s):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        ctrl, kind = await SA._find_field(page, label)
        if ctrl is not None:
            return ctrl, kind
        await page.wait_for_timeout(400)
    return None, None


async def _open_return_page(page, row, st):
    """The ↺ under ON DELIVERY RETURN -> ADD INVOICE DELIVERY RETURN, in this tab. Works whether SFA opens it in the same
    tab (a link or a click handler) or in a new one (the address is taken and opened here)."""
    if not row.get("ret"):
        raise StepError("open", "The invoice has no delivery return button (↺) in SFA.")
    btn = page.locator(f"[data-chimera-ret='{row['ret']}']").first
    href = (await btn.evaluate("e => { const a = e.closest('a'); return a ? (a.href || a.getAttribute('href') || '') : ''; }")) or ""
    before = page.url
    if href and not href.startswith("javascript") and not href.endswith("#") and "/Invoice_Delivery_Return/" in href:
        await SA.goto(page, href, st["timeout_ms"])
    else:
        opened = []

        def on_page(pg):
            opened.append(pg)
        page.context.on("page", on_page)
        try:
            try:
                await btn.scroll_into_view_if_needed(timeout=3000)
                await btn.click(timeout=5000)
            except Exception:
                await btn.evaluate("e => e.click()")       # an icon with no size: click it the way a script would
            for _ in range(8):                             # a new tab?
                if opened:
                    break
                await page.wait_for_timeout(250)
        finally:
            page.context.remove_listener("page", on_page)
        if opened:
            new = opened[0]
            try:
                await new.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            url = new.url
            await new.close()
            if url and url != "about:blank":
                await SA.goto(page, url, st["timeout_ms"])
    deadline = time.time() + max(25, st["timeout_ms"] / 1000)
    while time.time() < deadline:
        ctrl, _k = await SA._find_field(page, "Return Type")
        if ctrl is not None:
            await SA._settle(page, 4000)
            return
        await _not_approved_check(page)
        await page.wait_for_timeout(500)
    heading = await page.get_by_text(re.compile(r"add invoice delivery return", re.I)).count()
    path = ""
    try:
        import os as _os
        from datetime import datetime as _dt
        d = _os.path.join(_os.path.expanduser("~"), "Chimera", "screenshots", "bill_cancel")
        _os.makedirs(d, exist_ok=True)
        path = _os.path.join(d, f"{_dt.now():%Y%m%d_%H%M%S}_return_page.png")
        await page.screenshot(path=path, full_page=True)
    except Exception:
        path = ""
    where = page.url
    if heading:
        why = "ADD INVOICE DELIVERY RETURN opened, but Chimera couldn't find its Return Type box"
    elif where == before:
        why = "Clicked the delivery return button (↺) but SFA stayed on View Invoices"
    else:
        why = f"Clicked the delivery return button (↺) but SFA went to {where} instead of ADD INVOICE DELIVERY RETURN"
    raise StepError("open", why + (f". Screenshot: {path}" if path else "") + " — send it to support.")


async def _not_approved_check(page):
    """'Outlet is not approved' showing (SFA's pop-up or a browser alert)? -> OK pressed, OutletNotApproved raised."""
    native = getattr(page, "_chimera_alerts", None)
    for msg in list(native or []):
        if NOT_APPROVED.search(msg):
            native.remove(msg)
            raise OutletNotApproved(msg)
    dlg = await LC._dialog(page)
    if dlg:
        txt = f"{dlg.get('title', '')} {dlg.get('text', '')}".strip()
        if NOT_APPROVED.search(txt):
            await LC._dismiss(page, ("ok", "close"))
            raise OutletNotApproved(txt)


async def _answer(page, timeout_s, log):
    """SAVE was pressed: 'Confirmation Alert ! Do you want to submit this record' -> Yes, then 'Good job!' -> OK."""
    deadline, asked = time.time() + timeout_s, 0
    native = getattr(page, "_chimera_alerts", None)
    while time.time() < deadline:
        await page.wait_for_timeout(600)
        if native:                                        # a browser alert() (Chimera already pressed its OK)
            msg = native.pop(0)
            if NOT_APPROVED.search(msg):
                raise OutletNotApproved(msg)
            if re.search(r"good job|success|inserted|added|saved", msg, re.I) and not re.search(r"error|failed|cannot|invalid", msg, re.I):
                return msg
            raise StepError("save", f"SFA said: {msg}")
        dlg = await LC._dialog(page)
        if not dlg:
            continue
        txt = f"{dlg.get('title', '')} {dlg.get('text', '')}".strip()
        low = txt.lower()
        if NOT_APPROVED.search(txt):
            await LC._dismiss(page, ("ok", "close"))
            raise OutletNotApproved(txt)
        if re.search(r"good job|success|inserted|added|saved", low) and not re.search(r"error|failed|cannot|invalid", low):
            await LC._dismiss(page, ("ok", "close"))
            return txt
        if re.search(r"confirm|do you want|are you sure|submit", low) and asked < 3:
            clicked = await LC._dismiss(page, ("yes", "ok", "confirm"))
            log(f"SFA asked: '{txt}' — answered {clicked or 'Yes'}.")
            asked += 1
            await page.wait_for_timeout(1200)
            continue
        await LC._dismiss(page)
        raise StepError("save", f"SFA said: {txt}")
    raise StepError("save", f"SFA didn't confirm within {int(timeout_s)} s — check View Invoices before running it again.")


async def cancel(page, cfg, st, row, bs, dry_run, log, shot):
    """On the invoice's row (from find_invoice): fills the delivery return and saves it. -> 'saved' | 'dry_run'.
    Raises OutletNotApproved when SFA says "Outlet is not approved" (as its own pop-up or a browser alert)."""
    alerts = []

    def on_dialog(dl):                                    # a browser alert(): note it and press its OK
        alerts.append(dl.message)
        import asyncio as _a
        _a.ensure_future(dl.accept())
    page._chimera_alerts = alerts
    page.on("dialog", on_dialog)
    try:
        return await _cancel(page, cfg, st, row, bs, dry_run, log, shot)
    finally:
        page.remove_listener("dialog", on_dialog)
        page._chimera_alerts = None


async def _cancel(page, cfg, st, row, bs, dry_run, log, shot):
    await _open_return_page(page, row, st)
    for label, value in (("Return Type", bs["return_type"]), ("Reasons", bs["reason"])):
        try:
            await SA.fill_filter(page, {"label": label, "type": "dropdown", "value": value}, date.today().isoformat())
        except SA.StepError as e:
            raise StepError("fill", f"{label}: {e.message} (change it in Bill Cancellation › Setup).")
        await page.wait_for_timeout(500)
    # the invoice's items appear once both are filled; SAVE is at the bottom
    for _ in range(20):
        if await page.get_by_text(re.compile(r"invoice items|net total|gross total", re.I)).count():
            break
        await page.wait_for_timeout(400)
    await page.keyboard.press("End")
    await page.wait_for_timeout(400)
    path = await shot(page, f"return_{row['invoice_no']}")
    if dry_run:
        log(f"Dry run — {row['invoice_no']}: Return Type and Reasons filled, SAVE not pressed." +
            (f" Screenshot: {path}" if path else ""), "warn")
        return "dry_run"
    btn = None
    for _ in range(15):                        # SAVE stays disabled until both boxes are filled
        btn, _l, seen = await SA._find_button(page, "SAVE", 3000)
        if btn is not None:
            break
        await page.wait_for_timeout(400)
    if btn is None:
        raise StepError("save", "The SAVE button didn't become available on ADD INVOICE DELIVERY RETURN.")
    await btn.scroll_into_view_if_needed()
    await btn.click()
    msg = await _answer(page, max(30, st["timeout_ms"] / 1000), log)
    log(f"SFA: {msg}")
    return "saved"


async def read_options(page, cfg, st, return_type, log):
    """-> {'return_types': [...], 'reasons': [...]} from the Delivery Return page of a recent invoice (not saved)."""
    today = date.today()
    found = None
    for back in (0, 1, 3, 7, 14):
        await _open(page, cfg, st["invoice_url"], st["timeout_ms"], "Date From", log)
        await _set_date(page, "Date From", (today - timedelta(days=back)).isoformat())
        await _set_date(page, "Date To", today.isoformat())
        btn, _l, _s = await SA._find_button(page, "SEARCH", 10000)
        if btn is None:
            raise StepError("search", "View Invoices has no SEARCH button.")
        await btn.click()
        await SA._settle(page, 6000)
        res = await _table(page, max(20, st["timeout_ms"] / 1000))
        found = next((row_info(r) for r in res.get("rows", []) if r.get("ret")), None)
        if found:
            break
    if not found:
        raise StepError("search", "No invoice in the last 14 days has a delivery return button to read the options from.")
    await _open_return_page(page, found, st)
    out = {}
    for label, key in (("Return Type", "return_types"), ("Reasons", "reasons")):
        ctrl, kind = await SA._find_field(page, label)
        if ctrl is None:
            out[key] = []
            continue
        if kind == "select":
            out[key] = [o for o in await ctrl.evaluate("e => [...e.options].map(o => o.text.trim())") if o]
        else:
            await SA._open_panel(page, ctrl, kind)
            await page.wait_for_timeout(400)
            out[key] = await page.evaluate(_OPTIONS_JS)
            await SA._close_panel(page)
        if key == "return_types" and out[key]:
            pick = return_type if return_type in out[key] else out[key][0]
            try:                                   # Reasons may depend on the return type
                await SA.fill_filter(page, {"label": label, "type": "dropdown", "value": pick}, today.isoformat())
            except SA.StepError:
                pass
            await page.wait_for_timeout(500)
    log(f"Read from SFA: Return Type {', '.join(out.get('return_types') or ['—'])}; Reasons {', '.join(out.get('reasons') or ['—'])}.")
    return out


# ---------------------------------------------------------------------------
# Outlet Activation Approval — for "Outlet is not approved"
# ---------------------------------------------------------------------------
_APPROVAL_JS = r"""
([tick]) => {
  // OUTLET ACTIVATION APPROVAL's table: rows, how many are ticked, the outlet names; tick='first' clicks the first
  // box under Select (SFA then ticks them all), tick='rest' clicks any still unticked.
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  for (const t of [...document.querySelectorAll('table')].filter(vis)) {
    let hs = [...t.querySelectorAll('thead th, thead td')].map(h => norm(h.innerText).toUpperCase());
    if (!hs.length) { const f = t.querySelector('tr'); if (f) hs = [...f.children].map(h => norm(h.innerText).toUpperCase()); }
    if (!hs.some(h => h === 'SELECT' || h.startsWith('SELECT')) || !hs.some(h => h.includes('TERRITORY'))) continue;
    const si = hs.findIndex(h => h.startsWith('SELECT'));
    const ni = hs.findIndex(h => /OUTLET|CUSTOMER|SHOP/.test(h) && /NAME/.test(h)) >= 0
             ? hs.findIndex(h => /OUTLET|CUSTOMER|SHOP/.test(h) && /NAME/.test(h)) : hs.findIndex(h => /NAME/.test(h));
    const rows = [...t.querySelectorAll('tbody tr')].map(r => ({r, box: (r.children[si] || r).querySelector('input[type=checkbox]')}))
      .filter(x => x.box);
    if (tick === 'first' && rows.length) rows[0].box.click();
    if (tick === 'rest') rows.filter(x => !x.box.checked).forEach(x => x.box.click());
    return {table: true, rows: rows.length, ticked: rows.filter(x => x.box.checked).length,
            names: rows.map(x => ni >= 0 && x.r.children[ni] ? norm(x.r.children[ni].innerText) : '').filter(Boolean)};
  }
  const txt = document.body.innerText || '';
  return {table: false, rows: 0, ticked: 0, names: [], empty: /showing 0\s*(-|to)\s*0 of 0|no (data|records?|matching|entries)/i.test(txt)};
}
"""

_SHOW_JS = r"""
([want]) => {
  // "Show [10] Entries": a plain <select>, or an ng-select / p-dropdown between the words Show and Entries
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  for (const sel of [...document.querySelectorAll('select')].filter(vis)) {
    const o = [...sel.options].find(o => norm(o.text) === want || o.value === want);
    if (o) { sel.value = o.value; sel.dispatchEvent(new Event('input', {bubbles: true}));
             sel.dispatchEvent(new Event('change', {bubbles: true})); return {done: 'select'}; }
  }
  const boxes = [...document.querySelectorAll('ng-select, .ng-select, p-dropdown, .p-dropdown, [role=combobox], .dropdown')].filter(vis);
  for (const b of boxes) {
    let up = b.parentElement, k = 0;
    while (up && k++ < 4 && !/\bshow\b/i.test(norm(up.innerText))) up = up.parentElement;
    const words = up ? norm(up.innerText) : '';
    if (!up || words.length > 60 || !/\bshow\b/i.test(words) || !/entries/i.test(words)) continue;   // just "Show 10 Entries"
    const tok = 'chimera-show'; b.setAttribute('data-chimera-show', tok); return {done: 'open', sel: `[data-chimera-show="${tok}"]`};
  }
  return {done: ''};
}
"""

_BIG_POPUP_JS = r"""
([press]) => {
  // the pop-up after Bulk Approve (a long list of the approved outlets): its text; press=true scrolls it to the
  // bottom and presses its OK
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const known = [...document.querySelectorAll('.swal2-popup, .swal-modal, .sweet-alert, [role=dialog], [role=alertdialog], .modal.show .modal-content, .p-dialog, .mat-dialog-container')].filter(vis).pop();
  let box = known, ok = null;
  const okRe = /^(ok|okay|close|done)$/i;
  if (!box) {
    ok = [...document.querySelectorAll('button, .btn, [role=button], input[type=button]')].filter(b => okRe.test(norm(b.innerText || b.value)))
      .find(b => { let u = b; while (u && u !== document.body) { const cs = getComputedStyle(u);
        if (cs.position === 'fixed' || +cs.zIndex >= 100) return true; u = u.parentElement; } return false; });
    if (!ok) return null;
    box = ok.parentElement; for (let k = 0; k < 8 && box.parentElement && box.parentElement !== document.body; k++) {
      if (getComputedStyle(box).position === 'fixed') break; box = box.parentElement; }
  }
  const text = norm(box.innerText);
  if (!press) return {text};
  [box, ...box.querySelectorAll('*')].forEach(e => { if (e.scrollHeight > e.clientHeight + 4) e.scrollTop = e.scrollHeight; });
  ok = ok || [...box.querySelectorAll('button, .btn, [role=button], input[type=button]')].find(b => okRe.test(norm(b.innerText || b.value)))
          || [...box.querySelectorAll('button, .btn, [role=button]')].find(b => /yes|confirm/i.test(norm(b.innerText)));
  if (!ok) return {text, pressed: false};
  ok.scrollIntoView({block: 'center'}); ok.click();
  return {text, pressed: norm(ok.innerText || ok.value)};
}
"""


async def _approval_table(page, timeout_s, tick=""):
    deadline, res = time.time() + timeout_s, None
    while time.time() < deadline:
        res = await page.evaluate(_APPROVAL_JS, [tick])
        if res["rows"] or res.get("empty") or (res["table"] and time.time() > deadline - timeout_s + 4):
            return res
        await page.wait_for_timeout(600)
    return res or {"table": False, "rows": 0, "ticked": 0, "names": []}


async def _search(page, where):
    btn, _l, _seen = await SA._find_button(page, "SEARCH", 8000)
    if btn is None:
        raise StepError("approve", f"{where}: the SEARCH button wasn't found.")
    await btn.click()
    await SA._settle(page, 4000)
    await page.wait_for_timeout(800)


async def _show_entries(page, want="1000"):
    got = await page.evaluate(_SHOW_JS, [want])
    if got.get("done") == "open":
        box = page.locator(got["sel"]).first
        await box.click()
        opt = page.locator(SA.PANEL_SEL).locator(SA.OPTION_SEL).filter(has_text=re.compile(rf"^\s*{want}\s*$"))
        try:
            await opt.first.click(timeout=4000)
            return True
        except Exception:
            await page.keyboard.press("Escape")
            return False
    return got.get("done") == "select"


async def approve_outlets(page, cfg, st, log, shot):
    """Approves every PENDING outlet of this month in OUTLET ACTIVATION APPROVAL (SFA's own Bulk Approve) — again,
    up to 5 rounds, while more are still pending (e.g. when Show 1000 couldn't be set).
    -> {'pending': n, 'approved': n, 'names': [...], 'said': the last pop-up's text}"""
    total = {"pending": 0, "approved": 0, "names": [], "said": ""}
    for _round in range(5):
        got = await _approve_round(page, cfg, st, log, shot)
        if not got["approved"]:
            break
        total["pending"] = max(total["pending"], got["pending"])
        total["approved"] += got["approved"]
        total["names"] += got["names"]
        total["said"] = got["said"]
        if got["approved"] >= got["pending"] and not got.get("more"):
            break
    return total


async def _approve_round(page, cfg, st, log, shot):
    where = "Outlet Activation Approval"
    url = st.get("approval_url") or "https://lakmee.salespro.lk/it/Outlet/Approval/index"
    log(f"Opening {where} to approve the new outlets…")
    await _open(page, cfg, url, st["timeout_ms"], "From Date", log)
    today = date.today()
    await _set_date(page, "From Date", today.replace(day=1).isoformat(), where)
    await _set_date(page, "To Date", today.isoformat(), where)
    try:
        await SA.fill_filter(page, {"label": "Status", "type": "dropdown", "value": "PENDING"}, today.isoformat())
    except SA.StepError as e:
        raise StepError("approve", f"{where} › Status: {e.message}")
    await _search(page, where)
    res = await _approval_table(page, max(15, st["timeout_ms"] / 1000))
    if not res["rows"]:
        return {"pending": 0, "approved": 0, "names": [], "said": ""}
    if await _show_entries(page, "1000"):                  # every entry on one page, then SEARCH again
        await page.wait_for_timeout(500)
        await _search(page, where)
        res = await _approval_table(page, max(15, st["timeout_ms"] / 1000))
    else:
        log(f"{where}: couldn't set Show to 1000 — approving the {res['rows']} shown.", "warn")
    pending, names = res["rows"], res["names"]
    more = bool(re.search(r"of\s+(\d+)\s+entries", await page.inner_text("body"), re.I)) and \
        int(re.search(r"of\s+(\d+)\s+entries", await page.inner_text("body"), re.I).group(1)) > pending
    res = await _approval_table(page, 5, tick="first")      # SFA ticks them all from the first box
    await page.wait_for_timeout(700)
    res = await _approval_table(page, 5)
    if res["ticked"] < res["rows"]:
        res = await _approval_table(page, 5, tick="rest")
    if res["ticked"] == 0:
        raise StepError("approve", f"{where}: the boxes under Select couldn't be ticked.")
    path = await shot(page, "outlet_approval")
    btn, _l, _seen = await SA._find_button(page, "Bulk Approve", 8000)
    if btn is None:
        raise StepError("approve", f"{where}: the Bulk Approve button wasn't found." + (f" Screenshot: {path}" if path else ""))
    await btn.scroll_into_view_if_needed()
    alerts = []

    def on_dialog(dl):
        alerts.append(dl.message)
        import asyncio as _a
        _a.ensure_future(dl.accept())
    page.on("dialog", on_dialog)
    said, asked = "", 0
    try:
        await btn.click()
        deadline = time.time() + max(30, st["timeout_ms"] / 1000)
        while time.time() < deadline:
            await page.wait_for_timeout(700)
            if alerts:
                said = alerts.pop(0)
                if re.search(r"are you sure|confirm|do you want", said, re.I) and asked < 3:
                    asked += 1
                    continue
                break
            pop = await page.evaluate(_BIG_POPUP_JS, [False])
            if not pop:
                continue
            txt = pop["text"]
            if re.search(r"are you sure|do you want|confirm", txt, re.I) and not re.search(r"approved", txt, re.I) and asked < 3:
                await LC._dismiss(page, ("yes", "ok", "confirm"))
                asked += 1
                log(f"SFA asked: '{txt[:120]}' — answered Yes.")
                continue
            done = await page.evaluate(_BIG_POPUP_JS, [True])   # scrolled down, OK
            said = (done or pop)["text"]
            break
    finally:
        page.remove_listener("dialog", on_dialog)
    if not said:
        raise StepError("approve", f"{where}: SFA didn't answer Bulk Approve within {int(max(30, st['timeout_ms'] / 1000))} s — "
                                   "check the page in SFA.")
    if re.search(r"error|failed|cannot|can't|invalid", said, re.I) and not re.search(r"approved", said, re.I):
        raise StepError("approve", f"{where}: SFA said: {said[:300]}")
    await page.wait_for_timeout(800)
    return {"pending": pending, "approved": res["ticked"], "names": names, "said": said, "more": more}
