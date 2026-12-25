"""
itinerary_update.py
Enters approved Route wise Target Planner sheets (itinerary_planner.py) in SFA. Writes to SFA — dry run by default
(everything is filled in, nothing is saved) until you switch it off after testing on the test distributor.

  Month template   ITINERARY › Month Template (/it/month-template): Year + Month -> SEARCH. Already there -> left
                   as it is. Not there -> /it/month-template/create: Year, Month, each day WORKING DAY / HOLIDAY /
                   POYA DAY (from the template in Chimera) -> SAVE -> "Confirmation Alert" Yes -> "Good job!" OK.
                   Once per month, for everyone.
  Already there?   View SR Individual Itinerary (read only, as Outlet Updates reads it): if the territory's rep
                   already has this month in SFA, Chimera doesn't add a second one. It reports which days SFA
                   already has routes on (kept as they are) and which empty days the planner would fill.
  Itinerary        /it/month-itinerary/create: Distributor, Sales Rep (the only one SFA offers if not set), Year,
                   Month -> the calendar -> per day WD / H / PD and the route -> SAVE -> Yes -> "Good job! Month
                   Itinerary successfully added!" OK.
  Approval         (optional, on by default) ITINERARY › Itinerary Approval (/it/Itinerary/Approval/index): Year,
                   Month, Distributor, Sales Rep, Status PENDING -> SEARCH -> APPROVE on the rep's row ->
                   "Are you sure?" Yes, approve it! -> "Good job!" OK.

One browser, one tab, sheets one after another. Stop ends it between sheets; a sheet never half-saved.
"""

import asyncio
import json
import os
import re
import threading
import time
import uuid
from datetime import date, datetime

import automation_store as AS
import itinerary_automation as IA
import itinerary_planner as IP
import loading_create as LC
import outlet_store as OS
import sequence_automation as SQ
import sequence_store as SS
import sfa_automation as SA
import sfa_config

LOCK_LANE = "outlets"          # lanes.py: itinerary reading, rep sheets and this share one lane
LIVE = SA.LiveState("itupdate")
_ACTIVE = {"loop": None, "browser": None, "thread": None}
SHOT_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "screenshots", "itinerary_update")
TYPE_LABELS = {"WD": "WORKING DAY", "H": "HOLIDAY", "PD": "POYA DAY"}
TEMPLATE_STEPS = ["login", "check", "template"]
PLAN_STEPS = ["login", "existing", "open", "days", "save", "approve"]
STEP_LABELS = {"login": "Log in", "check": "Check SFA", "template": "Month template", "existing": "Already in SFA?",
               "open": "Add itinerary", "days": "Days & routes", "save": "Save", "approve": "Approve"}
BASE = "https://lakmee.salespro.lk"


class StepError(Exception):
    def __init__(self, step, message):
        super().__init__(message)
        self.step, self.message = step, message


class Cancelled(Exception):
    pass


def settings():
    s = AS.get_automation_settings()
    return {"dry_run": s.get("ip_dry_run", "1") == "1", "approve": s.get("ip_approve", "1") == "1",
            "model": s.get("ip_model") or IP.DEFAULT_MODEL,
            "reader": s.get("ip_reader") if s.get("ip_reader") in IP.READERS else "claude",
            "gemini_model": s.get("ip_gemini_model", ""),
            "template_url": s.get("ip_template_url") or BASE + "/it/month-template",
            "template_create_url": s.get("ip_template_create_url") or BASE + "/it/month-template/create",
            "create_url": s.get("ip_create_url") or BASE + "/it/month-itinerary/create",
            "approval_url": s.get("ip_approval_url") or BASE + "/it/Itinerary/Approval/index",
            "view_url": s.get("ou_itinerary_url") or OS.DEFAULT_ITINERARY_URL,
            "timeout_ms": int(s.get("page_timeout_seconds") or 60) * 1000,
            "headless": s.get("headless", "1") == "1", "paused": s.get("paused") == "1",
            "auto": s.get("auto_itinerary_update", "1") == "1"}


# ---------------------------------------------------------------------------
# Page readers
# ---------------------------------------------------------------------------
_DAYS_JS = r"""
([token]) => {
  // Add SR Individual Itinerary calendar: each day cell has WD / H / PD buttons, the day number and (working
  // days) a route dropdown.
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const isType = e => /^(WD|H|PD)$/.test(norm(e.textContent));
  const leaves = root => [...root.querySelectorAll('*')].filter(e => !e.children.length && vis(e));
  const inPanel = e => !!e.closest('.p-dropdown-panel, .p-overlay, .ng-dropdown-panel, .cdk-overlay-pane');
  const filled = el => {
    const m = (getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []).map(Number);
    if (m.length < 3 || (m.length > 3 && m[3] === 0)) return false;
    return !(m[0] > 230 && m[1] > 230 && m[2] > 230);
  };
  const cells = new Map();
  for (const b of leaves(document.body).filter(e => isType(e) && !inPanel(e))) {
    let cell = b.parentElement, num = null;
    for (let up = 0; up < 6 && cell; up++, cell = cell.parentElement) {
      const ls = leaves(cell);
      const nums = ls.filter(e => /^\d{1,2}$/.test(norm(e.textContent)));
      if (nums.length > 1) { cell = null; break; }
      if (nums.length === 1 && ls.filter(isType).length >= 2) { num = nums[0]; break; }
    }
    if (!cell || !num || cells.has(cell)) continue;
    const day = parseInt(norm(num.textContent), 10);
    const types = {}, active = [];
    for (const t of leaves(cell).filter(isType)) {
      const k = norm(t.textContent), btn = t.closest('button, [role=button], .btn, a') || t;
      btn.setAttribute('data-chimera-t', `${token}-${day}-${k}`);
      types[k] = true;
      const cls = (btn.className && btn.className.baseVal !== undefined ? btn.className.baseVal : btn.className) || '';
      if (filled(btn) || /\b(active|selected|checked|btn-success)\b/.test(cls) || btn.getAttribute('aria-pressed') === 'true') active.push(k);
    }
    const dd = cell.querySelector('.p-dropdown, .ng-select, select');
    let kind = '', label = '';
    if (dd && vis(dd)) {
      dd.setAttribute('data-chimera-dd', `${token}-${day}`);
      kind = dd.tagName === 'SELECT' ? 'select' : dd.matches('.ng-select') ? 'ngselect' : 'dropdown';
      label = dd.tagName === 'SELECT' ? norm((dd.options[dd.selectedIndex] || {}).text)
            : norm((dd.querySelector('.p-dropdown-label, .ng-value-label, .ng-placeholder') || dd).innerText);
      label = label.replace(/\s*(?:…|\.{3})$/, '…');
    }
    cells.set(cell, {day, types: Object.keys(types), active: active.length === 1 ? active[0] : '', dd: kind, label});
  }
  return [...cells.values()].sort((a, b) => a.day - b.day);
}
"""

_TPL_DAYS_JS = r"""
([token]) => {
  // Add Month Template: a dropdown (WORKING DAY / HOLIDAY / POYA DAY) per day, next to the day number
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const leaves = root => [...root.querySelectorAll('*')].filter(e => !e.children.length && vis(e));
  const inPanel = e => !!e.closest('.p-dropdown-panel, .p-overlay, .ng-dropdown-panel, .cdk-overlay-pane');
  const dds = [...document.querySelectorAll('.p-dropdown, .ng-select, select')].filter(d => vis(d) && !inPanel(d));
  const out = [];
  for (const d of dds) {
    let cell = d.parentElement, num = null;
    for (let up = 0; up < 6 && cell; up++, cell = cell.parentElement) {
      if ([...cell.querySelectorAll('.p-dropdown, .ng-select, select')].filter(vis).length > 1) { cell = null; break; }
      if (leaves(cell).some(e => /^(year|month)\s*\*?$/i.test(norm(e.textContent)))) { cell = null; break; }
      const nums = leaves(cell).filter(e => /^\d{1,2}$/.test(norm(e.textContent)));
      if (nums.length === 1) { num = nums[0]; break; }
      if (nums.length > 1) { cell = null; break; }
    }
    if (!cell || !num) continue;
    const day = parseInt(norm(num.textContent), 10);
    d.setAttribute('data-chimera-tdd', `${token}-${day}`);
    const kind = d.tagName === 'SELECT' ? 'select' : d.matches('.ng-select') ? 'ngselect' : 'dropdown';
    const label = d.tagName === 'SELECT' ? norm((d.options[d.selectedIndex] || {}).text)
                : norm((d.querySelector('.p-dropdown-label, .ng-value-label, .ng-placeholder') || d).innerText);
    out.push({day, kind, label});
  }
  return out.sort((a, b) => a.day - b.day);
}
"""

_TABLE_JS = r"""
([token, want]) => {
  // A results table: [{cells: {header: text}, act: token}] — 'want' is a header that must be there
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  for (const t of [...document.querySelectorAll('table')].filter(vis)) {
    // headers: letters, digits, '-' and '#' only (sort arrows / icons dropped)
    const hs = [...t.querySelectorAll('thead th, thead td')].map(h => norm(norm(h.innerText).toUpperCase().replace(/[^A-Z0-9#\- ]/g, '')));
    if (!hs.some(h => h.includes(want))) continue;
    const rows = [];
    [...t.querySelectorAll('tbody tr')].forEach((r, k) => {
      const c = [...r.children]; if (c.length < 2) return;
      const cells = {}; hs.forEach((h, i) => { if (c[i]) cells[h] = norm(c[i].innerText); });
      const ap = [...r.querySelectorAll('button, a, .btn, [role=button]')].find(b => /^approve$/i.test(norm(b.innerText)));
      if (ap) ap.setAttribute('data-chimera-approve', `${token}-${k}`);
      rows.push({cells, approve: ap ? `${token}-${k}` : ''});
    });
    return {table: true, rows};
  }
  return {table: false, rows: [], empty: /no (data|records?|matching|itinerary)/i.test(document.body.innerText || '')};
}
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _check():
    if LIVE.cancelled():
        raise Cancelled()


async def _shot(page, name):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        p = os.path.join(SHOT_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9]+', '_', name)[:70]}.png")
        await page.screenshot(path=p, full_page=True)
        return p
    except Exception:
        return ""


async def _open(page, cfg, url, timeout_ms, field, step):
    await SA.goto(page, url, timeout_ms)
    await SA._settle(page)
    if await SA._ensure_logged_in(page, cfg, timeout_ms):
        LIVE.log("The SFA session had expired — logged in again.")
        await SA.goto(page, url, timeout_ms)
        await SA._settle(page)
    deadline = time.time() + timeout_ms / 1000
    while (await SA._find_field(page, field))[0] is None:
        if time.time() > deadline:
            raise StepError(step, f"{url} opened but its '{field}' field never appeared — check the page address in "
                                  "Itinerary Update › Settings.")
        _check()
        await page.wait_for_timeout(400)


async def _fill(page, label, value, kind="dropdown", step="open"):
    try:
        if kind == "text":
            ctrl, _k = await SA._find_field(page, label)
            if ctrl is not None and (await ctrl.input_value()).strip() == str(value):
                return
        await SA.fill_filter(page, {"label": label, "type": kind, "value": value}, date.today().isoformat())
        if kind == "text":           # leave the box like a person would: the page reacts to the new value now, not
            ctrl, _k = await SA._find_field(page, label)       # on the next click (which it would swallow)
            if ctrl is not None:
                await ctrl.evaluate("e => { e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }")
    except SA.StepError as e:
        raise StepError(step, e.message)
    await page.wait_for_timeout(300)


async def _press(page, text, step):
    btn, _l, seen = await SA._find_button(page, text, 10000)
    if btn is None:
        raise StepError(step, f"No {text} button on the page. Buttons seen: " + ("; ".join(seen[:12]) or "none"))
    await btn.click()


async def _answer(page, timeout_s, yes_words, step):
    """After SAVE / APPROVE: answers SFA's question with Yes and waits for its "Good job!". -> its message."""
    deadline, asked = time.time() + timeout_s, 0
    while time.time() < deadline:
        await page.wait_for_timeout(600)
        dlg = await LC._dialog(page)
        if not dlg:
            if asked:
                for w in yes_words:                     # the question box isn't recognised as a pop-up: by text
                    try:
                        loc = page.get_by_text(re.compile(rf"^\s*{re.escape(w)}\s*$", re.I)).last
                        if await loc.count() and await loc.is_visible():
                            await loc.click(timeout=2000)
                            break
                    except Exception:
                        continue
            continue
        txt = f"{dlg.get('title', '')} {dlg.get('text', '')}".strip()
        low = txt.lower()
        if re.search(r"good job|success|added|approved|saved|created", low) and not LC._is_error(dlg):
            await LC._dismiss(page, ("ok", "close"))
            return txt
        if re.search(r"are you sure|confirm|do you want", low) and not LC._is_error(dlg):
            if asked < 3:
                clicked = await LC._dismiss(page, tuple(w.lower() for w in yes_words))
                LIVE.log(f"SFA asked: '{txt}' — answered {clicked or 'Yes'}.")
                asked += 1
                await page.wait_for_timeout(1200)
            continue
        await LC._dismiss(page)
        raise StepError(step, f"SFA said: {txt}")
    raise StepError(step, "SFA didn't confirm within " + str(int(timeout_s)) + " s — check SFA before running it again.")


async def _pick_in(page, ctrl, kind, value):
    """Picks a value in a dropdown control (PrimeNG / ng-select / native). -> True if it now shows it."""
    if kind == "select":
        opts = await ctrl.evaluate("e => [...e.options].map(o => o.text.trim())")
        hit = next((o for o in opts if SS.squash(o) == SS.squash(value)), None)
        if not hit:
            return False
        await ctrl.select_option(label=hit)
        return True
    await SA._open_panel(page, ctrl, kind)
    words = value.split()
    await SA._type_in_panel_filter(page, ctrl, words[0] if words else value)
    ok, _opts, _sel = await SA._pick(page, value, exact_only=True)
    if not ok:
        token = uuid.uuid4().hex[:10]
        res = await page.evaluate(SQ._SQUASH_PICK_JS, [value, token])
        if res.get("found"):
            await page.locator(f"[data-chimera-opt='{token}']").first.click()
            ok = True
    if not ok:
        await SA._close_panel(page)
        return False
    await page.wait_for_timeout(250)
    if await page.locator(SA.PANEL_SEL).filter(has=page.locator(SA.OPTION_SEL)).count():
        await SA._close_panel(page)
    return True


def _shows(label, value):
    a, b = SS.squash(label).rstrip("…."), SS.squash(value)
    return bool(a) and (a == b or (label.endswith("…") and b.startswith(a)) or b in a)


# ---------------------------------------------------------------------------
# Month template
# ---------------------------------------------------------------------------
async def template_exists(page, cfg, st, year, month):
    await _open(page, cfg, st["template_url"], st["timeout_ms"], "Month", "check")
    await _fill(page, "Year", str(year), "text", "check")
    await _fill(page, "Month", OS.MONTHS[month - 1], "dropdown", "check")
    await _press(page, "SEARCH", "check")
    deadline = time.time() + max(20, st["timeout_ms"] / 1000)
    res = None
    while time.time() < deadline:
        await page.wait_for_timeout(700)
        res = await page.evaluate(_TABLE_JS, [uuid.uuid4().hex[:8], "MONTH"])
        if res["table"] or res.get("empty"):
            break
        _check()
    for r in (res or {}).get("rows", []):
        c = r["cells"]
        if str(c.get("YEAR", "")).strip() == str(year) and OS.parse_month_value(c.get("MONTH", "")) == month:
            return True
    return False


async def create_template(page, cfg, st, year, month, days, dry_run):
    await _open(page, cfg, st["template_create_url"], st["timeout_ms"], "Month", "template")
    await _fill(page, "Year", str(year), "text", "template")
    await _fill(page, "Month", OS.MONTHS[month - 1], "dropdown", "template")
    want = len(days)
    deadline, cells = time.time() + max(20, st["timeout_ms"] / 1000), []
    while time.time() < deadline:
        await page.wait_for_timeout(600)
        cells = await page.evaluate(_TPL_DAYS_JS, ["x"])
        if len(cells) >= want:
            break
        _check()
    if len(cells) < want:
        raise StepError("template", f"The month template page showed {len(cells)} of {want} days after choosing "
                                    f"{OS.MONTHS[month - 1].title()} {year} — its layout may have changed (send a screenshot).")
    changed = 0
    for d in range(1, want + 1):
        _check()
        label = TYPE_LABELS[days[d]]
        token = uuid.uuid4().hex[:8]
        cur = {c["day"]: c for c in await page.evaluate(_TPL_DAYS_JS, [token])}.get(d)
        if not cur:
            raise StepError("template", f"Day {d} wasn't found on the month template page.")
        if SS.squash(cur["label"]) == SS.squash(label):
            continue
        ctrl = page.locator(f"[data-chimera-tdd='{token}-{d}']").first
        if not await _pick_in(page, ctrl, cur["kind"], label):
            raise StepError("template", f"Couldn't choose {label} for day {d} on the month template page.")
        changed += 1
    LIVE.log(f"Month template {OS.MONTHS[month - 1].title()} {year}: {sum(1 for t in days.values() if t == 'WD')} "
             f"working, {sum(1 for t in days.values() if t == 'H')} holiday, "
             f"{sum(1 for t in days.values() if t == 'PD')} poya ({changed} changed from SFA's default).")
    shot = await _shot(page, f"template_{year}_{month:02d}")
    if dry_run:
        LIVE.log("Dry run — the month template was filled in but not saved." + (f" Screenshot: {shot}" if shot else ""),
                 level="warn")
        return "dry_run"
    await _press(page, "SAVE", "template")
    msg = await _answer(page, max(25, st["timeout_ms"] / 1000), ("Yes", "OK", "Confirm"), "template")
    LIVE.log(f"SFA: {msg}")
    return "created"


# ---------------------------------------------------------------------------
# One planner sheet
# ---------------------------------------------------------------------------
class _Sub:
    """Lets the itinerary reader (itinerary_automation) report into this run's progress."""

    def __init__(self, idx):
        self.idx = idx

    def step(self, _i, step, state):
        if step == "open" and state == "active":
            LIVE.step(self.idx, "existing", "active")

    def log(self, msg, lane=None, level="info"):
        LIVE.log(msg, lane=lane, level=level)

    def cancelled(self):
        return LIVE.cancelled()

    async def checkpoint(self):
        return await LIVE.checkpoint()


def compare_existing(plan, sfa_days):
    """SFA's existing month vs the planner: (kept, fillable) — kept = days SFA has a route on that the planner
    doesn't (or differs on); fillable = SFA working days with no route that the planner has a route for."""
    kept, fillable = [], []
    for d in plan["days"]:
        key = f"{plan['year']:04d}-{plan['month']:02d}-{d['day']:02d}"
        badge, route = sfa_days.get(key, ("", ""))
        has = bool(route) and route.strip() not in ("-", "–", "—")
        if has and SS.squash(route) != SS.squash(d["route"]):
            kept.append({"day": d["day"], "sfa": route, "planner": d["route"] or ""})
        if not has and not badge.upper().startswith("H") and d["day_type"] == "WD" and d["route"]:
            fillable.append({"day": d["day"], "route": d["route"]})
    return kept, fillable


async def check_existing(context, cfg, st, plan, idx):
    status, days, info = await IA._read_month(context, cfg, st["view_url"], plan["territory"], plan["year"],
                                              plan["month"], idx, {"timeout_ms": st["timeout_ms"]}, live=_Sub(idx))
    if status == "ok":
        OS.save_month(plan["territory"], f"{plan['year']:04d}-{plan['month']:02d}", "ok", days,
                      info.get("rep", ""), info.get("distributor", ""), info.get("sfa_url", ""))
    return status, days, info


async def fill_itinerary(page, cfg, st, plan, idx):
    LIVE.step(idx, "open", "active")
    await _open(page, cfg, st["create_url"], st["timeout_ms"], "Distributor", "open")
    await _fill(page, "Distributor", plan["distributor"])
    rep = plan["rep"]
    opts, until = [], time.time() + 12           # SFA loads the reps after the distributor
    while True:
        opts = await LC._dropdown_options(page, "Sales Rep") or []
        if opts or time.time() > until:
            break
        await page.wait_for_timeout(700)
    if not rep:
        if len(opts) != 1:
            raise StepError("open", f"SFA offers {len(opts)} sales reps for {plan['distributor']} "
                                    f"({', '.join(opts[:6]) or 'none'}) — enter the rep on the sheet's review screen.")
        rep = opts[0]
    elif opts and not any(SS.squash(o) == SS.squash(rep) for o in opts):
        raise StepError("open", f"'{rep}' isn't a sales rep of {plan['distributor']} in SFA (it offers "
                                f"{', '.join(opts[:6]) or 'none'}). Fix the rep on the review screen.")
    await _fill(page, "Sales Rep", next((o for o in opts if SS.squash(o) == SS.squash(rep)), rep))
    await _fill(page, "Year", str(plan["year"]), "text")
    await _fill(page, "Month", OS.MONTHS[plan["month"] - 1])
    LIVE.log(f"{plan['distributor']} · {rep} · {plan['month_name']} {plan['year']}", lane=plan["territory"])
    want = len(plan["days"])
    cells, deadline = [], time.time() + max(25, st["timeout_ms"] / 1000)
    while time.time() < deadline:
        await page.wait_for_timeout(700)
        dlg = await LC._dialog(page)
        if dlg and LC._is_error(dlg):
            await LC._dismiss(page)
            raise StepError("open", f"SFA said: {dlg.get('title', '')} {dlg.get('text', '')}".strip())
        cells = await page.evaluate(_DAYS_JS, ["x"])
        if len(cells) >= want:
            break
        _check()
    if len(cells) < want:
        raise StepError("open", f"The itinerary calendar showed {len(cells)} of {want} days for {plan['month_name']} "
                                f"{plan['year']}. If SFA has no month template for that month yet, it has to be "
                                "created first (a dry run doesn't save it).")
    LIVE.step(idx, "open", "done")
    LIVE.step(idx, "days", "active")
    problems = []
    for d in plan["days"]:
        if await LIVE.checkpoint():
            raise Cancelled()
        day, want_t = d["day"], d["day_type"]
        token = uuid.uuid4().hex[:8]
        cur = {c["day"]: c for c in await page.evaluate(_DAYS_JS, [token])}.get(day)
        if not cur:
            problems.append(f"day {day} not found on the page")
            continue
        if cur["active"] != want_t:
            if want_t not in cur["types"]:
                problems.append(f"day {day}: no {want_t} button")
                continue
            await page.locator(f"[data-chimera-t='{token}-{day}-{want_t}']").first.click()
            await page.wait_for_timeout(350)
            token = uuid.uuid4().hex[:8]
            cur = {c["day"]: c for c in await page.evaluate(_DAYS_JS, [token])}.get(day) or cur
        if want_t != "WD" or not d["route"]:
            continue
        if not cur["dd"]:
            problems.append(f"day {day}: no route box")
            continue
        if _shows(cur["label"], d["route"]):
            continue
        ctrl = page.locator(f"[data-chimera-dd='{token}-{day}']").first
        if not await _pick_in(page, ctrl, cur["dd"], d["route"]):
            problems.append(f"day {day}: SFA doesn't offer the route '{d['route']}' for this rep")
            continue
        after = {c["day"]: c for c in await page.evaluate(_DAYS_JS, [uuid.uuid4().hex[:8]])}.get(day) or {}
        if not _shows(after.get("label", ""), d["route"]):
            problems.append(f"day {day}: picked '{d['route']}' but the box shows '{after.get('label', '')}'")
    if problems:
        shot = await _shot(page, f"itinerary_{plan['territory']}_problems")
        raise StepError("days", "Not saved — " + "; ".join(problems[:8]) + ("…" if len(problems) > 8 else "")
                        + (f". Screenshot: {shot}" if shot else "."))
    s = IP.summarize(plan)
    LIVE.log(f"Filled {s['days']} days: {s['routes']} with routes, {s['holidays']} holiday, {s['poya']} poya"
             + (f", {s['no_route']} working day(s) without a route" if s["no_route"] else "") + ".", lane=plan["territory"])
    LIVE.step(idx, "days", "done")
    return rep


async def save_itinerary(page, st, plan, idx, dry_run):
    LIVE.step(idx, "save", "active")
    shot = await _shot(page, f"itinerary_{plan['territory']}_{plan['year']}_{plan['month']:02d}")
    if dry_run:
        LIVE.log("Dry run — everything is filled in but SAVE wasn't pressed." + (f" Screenshot: {shot}" if shot else ""),
                 lane=plan["territory"], level="warn")
        LIVE.step(idx, "save", "skipped")
        return False
    await _press(page, "SAVE", "save")
    msg = await _answer(page, max(30, st["timeout_ms"] / 1000), ("Yes", "OK", "Confirm"), "save")
    LIVE.log(f"SFA: {msg}", lane=plan["territory"])
    LIVE.step(idx, "save", "done")
    return True


async def approve_in_sfa(page, cfg, st, plan, rep, idx):
    LIVE.step(idx, "approve", "active")
    await _open(page, cfg, st["approval_url"], st["timeout_ms"], "Status", "approve")
    await _fill(page, "Year", str(plan["year"]), "text", "approve")
    await _fill(page, "Month", OS.MONTHS[plan["month"] - 1], "dropdown", "approve")
    for label, value in (("Distributor", plan["distributor"]), ("Sales Rep", rep)):
        try:
            await _fill(page, label, value, "dropdown", "approve")
        except StepError as e:
            LIVE.log(f"Itinerary Approval: {e.message} — searching without it.", lane=plan["territory"], level="warn")
    await _fill(page, "Status", "PENDING", "dropdown", "approve")
    await _press(page, "SEARCH", "approve")
    deadline, res = time.time() + max(20, st["timeout_ms"] / 1000), None
    token = uuid.uuid4().hex[:8]
    while time.time() < deadline:
        await page.wait_for_timeout(700)
        res = await page.evaluate(_TABLE_JS, [token, "SALES REPRESENTATIVE"])
        if res["table"]:
            break
        _check()
    ym = f"{plan['year']} - {plan['month']}"
    rows = [r for r in (res or {}).get("rows", []) if r["approve"]
            and SS.squash(r["cells"].get("SALES REPRESENTATIVE", "")) == SS.squash(rep)
            and SS.squash(r["cells"].get("YEAR - MONTH", ym)) == SS.squash(ym)]
    if len(rows) != 1:
        raise StepError("approve", f"Itinerary Approval listed {len(rows)} pending itineraries for {rep} "
                                   f"({plan['month_name']} {plan['year']}) — approve it in SFA yourself.")
    await page.locator(f"[data-chimera-approve='{rows[0]['approve']}']").first.click()
    msg = await _answer(page, max(25, st["timeout_ms"] / 1000), ("Yes, approve it!", "Yes", "OK"), "approve")
    LIVE.log(f"SFA: {msg}", lane=plan["territory"])
    LIVE.step(idx, "approve", "done")


# ---------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------
def _lane(name, steps):
    return {"name": name, "status": "queued", "message": "", "steps": {s: "pending" for s in steps}, "elapsed": 0,
            "started": None}


async def _with_browser(cfg, st, body):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await SA._launch(p, cfg.get("browser", "chrome"), st["headless"])
        _ACTIVE.update(loop=asyncio.get_running_loop(), browser=browser)
        try:
            ctx = await browser.new_context(viewport={"width": 1500, "height": 950})
            page = await ctx.new_page()
            LIVE.set(phase="logging_in")
            try:
                _ok, msg = await SA._login(page, cfg, st["timeout_ms"])
            except Exception as e:
                raise StepError("login", e.message if isinstance(e, SA.StepError) else
                                f"Couldn't reach SFA: {str(e).splitlines()[0]}")
            LIVE.log(msg)
            for i in range(len(LIVE.snapshot()["lanes"])):
                LIVE.step(i, "login", "done")
            LIVE.set(phase="running")
            return await body(ctx, page)
        finally:
            _ACTIVE.update(loop=None, browser=None)
            try:
                await browser.close()
            except Exception:
                pass


def _months(plans):
    return sorted({(p["year"], p["month"]) for p in plans})


def run(plan_ids=None, trigger="manual", headless=None, dry_run=None):
    st = settings()
    if headless is not None:
        st["headless"] = headless
    dry = st["dry_run"] if dry_run is None else bool(dry_run)
    plans = [IP.get_plan(p["id"]) for p in IP.list_plans() if p["status"] == "approved"
             and (not plan_ids or p["id"] in plan_ids)]
    if not plans:
        msg = "No approved planner sheet is waiting to go to SFA."
        LIVE.reset(kind="update", trigger=trigger)
        LIVE.set(active=False, phase="done", result={"ok": True, "status": "nothing", "message": msg})
        return {"ok": True, "status": "nothing", "message": msg}
    if not AS.acquire_lock(lane=LOCK_LANE, owner=f"itinerary update ({datetime.now():%H:%M})"):
        holder = AS.lock_holder(LOCK_LANE) or {}
        msg = f"Another SFA run is already in progress ({holder.get('owner', 'unknown')})."
        LIVE.reset(kind="update", trigger=trigger)
        LIVE.set(active=False, phase="done", result={"ok": False, "status": "busy", "message": msg})
        return {"ok": False, "status": "busy", "message": msg}
    months = _months(plans)
    lanes = [_lane(f"Month template · {OS.MONTHS[m - 1].title()} {y}", TEMPLATE_STEPS) for y, m in months] + \
            [_lane(f"{p['territory']} · {p['month_name']} {p['year']}", PLAN_STEPS) for p in plans]
    LIVE.reset(kind="update", trigger=trigger, dry_run=dry, lanes=lanes)
    rid = IP.start_run(trigger, dry)
    LIVE.set(run_id=rid)
    for p in plans:
        IP.set_status(p["id"], "running", "Being entered in SFA…", run_id=rid)
    cfg = sfa_config.load_config()
    totals = {"saved": 0, "dry": 0, "exists": 0, "failed": 0}
    LIVE.log(("DRY RUN — everything is filled in, nothing is saved in SFA. " if dry else "")
             + f"{len(plans)} planner sheet(s) for " + ", ".join(f"{OS.MONTHS[m - 1].title()} {y}" for y, m in months) + ".")

    async def body(ctx, page):
        tpl_state = {}
        for i, (y, m) in enumerate(months):
            if await LIVE.checkpoint():
                raise Cancelled()
            LIVE.lane(i, status="running", started=time.time())
            LIVE.step(i, "check", "active")
            try:
                if await template_exists(page, cfg, st, y, m):
                    LIVE.step(i, "check", "done")
                    LIVE.step(i, "template", "skipped")
                    LIVE.lane(i, status="done", message="Already in SFA — left as it is.")
                    IP.set_template_state(y, m, "exists")
                    tpl_state[(y, m)] = "exists"
                    continue
                LIVE.step(i, "check", "done")
                LIVE.step(i, "template", "active")
                tpl = IP.get_template(y, m)
                state = await create_template(page, cfg, st, y, m, tpl["days"], dry)
                IP.set_template_state(y, m, state)
                tpl_state[(y, m)] = state
                LIVE.step(i, "template", "done" if state == "created" else "skipped")
                LIVE.lane(i, status="done", message="Created in SFA." if state == "created"
                          else "Dry run — filled in, not saved.")
            except StepError as e:
                LIVE.step(i, e.step, "failed")
                LIVE.lane(i, status="failed", message=e.message)
                LIVE.log(f"Month template {OS.MONTHS[m - 1].title()} {y}: {e.message}", level="error")
                tpl_state[(y, m)] = "failed"
        for k, plan in enumerate(plans):
            idx = len(months) + k
            if await LIVE.checkpoint():
                raise Cancelled()
            LIVE.lane(idx, status="running", started=time.time())
            name = plan["territory"]
            if tpl_state.get((plan["year"], plan["month"])) == "failed":
                msg = "The month template couldn't be made in SFA, so the itinerary can't be added yet."
                LIVE.lane(idx, status="failed", message=msg)
                IP.set_status(plan["id"], "failed", msg)
                totals["failed"] += 1
                continue
            try:
                LIVE.step(idx, "existing", "active")
                status, sfa_days, info = await check_existing(ctx, cfg, st, plan, idx)
                LIVE.step(idx, "existing", "done")
                if status == "ok":
                    kept, fillable = compare_existing(plan, sfa_days)
                    msg = (f"SFA already has {plan['month_name']} {plan['year']} for {name}"
                           + (f" ({info.get('rep')})" if info.get("rep") else "") + " — not added again. "
                           + (f"{len(kept)} day(s) have SFA routes the planner doesn't (kept as they are). " if kept else "")
                           + (f"{len(fillable)} empty day(s) the planner has routes for: day "
                              + ", ".join(str(x["day"]) for x in fillable[:12]) + ". Filling an existing itinerary "
                              "needs its edit page — send a screenshot of it (the pencil) and Chimera can do it."
                              if fillable else "Nothing is missing from it."))
                    for s in ("open", "days", "save", "approve"):
                        LIVE.step(idx, s, "skipped")
                    LIVE.lane(idx, status="done", message=msg)
                    LIVE.log(msg, lane=name, level="warn")
                    IP.set_status(plan["id"], "exists", msg, sfa_extra=kept, done_at=IP._now())
                    totals["exists"] += 1
                    continue
                rep = await fill_itinerary(page, cfg, st, plan, idx)
                saved = await save_itinerary(page, st, plan, idx, dry)
                if not saved:
                    LIVE.step(idx, "approve", "skipped")
                    LIVE.lane(idx, status="done", message="Dry run — filled in, not saved.")
                    IP.set_status(plan["id"], "dry_run", "Dry run done — everything was filled in, nothing saved. "
                                  "Switch off Dry run and run it again to save.", rep=rep)
                    totals["dry"] += 1
                    continue
                approved = False
                if st["approve"]:
                    try:
                        await approve_in_sfa(page, cfg, st, plan, rep, idx)
                        approved = True
                    except StepError as e:
                        LIVE.step(idx, "approve", "failed")
                        LIVE.log(f"Saved, but not approved: {e.message}", lane=name, level="warn")
                else:
                    LIVE.step(idx, "approve", "skipped")
                msg = "Added in SFA" + (" and approved." if approved else
                                        " — approve it in SFA (Itinerary Approval)." )
                LIVE.lane(idx, status="done", message=msg)
                IP.set_status(plan["id"], "saved", msg, rep=rep, sfa_approved=1 if approved else 0, done_at=IP._now())
                totals["saved"] += 1
            except StepError as e:
                LIVE.step(idx, e.step, "failed")
                LIVE.lane(idx, status="failed", message=e.message)
                LIVE.log(e.message, lane=name, level="error")
                IP.set_status(plan["id"], "failed", e.message)
                totals["failed"] += 1
            except IA.StepError as e:
                msg = f"Couldn't check whether SFA already has this itinerary: {e.message}"
                LIVE.step(idx, "existing", "failed")
                LIVE.lane(idx, status="failed", message=msg)
                IP.set_status(plan["id"], "failed", msg)
                totals["failed"] += 1
            except (Cancelled, IA.Cancelled):
                raise Cancelled()
        return totals

    try:
        asyncio.run(_with_browser(cfg, st, body))
        parts = [f"{totals['saved']} added in SFA" if totals["saved"] else "",
                 f"{totals['dry']} filled in (dry run)" if totals["dry"] else "",
                 f"{totals['exists']} already in SFA" if totals["exists"] else "",
                 f"{totals['failed']} failed" if totals["failed"] else ""]
        msg = ", ".join(x for x in parts if x) + "."
        status = "done" if not totals["failed"] else ("partial" if sum(totals.values()) > totals["failed"] else "failed")
        return _finish(rid, status, msg)
    except StepError as e:
        _back_to_approved(plans, e.message)
        return _finish(rid, "failed", e.message)
    except Cancelled:
        _back_to_approved(plans, "Stopped before it was entered.")
        return _finish(rid, "cancelled", "Stopped by you.")
    except Exception as e:
        if LIVE.cancelled():
            _back_to_approved(plans, "Stopped before it was entered.")
            return _finish(rid, "cancelled", "Stopped by you.")
        _back_to_approved(plans, f"Unexpected error: {type(e).__name__}: {e}")
        return _finish(rid, "failed", f"Unexpected error: {type(e).__name__}: {e}")


def _back_to_approved(plans, why):
    for p in plans:
        cur = IP.get_plan(p["id"], days=False)
        if cur and cur["status"] == "running":
            IP.set_status(p["id"], "approved", why)


def _finish(rid, status, msg):
    ok = status in ("done", "nothing")
    LIVE.log(msg, level="info" if ok else "error")
    IP.finish_run(rid, status, msg, log_text())
    AS.release_lock(lane=LOCK_LANE)
    res = {"ok": ok, "status": status, "message": msg, "run_id": rid}
    LIVE.set(active=False, phase="done", result=res)
    return res


def start_background(**kw):
    import lanes
    busy = lanes.busy_message("outlets")
    if busy:
        return {"ok": False, "message": busy}
    ids = kw.get("plan_ids")
    if not [p for p in IP.list_plans() if p["status"] == "approved" and (not ids or p["id"] in ids)]:
        return {"ok": False, "message": "No approved planner sheet is waiting — check a sheet and press Approve first."}
    LIVE.reset(kind="update", trigger=kw.get("trigger", "manual"))

    def guarded():
        try:
            res = run(**kw)
        except Exception as e:
            res = {"ok": False, "status": "failed", "message": f"Unexpected error: {type(e).__name__}: {e}"}
            holder = AS.lock_holder(LOCK_LANE) or {}
            if str(holder.get("owner", "")).startswith("itinerary update"):
                AS.release_lock(lane=LOCK_LANE)
        if LIVE.snapshot().get("active"):
            LIVE.set(active=False, phase="done", result=res if isinstance(res, dict) else
                     {"ok": False, "status": "failed", "message": "The run ended without a result."})

    t = threading.Thread(target=guarded, daemon=True, name="chimera-itinerary-update")
    _ACTIVE["thread"] = t
    t.start()
    return {"ok": True, "message": "Started."}


def force_stop(timeout=10):
    was = bool(LIVE.snapshot().get("active")) or _ACTIVE["browser"] is not None
    if was:
        LIVE.cancel()
        LIVE.log("Stopped immediately by the user.", level="warn")
    loop, browser = _ACTIVE["loop"], _ACTIVE["browser"]
    if loop and browser:
        try:
            asyncio.run_coroutine_threadsafe(browser.close(), loop).result(timeout)
        except Exception:
            pass
    t = _ACTIVE.get("thread")
    if LIVE.snapshot().get("active") and (t is None or not t.is_alive()):
        LIVE.set(active=False, phase="done", result={"ok": False, "status": "cancelled", "message": "Stopped by you."})
    return was


def log_text(s=None):
    s = s or LIVE.snapshot()
    out = [f"Chimera Itinerary Update #{s.get('run_id') or '-'} · {s.get('trigger', '')}"
           + (" · DRY RUN" if s.get("dry_run") else ""), f"Started {s.get('started_at', '')}", ""]
    for ln in s.get("lanes", []):
        steps = ", ".join(f"{STEP_LABELS.get(k, k)}: {v}" for k, v in (ln.get("steps") or {}).items())
        out.append(f"[{ln.get('status')}] {ln.get('name')} — {ln.get('message', '')}  ({steps})")
    out.append("")
    for x in s.get("log", []):
        out.append(f"{x['t']} {('[' + x['lane'] + '] ') if x.get('lane') else ''}{x['level'].upper()}: {x['msg']}")
    if s.get("result"):
        out.append("")
        out.append(f"Result: {s['result'].get('status')} — {s['result'].get('message')}")
    return "\n".join(out)
