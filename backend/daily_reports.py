"""
daily_reports.py
The three daily sales-monitoring reports carried over from SalesPulse, now
built straight from raw SFA data (see sfa_exports.py / sfa_store.py):

  SKU Report (per manager group)
      Territory | Total Bills | Total Bill Value | Bills < N Items | <Focus product> Bills
      Source: Outlet Wise SKU (Van + Pre Pending). A "bill" is a distinct
      INVOICE / SO NUMBER; "items" = product lines on that bill.

  Pivot Report (per manager group)
      For each territory, the first N bills of the day with time, value and
      gap. First gap = minutes after the reference first-bill time; later
      gaps = minutes after the previous bill. Gaps >= threshold are flagged.
      Source: Invoices + Sales Orders.

  Hourly Bill Count & Sale Value (all groups)
      Per territory and hourly bucket: bills | unproductive visits, and
      sale value. Territory is marked achieved when it meets BOTH its bill
      and value targets for its selling type.
      Source: Invoices + Sales Orders + Unproductive Visits.

Accuracy rules (the reasons SalesPulse's numbers drifted):
  * Nothing is dropped silently. Data from territories that aren't in any
    manager group is reported in an "Unassigned" section; bills with no
    time are counted in totals and listed; visits before the first hourly
    bucket get their own "Before" bucket.
  * A pending sales order that also appears as an invoice (matched on SO
    NUMBER) is counted once, as the invoice.
  * Negative bills (returns / credit notes) keep their true value and are
    flagged, never hidden.

All functions return plain dicts/lists so the UI preview, the PDFs, the
images and the tests use exactly the same numbers.
"""

from collections import defaultdict

import db
import sfa_exports as X
import sfa_store

UNASSIGNED = "Unassigned"


def _fmt_time(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _group_index():
    """territory -> (group, 'Van'|'Pre'), plus the ordered group map. Left-out territories (Settings › Report
    Rules) aren't in any group, so they get no row anywhere."""
    groups = sfa_store.get_groups()
    ex = sfa_store.excluded_territories()
    if ex:
        groups = {g: [(t, m) for t, m in terrs if not sfa_store.is_excluded(t, ex)] for g, terrs in groups.items()}
        groups = {g: v for g, v in groups.items() if v}
    index = {}
    for g, terrs in groups.items():
        for t, model in terrs:
            index[t] = (g, model)
    return groups, index


def _with_unassigned(groups, territories_with_data, index):
    """Adds an 'Unassigned' group for territories that have data but no manager."""
    extra = sorted(t for t in territories_with_data if t and t not in index)
    groups = {g: list(v) for g, v in groups.items()}
    if extra:
        groups[UNASSIGNED] = [(t, "?") for t in extra]
    blank = "" in territories_with_data
    return groups, extra, blank


def _focus_matcher(focus):
    words = [w.lower() for w in focus.split() if w.strip()]
    return lambda product: bool(words) and all(w in (product or "").lower() for w in words)


# ---------------------------------------------------------------------------
# Whole returns (an invoice returned in full on delivery: FINAL NET AMOUNT 0)
# ---------------------------------------------------------------------------
def whole_returns(date):
    """Bill numbers (and their SO numbers) of invoices returned in full on delivery."""
    conn = db.get_connection()
    rows = conn.execute("SELECT bill_no, so_number FROM sfa_bills WHERE bill_date=? AND kind='INV' AND status=?",
                        (date, X.WHOLE_RETURN)).fetchall()
    conn.close()
    return {n for r in rows for n in r if n}


def _with_so_numbers(date, bill_nos):
    """The SKU export may list an invoice by its SO number: include those too."""
    if not bill_nos:
        return set()
    conn = db.get_connection()
    rows = conn.execute("SELECT bill_no, so_number FROM sfa_bills WHERE bill_date=?", (date,)).fetchall()
    conn.close()
    out = set(bill_nos)
    out.update(so for no, so in rows if no in bill_nos and so)
    return out


def _drop_left_out_territories(rows, territory_of):
    """Removes rows of territories on Settings › Report Rules › Leave out of every report (in place).
    Returns a note for the report, or ''."""
    ex = sfa_store.excluded_territories()
    if not ex:
        return ""
    gone = sorted({territory_of(r) for r in rows if sfa_store.is_excluded(territory_of(r), ex)})
    if not gone:
        return ""
    rows[:] = [r for r in rows if not sfa_store.is_excluded(territory_of(r), ex)]
    return "Left out (Settings › Report Rules): " + ", ".join(gone)


# ---------------------------------------------------------------------------
# Bills (shared by Pivot and Hourly)
# ---------------------------------------------------------------------------
def get_bills(date):
    """
    Returns (bills, notes). Each bill: dict with territory, bill_no, kind,
    amount, minutes, created_time, customer. A pending SO that has a
    matching invoice (same SO NUMBER) is dropped so it's counted once.
    """
    conn = db.get_connection()
    rows = conn.execute(
        """SELECT bill_no, kind, so_number, territory, customer, amount, created_time, minutes,
                  dataset, territory_source, status
           FROM sfa_bills WHERE bill_date=?""", (date,)).fetchall()
    conn.close()
    cols = ["bill_no", "kind", "so_number", "territory", "customer", "amount",
            "created_time", "minutes", "dataset", "territory_source", "status"]
    bills = [dict(zip(cols, r)) for r in rows]
    _drop_left_out_territories(bills, lambda b: b["territory"])     # not noted on the images (managers see them)
    import entry_review                  # entries you left out in "Review SFA entries" (nothing is deleted)
    left_out = entry_review.excluded(date)["bill"]
    if left_out:
        before = len(bills)
        bills = [b for b in bills if b["bill_no"] not in left_out]
        if before != len(bills):
            _left_out_note = f"{before - len(bills)} bill(s) left out by you in Review entries."
        else:
            _left_out_note = ""
    else:
        _left_out_note = ""
    invoiced_sos = {b["so_number"] for b in bills if b["kind"] == "INV" and b["so_number"]}
    deduped = [b for b in bills if not (b["kind"] == "SO" and b["bill_no"] in invoiced_sos)]
    notes = [_left_out_note] if _left_out_note else []
    whole = [b for b in bills if b["kind"] == "INV" and (b.get("status") or "") == X.WHOLE_RETURN]
    if whole:       # returned in full on delivery (final net 0): not a sale, so not a bill
        deduped = [b for b in deduped if b not in whole]
        notes.append(f"{len(whole)} invoice(s) returned in full on delivery are not counted as bills: "
                     + ", ".join(b["bill_no"] for b in whole[:5]) + ("…" if len(whole) > 5 else ""))
    dropped = len(bills) - len(deduped) - len(whole)
    if dropped:
        notes.append(f"{dropped} sales order(s) already invoiced were counted once (as the invoice).")
    no_time = [b for b in deduped if b["minutes"] is None]
    if no_time:
        notes.append(f"{len(no_time)} bill(s) have no created time — counted in totals but not in "
                     "time-based columns: " + ", ".join(b["bill_no"] for b in no_time[:5]))
    if any(b["dataset"] == "salespulse_history" for b in deduped):
        notes.append("Some bills for this date come from imported SalesPulse history "
                     "(not from raw SFA exports).")
    return deduped, notes


# ---------------------------------------------------------------------------
# SKU Report
# ---------------------------------------------------------------------------
def build_sku_report(date, settings=None):
    s = settings or sfa_store.get_settings()
    small_n = int(float(s["small_bill_lines"]))
    is_focus = _focus_matcher(s["focus_product"])

    conn = db.get_connection()
    lines = conn.execute(
        "SELECT territory, bill_no, product, value, units, dataset, product_code FROM sfa_sku_lines WHERE line_date=?",
        (date,)).fetchall()
    whole = whole_returns(date)          # invoices returned in full on delivery (+ their SO numbers)
    import entry_review                  # left out in "Review SFA entries": the line itself, or its whole bill
    ex = entry_review.excluded(date)
    # Leaving out a whole return takes its sale AND SFA's separate return note out together (matched by
    # entry_review.return_note_pairs). One whose return note can't be matched is kept — dropping only the sale
    # would make the value negative.
    pairs = entry_review.return_note_pairs(date) if ex["bill"] & whole else {}
    ex_bills = _with_so_numbers(date, ex["bill"])
    for inv in ex["bill"] & whole:
        if inv in pairs:
            ex_bills.add(pairs[inv])
        else:
            ex_bills -= _with_so_numbers(date, {inv})
    if ex_bills or ex["sku"]:
        lines = [r for r in lines if r[1] not in ex_bills and entry_review.sku_key(r[1], r[6], r[2]) not in ex["sku"]]
    lines = [r[:6] for r in lines]
    _drop_left_out_territories(lines, lambda r: r[0])
    loaded = {r[0] for r in conn.execute(
        "SELECT dataset FROM sfa_datasets WHERE data_date=? AND dataset IN ('sku_van','sku_pre')", (date,))}
    conn.close()

    per_terr = defaultdict(lambda: defaultdict(lambda: {"lines": 0, "value": 0.0, "focus": False}))
    not_bills = set()                    # a whole return, or a return note (negative): value counts, bill doesn't
    for terr, bill, product, value, units, _ds in lines:
        b = per_terr[terr or ""][bill]
        b["lines"] += 1
        b["value"] += value or 0.0
        b["focus"] = b["focus"] or is_focus(product)

    groups, index = _group_index()
    groups, unassigned, blank = _with_unassigned(groups, set(per_terr), index)

    out_groups = []
    for g, terrs in groups.items():
        rows = []
        for t, model in terrs:
            bills = per_terr.get(t, {})
            negative = [no for no, b in bills.items() if b["value"] < 0]
            # Bills = real sales: a whole-returned invoice and SFA's return note (negative) aren't bills;
            # their values still count, so the sales figure stays net of the return.
            real = {no: b for no, b in bills.items() if no not in whole and b["value"] > 0}
            not_bills.update(no for no in bills if no not in real)
            rows.append({
                "territory": t, "model": model,
                "bills": len(real),
                "value": round(sum(b["value"] for b in bills.values()), 2),
                "small_bills": sum(1 for b in real.values() if b["lines"] < small_n),
                "focus_bills": sum(1 for b in real.values() if b["focus"]),
                "negative_bills": negative,
                "has_data": bool(bills),
            })
        out_groups.append({
            "group": g, "rows": rows,
            "totals": {
                "territories": len(rows),
                "with_data": sum(1 for r in rows if r["has_data"]),
                "bills": sum(r["bills"] for r in rows),
                "value": round(sum(r["value"] for r in rows), 2),
                "small_bills": sum(r["small_bills"] for r in rows),
                "focus_bills": sum(r["focus_bills"] for r in rows),
            },
        })

    notes = []
    missing = {"sku_van", "sku_pre"} - loaded
    if missing:
        notes.append("Missing input: " + ", ".join(sfa_store.DATASET_LABELS[m] for m in sorted(missing))
                     + " — figures for that selling model are not included.")
    if unassigned:
        notes.append("Territories with sales but no manager group (shown under Unassigned): "
                     + ", ".join(unassigned))
    if blank:
        notes.append("Some SKU lines have no territory and could not be placed in any group.")
    neg = [(g["group"], r["territory"]) for g in out_groups for r in g["rows"] if r["negative_bills"]]
    if neg:
        notes.append("Returns / negative bills present in: " + ", ".join(t for _, t in neg)
                     + " — values shown are net of the return.")
    if not_bills:
        notes.append(f"{len(not_bills)} return(s) (whole returns / return notes) are not counted as bills; their values "
                     "are still netted.")
    return {"ok": True, "date": date, "small_n": small_n, "focus_label": s["focus_product"],
            "groups": out_groups, "notes": notes, "inputs_loaded": sorted(loaded)}


# ---------------------------------------------------------------------------
# Early Bills Report (its own report, built early in the morning): bills created before 9:00 AM
# ---------------------------------------------------------------------------
def build_early_report(date, settings=None):
    s = settings or sfa_store.get_settings()
    rep = build_early_bills(date, s.get("early_bill_time") or "09:00")
    conn = db.get_connection()
    loaded = {r[0] for r in conn.execute(
        "SELECT dataset FROM sfa_datasets WHERE data_date=? AND dataset IN ('invoices','sales_orders')", (date,))}
    conn.close()
    miss = [sfa_store.DATASET_LABELS[d] for d in ("invoices", "sales_orders") if d not in loaded]
    if miss:
        rep["notes"].append("Not loaded: " + ", ".join(miss) + " — bills from it aren't counted.")
    rep["inputs_loaded"] = sorted(loaded)
    return rep


def build_early_bills(date, cutoff="09:00", bills=None):
    """
    Per manager group, every territory: how many bills it created before `cutoff` (from Invoices + Sales Orders,
    a sales order already invoiced counted once) and its first bill time. Territories with none before the cutoff
    are listed too — with their first bill of the day if it came later, or "no bills yet".
    """
    hh, mm_ = (int(x) for x in cutoff.split(":"))
    limit = hh * 60 + mm_
    if bills is None:
        bills, notes = get_bills(date)
    else:
        notes = []
    per = defaultdict(lambda: {"early": 0, "first": None, "all": 0})
    for b in bills:
        t = per[b["territory"] or ""]
        t["all"] += 1
        m = b["minutes"]
        if m is None:
            continue
        if t["first"] is None or m < t["first"]:
            t["first"] = m
        if m < limit:
            t["early"] += 1
    groups, index = _group_index()
    groups, unassigned, _blank = _with_unassigned(groups, {t for t in per if t}, index)
    out = []
    for g, terrs in groups.items():
        rows = []
        for t, model in terrs:
            d = per.get(t, {"early": 0, "first": None, "all": 0})
            rows.append({"territory": t, "model": model, "early": d["early"],
                         "first": _fmt_time(d["first"]) if d["first"] is not None else "",
                         "bills_today": d["all"], "started": d["early"] > 0})
        rows.sort(key=lambda r: (not r["started"], -r["early"], r["first"] or "99:99", r["territory"]))
        out.append({"group": g, "rows": rows,
                    "started": sum(1 for r in rows if r["started"]),
                    "not_started": sum(1 for r in rows if not r["started"]),
                    "early_bills": sum(r["early"] for r in rows)})
    if unassigned:
        notes.append("Territories with bills but no manager group (shown under Unassigned): " + ", ".join(unassigned))
    total_terr = sum(len(g["rows"]) for g in out)
    return {"ok": True, "date": date, "cutoff": cutoff, "groups": out, "notes": notes,
            "totals": {"territories": total_terr, "started": sum(g["started"] for g in out),
                       "not_started": sum(g["not_started"] for g in out),
                       "early_bills": sum(g["early_bills"] for g in out)}}


# ---------------------------------------------------------------------------
# Pivot Report
# ---------------------------------------------------------------------------
def build_pivot_report(date, settings=None):
    s = settings or sfa_store.get_settings()
    n = int(float(s["pivot_bill_count"]))
    red = int(float(s["gap_red_minutes"]))
    h, m = s["first_bill_time"].split(":")
    ref = int(h) * 60 + int(m)

    bills, notes = get_bills(date)
    per_terr = defaultdict(list)
    for b in bills:
        if b["minutes"] is not None:
            per_terr[b["territory"] or ""].append(b)
    for lst in per_terr.values():
        lst.sort(key=lambda b: (b["minutes"], b["bill_no"]))

    groups, index = _group_index()
    groups, unassigned, blank = _with_unassigned(groups, {b["territory"] or "" for b in bills}, index)

    out_groups = []
    for g, terrs in groups.items():
        rows = []
        for t, model in terrs:
            shown = []
            prev = None
            for b in per_terr.get(t, [])[:n]:
                gap = b["minutes"] - (ref if prev is None else prev)
                shown.append({
                    "time": _fmt_time(b["minutes"]), "value": b["amount"], "gap": gap,
                    "late": gap >= red, "early": prev is None and gap < 0,
                    "kind": b["kind"], "bill_no": b["bill_no"], "negative": b["amount"] < 0,
                })
                prev = b["minutes"]
            rows.append({"territory": t, "model": model, "bills": shown,
                         "total_bills_today": len(per_terr.get(t, []))})
        out_groups.append({
            "group": g, "rows": rows,
            "late_first": sum(1 for r in rows if r["bills"] and r["bills"][0]["late"]),
            "no_bills": sum(1 for r in rows if not r["bills"]),
        })

    conn = db.get_connection()
    loaded = {r[0] for r in conn.execute(
        "SELECT dataset FROM sfa_datasets WHERE data_date=? AND dataset IN ('invoices','sales_orders')", (date,))}
    conn.close()
    missing = {"invoices", "sales_orders"} - loaded
    if missing and not any(b["dataset"] == "salespulse_history" for b in bills):
        notes.append("Missing input: " + ", ".join(sfa_store.DATASET_LABELS[x] for x in sorted(missing)))
    if unassigned:
        notes.append("Territories with bills but no manager group (shown under Unassigned): "
                     + ", ".join(unassigned))
    if blank:
        notes.append("Some bills have no territory and could not be placed in any group.")
    return {"ok": True, "date": date, "n": n, "red_minutes": red, "first_bill_time": s["first_bill_time"],
            "groups": out_groups, "notes": notes}


# ---------------------------------------------------------------------------
# Hourly Bill Count & Sale Value
# ---------------------------------------------------------------------------
def hourly_buckets(start_hour, end_hour, separate_early=True):
    """
    [(label, lo_minutes, hi_minutes)] covering the whole day: an optional
    'Before' bucket, one per hour, then 'After'. With separate_early=False
    early records fold into the first hourly bucket (how SalesPulse did it).
    """
    def lbl(hh):
        h12 = hh % 12 or 12
        return f"{h12}{'AM' if hh < 12 or hh == 24 else 'PM'}"
    buckets = [(f"Before {lbl(start_hour)}", 0, start_hour * 60)] if separate_early else []
    for hh in range(start_hour, end_hour):
        lo = 0 if (not separate_early and hh == start_hour) else hh * 60
        buckets.append((f"{lbl(hh)}-{lbl(hh + 1)}", lo, (hh + 1) * 60))
    buckets.append((f"After {lbl(end_hour)}", end_hour * 60, 24 * 60))
    return buckets


def build_hourly_report(date, settings=None):
    s = settings or sfa_store.get_settings()
    separate_early = s.get("separate_early_bucket", "1") not in ("0", "", "false")
    buckets = hourly_buckets(int(float(s["hourly_start_hour"])), int(float(s["hourly_end_hour"])), separate_early)
    targets = {"Van": (float(s["van_bc_target"]), float(s["van_sv_target"])),
               "Pre": (float(s["pre_bc_target"]), float(s["pre_sv_target"]))}

    def bucket_of(minutes):
        for i, (_, lo, hi) in enumerate(buckets):
            if lo <= minutes < hi:
                return i
        return len(buckets) - 1

    bills, notes = get_bills(date)
    conn = db.get_connection()
    unprod = conn.execute("SELECT territory, minutes, unproductive_no FROM sfa_unproductive WHERE visit_date=?",
                          (date,)).fetchall()
    import entry_review
    _ex_unp = entry_review.excluded(date)["unp"]
    unprod = [(t, m) for t, m, no in unprod if no not in _ex_unp]
    _drop_left_out_territories(unprod, lambda r: r[0])
    loaded = {r[0] for r in conn.execute(
        "SELECT dataset FROM sfa_datasets WHERE data_date=? AND dataset IN ('invoices','sales_orders','unproductive')",
        (date,))}
    conn.close()

    nb = len(buckets)
    cell = defaultdict(lambda: [[0, 0, 0.0] for _ in range(nb)])   # territory -> [bc, upc, sv] per bucket
    extra_bc = defaultdict(lambda: [0, 0.0])                        # bills without a time
    for b in bills:
        t = b["territory"] or ""
        if b["minutes"] is None:
            extra_bc[t][0] += 1
            extra_bc[t][1] += b["amount"]
            continue
        c = cell[t][bucket_of(b["minutes"])]
        c[0] += 1
        c[2] += b["amount"]
    untimed_unprod = 0
    for t, mins in unprod:
        if mins is None:
            untimed_unprod += 1
            continue
        cell[t or ""][bucket_of(mins)][1] += 1

    groups, index = _group_index()
    terrs_with_data = set(cell) | set(extra_bc)
    groups, unassigned, blank = _with_unassigned(groups, terrs_with_data, index)

    rows, grand = [], {"bc": 0, "upc": 0, "sv": 0.0}
    for g, terrs in groups.items():
        for t, model in terrs:
            cells = [{"bc": c[0], "upc": c[1], "sv": round(c[2], 2)} for c in cell.get(t, [[0, 0, 0.0]] * nb)]
            bc = sum(c["bc"] for c in cells) + extra_bc[t][0] if t in extra_bc else sum(c["bc"] for c in cells)
            sv = sum(c["sv"] for c in cells) + (extra_bc[t][1] if t in extra_bc else 0.0)
            upc = sum(c["upc"] for c in cells)
            tgt = targets.get(model)
            achieved = bool(tgt) and bc >= tgt[0] and sv >= tgt[1]
            rows.append({"group": g, "territory": t, "model": model, "cells": cells,
                         "total": {"bc": bc, "upc": upc, "sv": round(sv, 2)}, "achieved": achieved})
            grand["bc"] += bc
            grand["upc"] += upc
            grand["sv"] += sv
    grand["sv"] = round(grand["sv"], 2)

    # Column totals per bucket.
    col_tot = [{"bc": sum(r["cells"][i]["bc"] for r in rows), "upc": sum(r["cells"][i]["upc"] for r in rows),
                "sv": round(sum(r["cells"][i]["sv"] for r in rows), 2)} for i in range(nb)]

    missing = {"invoices", "sales_orders", "unproductive"} - loaded
    if missing and not any(b["dataset"] == "salespulse_history" for b in bills):
        notes.append("Missing input: " + ", ".join(sfa_store.DATASET_LABELS[x] for x in sorted(missing)))
    if unassigned:
        notes.append("Territories with activity but no manager group (shown under Unassigned): "
                     + ", ".join(unassigned))
    if blank:
        notes.append("Some records have no territory and could not be placed in any group.")
    if untimed_unprod:
        notes.append(f"{untimed_unprod} unproductive visit(s) have no time and are not shown in buckets.")
    early = col_tot[0]["bc"] + col_tot[0]["upc"] if separate_early else 0
    if early:
        notes.append(f"{early} record(s) fall before {buckets[1][0].split('-')[0]} — shown in the "
                     f"'{buckets[0][0]}' column.")
    return {"ok": True, "date": date, "buckets": [b[0] for b in buckets], "rows": rows,
            "column_totals": col_tot, "grand": grand, "targets": targets, "notes": notes}
