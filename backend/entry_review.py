"""
entry_review.py — "Review SFA entries before building" (Settings › Report Rules).

Before Early Bills, SKU, Pivot and Hourly are built, every downloaded entry can be shown with a tick box, so
system faults (test bills, zero amounts, a wrong huge amount, bills at night…) can be left out.

* Nothing is deleted: SFA and Chimera's data stay as they are. Left-out entries are listed per day in
  report_exclusions and the report builders (daily_reports.py) skip them.
* What you leave out is remembered for the rest of that day — later runs leave it out too ("Left out earlier
  today", still unticked, can be ticked back). The next day starts clean.
* Leaving out a bill also leaves out its SKU lines (same bill number), so all reports agree.

Setting `entry_review`:  off | always | unusual (only when Chimera flags something new) | first (first run a day)

Automatic runs (sfa_automation) ask through a request (entry_review_requests) and wait; a scheduled run that
isn't answered in 30 minutes builds with everything that isn't already left out (and says so).
"""
import statistics
import time
from collections import defaultdict
from datetime import datetime

import db

MODES = ("off", "always", "unusual", "first")
WAIT_SCHEDULED_S = 30 * 60
WAIT_MANUAL_S = 2 * 60 * 60
KIND_DATASETS = {"early": ("invoices", "sales_orders"), "pivot": ("invoices", "sales_orders"),
                 "hourly": ("invoices", "sales_orders", "unproductive"), "sku": ("sku_van", "sku_pre")}
DATASET_TABS = [("invoices", "Invoices"), ("sales_orders", "Sales Orders"), ("sku_van", "SKU Sales — Van"),
                ("sku_pre", "SKU Sales — Pre Sales"), ("unproductive", "Unproductive visits")]


def init_schema():
    conn = db.get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS report_exclusions (
            day     TEXT NOT NULL,
            kind    TEXT NOT NULL,         -- bill | sku | unp
            key     TEXT NOT NULL,         -- bill no | bill no|product | unproductive no
            out     INTEGER NOT NULL,      -- 1 = left out of the day's reports, 0 = looked at and kept
            reason  TEXT NOT NULL DEFAULT '',
            at      TEXT NOT NULL,
            PRIMARY KEY (day, kind, key)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entry_review_requests (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            day         TEXT NOT NULL,
            kinds       TEXT NOT NULL,
            trigger     TEXT NOT NULL DEFAULT '',
            state       TEXT NOT NULL DEFAULT 'waiting',   -- waiting | done | timeout | cancelled
            created_at  TEXT NOT NULL,
            decided_at  TEXT,
            message     TEXT NOT NULL DEFAULT ''
        )""")
    conn.commit()
    conn.close()


def _now():
    return datetime.now().isoformat(timespec="seconds")


def mode():
    import sfa_store
    m = sfa_store.get_settings().get("entry_review", "off")
    return m if m in MODES else "off"


# ---------------------------------------------------------------------------
# What's left out (used by the report builders)
# ---------------------------------------------------------------------------
def excluded(day):
    """{'bill': {...}, 'sku': {...}, 'unp': {...}} left out of `day`'s reports."""
    out = {"bill": set(), "sku": set(), "unp": set()}
    try:
        conn = db.get_connection()
        rows = conn.execute("SELECT kind, key FROM report_exclusions WHERE day=? AND out=1", (day,)).fetchall()
        conn.close()
    except Exception:            # table not made yet (old database): nothing is left out
        return out
    for k, key in rows:
        out.setdefault(k, set()).add(key)
    return out


def return_note_pairs(day):
    """{whole-return invoice: its return note's number in the SKU export}. SFA lists the return separately (a
    negative 'bill'); it's matched by territory + outlet + the same value (negative). Unmatched ones are left out."""
    import sfa_exports as X
    conn = db.get_connection()
    whole = conn.execute("SELECT bill_no, so_number FROM sfa_bills WHERE bill_date=? AND kind='INV' AND status=?",
                         (day, X.WHOLE_RETURN)).fetchall()
    sku = conn.execute("SELECT bill_no, territory, outlet, outlet_code, value FROM sfa_sku_lines WHERE line_date=?",
                       (day,)).fetchall()
    conn.close()
    if not whole:
        return {}
    per = defaultdict(lambda: {"value": 0.0, "terr": "", "outlet": ""})
    for no, terr, outlet, ocode, value in sku:
        b = per[no]
        b["value"] += value or 0
        b["terr"], b["outlet"] = terr or "", (outlet or ocode or "")
    notes = {no: b for no, b in per.items() if b["value"] < 0}
    used, pairs = set(), {}
    for inv, so in whole:
        sale_no = inv if inv in per else (so if so in per else None)
        if not sale_no:
            continue
        sale = per[sale_no]
        for rn, b in notes.items():
            if rn in used or rn == sale_no:
                continue
            if b["terr"] == sale["terr"] and b["outlet"] == sale["outlet"] and abs(b["value"] + sale["value"]) < 0.5:
                pairs[inv] = rn
                used.add(rn)
                break
    return pairs


def sku_key(bill_no, product_code, product):
    return f"{bill_no}|{product_code or product or ''}"


# ---------------------------------------------------------------------------
# The entries, with what looks unusual
# ---------------------------------------------------------------------------
def _is_test(*vals):
    return any("test" in (v or "").lower() for v in vals)


def entries(day, kinds):
    """Rows for the review window, one list per downloaded file the chosen reports use."""
    want = []
    for k in kinds:
        for d in KIND_DATASETS.get(k, ()):
            if d not in want:
                want.append(d)
    ex = excluded(day)
    conn = db.get_connection()
    bills = conn.execute("SELECT bill_no, dataset, kind, territory, rep, customer, outlet_code, amount, created_time, "
                         "minutes, status FROM sfa_bills WHERE bill_date=? AND dataset IN ('invoices','sales_orders')",
                         (day,)).fetchall()
    sku = conn.execute("SELECT dataset, territory, rep, outlet, bill_no, product_code, product, units, value "
                       "FROM sfa_sku_lines WHERE line_date=?", (day,)).fetchall()
    unp = conn.execute("SELECT unproductive_no, territory, rep, customer, reason, visit_time FROM sfa_unproductive "
                       "WHERE visit_date=? AND dataset='unproductive'", (day,)).fetchall()
    conn.close()

    # usual bill size per territory, to spot a wrong huge amount
    per_terr = defaultdict(list)
    for b in bills:
        if (b[7] or 0) > 0:
            per_terr[b[3] or ""].append(b[7])
    med = {t: statistics.median(v) for t, v in per_terr.items() if len(v) >= 4}

    import sfa_exports as X
    whole = {b[0] for b in bills if b[2] == "INV" and (b[10] or "") == X.WHOLE_RETURN}
    pairs = return_note_pairs(day)
    paired_rn = {rn: inv for inv, rn in pairs.items()}

    def bill_flags(b):
        bill_no, _ds, _k, terr, rep, cust, _oc, amount, ctime, minutes, _st = b
        why = []
        if bill_no in whole:
            return ""                    # handled automatically (see the note on the row)
        if amount is None or amount <= 0:
            why.append("Zero or negative amount")
        m = med.get(terr or "")
        if m and amount and amount > max(10 * m, 100000):
            why.append(f"Amount far above this territory's usual (≈ {amount / m:.0f}× its median)")
        if minutes is not None and (minutes < 5 * 60 or minutes >= 22 * 60):
            why.append(f"Created at {ctime} — outside working hours")
        if _is_test(terr, rep, cust):
            why.append("Test territory / rep / outlet")
        if not (terr or "").strip():
            why.append("No territory")
        return "; ".join(why)

    flagged_bills = {}
    out = {}
    if {"invoices", "sales_orders"} & set(want):
        for b in bills:
            if b[1] not in want:
                continue
            why = bill_flags(b)
            if why:
                flagged_bills[b[0]] = why
            out.setdefault(b[1], []).append({
                "kind": "bill", "key": b[0], "no": b[0], "territory": b[3] or "", "rep": b[4] or "",
                "outlet": b[5] or b[6] or "", "time": b[8] or "", "amount": round(b[7] or 0, 2),
                "why": why, "on": b[0] not in ex["bill"], "earlier": b[0] in ex["bill"],
                "pair": pairs.get(b[0], ""),
                "note": (("Whole return on delivery — not counted as a bill anyway. Untick to also leave its sale and "
                          f"its return note ({pairs[b[0]]}) out of the SKU lines." if b[0] in pairs else
                          "Whole return on delivery — not counted as a bill anyway. Its return note couldn't be matched, "
                          "so unticking it won't change the SKU report (that would make the value negative).")
                         if b[0] in whole else "")})
    if {"sku_van", "sku_pre"} & set(want):
        bill_value = defaultdict(float)
        for r in sku:
            bill_value[r[4]] += r[8] or 0
        seen = defaultdict(int)
        for r in sku:
            seen[(r[4], r[5] or r[6])] += 1
        for ds, terr, rep, outlet, bill_no, pcode, product, units, value in sku:
            if ds not in want:
                continue
            key = sku_key(bill_no, pcode, product)
            why = []
            if bill_no in flagged_bills:
                why.append("Its bill looks unusual: " + flagged_bills[bill_no])
            note = ""
            if bill_no in whole:
                note = "Whole return — not counted as a bill; its value cancels with the return note."
            elif bill_no in paired_rn:
                note = f"Return note of {paired_rn[bill_no]} (whole return) — not counted as a bill; goes with that invoice."
            elif bill_value[bill_no] < 0:
                note = "Return note — not counted as a bill; its value is netted (keeps the sales figure right)."
            elif (units or 0) <= 0 or (value or 0) <= 0:
                why.append("Zero or negative units / value")
            if seen[(bill_no, pcode or product)] > 1:
                why.append("Same product twice on this bill")
            if _is_test(terr, rep, outlet):
                why.append("Test territory / rep / outlet")
            out.setdefault(ds, []).append({
                "kind": "sku", "key": key, "no": bill_no, "territory": terr or "", "rep": rep or "",
                "outlet": outlet or "", "product": product or pcode or "", "units": units or 0,
                "amount": round(value or 0, 2), "why": "; ".join(why),
                "on": key not in ex["sku"] and bill_no not in ex["bill"] and paired_rn.get(bill_no) not in ex["bill"],
                "earlier": key in ex["sku"] or bill_no in ex["bill"] or paired_rn.get(bill_no) in ex["bill"],
                "bill_out": bill_no in ex["bill"], "note": note, "pair_of": paired_rn.get(bill_no, "")})
    if "unproductive" in want:
        for no, terr, rep, cust, reason, vtime in unp:
            why = "Test territory / rep / outlet" if _is_test(terr, rep, cust) else ""
            out.setdefault("unproductive", []).append({
                "kind": "unp", "key": no, "no": no, "territory": terr or "", "rep": rep or "", "outlet": cust or "",
                "time": vtime or "", "reason": reason or "", "why": why, "on": no not in ex["unp"],
                "earlier": no in ex["unp"]})
    tabs = [{"dataset": d, "label": lbl, "rows": out.get(d, [])} for d, lbl in DATASET_TABS if d in want]
    return {"day": day, "kinds": list(kinds), "tabs": tabs,
            "unusual": sum(1 for t in tabs for r in t["rows"] if r["why"])}


def _decided_keys(day):
    conn = db.get_connection()
    rows = conn.execute("SELECT kind, key FROM report_exclusions WHERE day=?", (day,)).fetchall()
    conn.close()
    return {(k, key) for k, key in rows}


def needs_review(day, kinds):
    """-> (True/False, why) for the current setting."""
    m = mode()
    if m == "off":
        return False, ""
    if m == "always":
        return True, "Review is set to every run."
    if m == "first":
        conn = db.get_connection()
        n = conn.execute("SELECT COUNT(*) FROM entry_review_requests WHERE day=? AND state='done'", (day,)).fetchone()[0]
        conn.close()
        return (n == 0), ("First run of the day." if n == 0 else "")
    data = entries(day, kinds)
    decided = _decided_keys(day)
    new = [r for t in data["tabs"] for r in t["rows"] if r["why"] and (r["kind"], r["key"]) not in decided]
    return (bool(new), f"{len(new)} entr{'y looks' if len(new) == 1 else 'ies look'} unusual." if new else "")


def save(day, rows):
    """rows: [{kind, key, on, why}] — every row shown in the review. Unticked ones are left out of the day's
    reports; looked-at ticked ones are remembered as kept (so 'only when unusual' doesn't ask again)."""
    conn = db.get_connection()
    for r in rows:
        k, key = r.get("kind"), str(r.get("key", ""))
        if k not in ("bill", "sku", "unp") or not key:
            continue
        if r.get("on"):
            if r.get("why"):
                conn.execute("INSERT OR REPLACE INTO report_exclusions (day, kind, key, out, reason, at) "
                             "VALUES (?,?,?,0,?,?)", (day, k, key, "kept after review", _now()))
            else:
                conn.execute("DELETE FROM report_exclusions WHERE day=? AND kind=? AND key=?", (day, k, key))
        else:
            conn.execute("INSERT OR REPLACE INTO report_exclusions (day, kind, key, out, reason, at) VALUES (?,?,?,1,?,?)",
                         (day, k, key, r.get("why") or "left out by you", _now()))
    conn.commit()
    conn.close()
    return excluded(day)


def left_out_by_territory(day):
    """What's left out of the day's invoices / sales orders, per territory (the preview's note and Rebuild & preview).
    -> {'bills', 'amount', 'territories': [{'territory', 'bills', 'amount'}] (most first)}"""
    out = excluded(day)["bill"]
    if not out:
        return {"bills": 0, "amount": 0, "territories": []}
    conn = db.get_connection()
    rows = conn.execute("SELECT bill_no, territory, amount FROM sfa_bills WHERE bill_date=? AND dataset IN "
                        "('invoices','sales_orders')", (day,)).fetchall()
    conn.close()
    per, seen = defaultdict(lambda: [0, 0.0]), set()
    for no, terr, amount in rows:
        if no in out and no not in seen:
            seen.add(no)
            p = per[terr or "(no territory)"]
            p[0] += 1
            p[1] += amount or 0
    terrs = sorted(({"territory": t, "bills": n, "amount": round(a, 2)} for t, (n, a) in per.items()),
                   key=lambda x: (-x["bills"], x["territory"]))
    return {"bills": len(seen), "amount": round(sum(x["amount"] for x in terrs), 2), "territories": terrs}


def summary(day):
    ex = excluded(day)
    n = sum(len(v) for v in ex.values())
    return n, (f"{n} entr{'y' if n == 1 else 'ies'} left out of this day's reports "
               f"({len(ex['bill'])} bill(s), {len(ex['sku'])} SKU line(s), {len(ex['unp'])} unproductive visit(s))."
               if n else "")


# ---------------------------------------------------------------------------
# Requests from automatic runs (they may run in another Chimera process)
# ---------------------------------------------------------------------------
def request(day, kinds, trigger):
    conn = db.get_connection()
    conn.execute("UPDATE entry_review_requests SET state='cancelled', decided_at=? WHERE day=? AND state='waiting'",
                 (_now(), day))
    cur = conn.execute("INSERT INTO entry_review_requests (day, kinds, trigger, created_at) VALUES (?,?,?,?)",
                       (day, ",".join(kinds), trigger, _now()))
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def get_request(rid):
    conn = db.get_connection()
    r = conn.execute("SELECT id, day, kinds, trigger, state, created_at, message FROM entry_review_requests WHERE id=?",
                     (rid,)).fetchone()
    conn.close()
    return dict(zip(["id", "day", "kinds", "trigger", "state", "created_at", "message"], r)) if r else None


def waiting():
    conn = db.get_connection()
    rows = conn.execute("SELECT id, day, kinds, trigger, created_at FROM entry_review_requests WHERE state='waiting' "
                        "ORDER BY id DESC").fetchall()
    conn.close()
    return [{"id": r[0], "day": r[1], "kinds": r[2].split(","), "trigger": r[3], "created_at": r[4]} for r in rows]


def finish_request(rid, state, message=""):
    conn = db.get_connection()
    conn.execute("UPDATE entry_review_requests SET state=?, decided_at=?, message=? WHERE id=? AND state='waiting'",
                 (state, _now(), message, rid))
    conn.commit()
    conn.close()


def mark_done_for_day(day, kinds):
    """A manual Generate that was reviewed: counts as the day's review (for 'first run each day')."""
    rid = request(day, kinds, "manual")
    finish_request(rid, "done", "Reviewed before Generate.")


def wait_for(rid, trigger, cancelled=lambda: False, poll_s=2.0):
    """Blocks until the request is answered, cancelled, or times out. -> 'done' | 'timeout' | 'cancelled'."""
    limit = WAIT_SCHEDULED_S if trigger == "scheduled" else WAIT_MANUAL_S
    t0 = time.time()
    while True:
        r = get_request(rid)
        if not r or r["state"] != "waiting":
            return r["state"] if r else "cancelled"
        if cancelled():
            finish_request(rid, "cancelled", "The run was stopped.")
            return "cancelled"
        if time.time() - t0 > limit:
            finish_request(rid, "timeout", f"Not answered in {limit // 60} minutes — built with every entry "
                                           "that wasn't already left out.")
            return "timeout"
        time.sleep(poll_s)
