"""
data_sync.py
Data Sync — keeps Chimera's copy of SFA data up to date. READ ONLY: nothing is ever changed in SFA.

Sync items
  built in   distributors  SFA Users page -> distributors, Active + Inactive (distributor_sync)
             routes        View Route, Status = Active -> every territory's active routes (sequence_automation)
  your own   any SFA page: its address, the filters to set, SEARCH, then its Excel button. The rows are kept in
             Chimera (sync_rows) for other features to use. Added on the Data Sync screen — no code changes.

When
  * Sync now / Sync everything now (Data Sync screen)
  * a "Data Sync" job in Schedules (which items, at which times)
  * before every scheduled report (Schedules runs: SFA report downloads, SKU / Pivot / Hourly / Early Bills):
    the items ticked under "Sync before reports". An item synced in the last N minutes is skipped. If a sync
    fails, the report is either built with the last synced data or not built at all (setting).

One sync at a time (its own lane, "data"); the built-in items also take their own lane while they run
(distributors: loadings, routes: outlets) and wait for it if another job is using it.
"""

import asyncio
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta

import automation_store as AS
import db
import sfa_automation as SA
import sfa_config

LOCK_LANE = "data"
LIVE = SA.LiveState("datasync")
STEPS = ["wait", "login", "open", "filters", "search", "export", "read"]
STEP_LABELS = {"wait": "Wait its turn", "login": "Log in", "open": "Open page", "filters": "Filters", "search": "Search",
               "export": "Excel", "read": "Save in Chimera"}
DOWNLOAD_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "downloads", "datasync")
BUILTIN = {
    "distributors": {"label": "Distributor list", "lane": "loadings",
                     "what": "SFA Users page › User Type DISTRIBUTOR, Active and Inactive → Distributor Loadings "
                             "(new distributors added, inactive ones blocked)."},
    "routes": {"label": "Active routes — every territory", "lane": "outlets",
               "what": "View Route › Status ACTIVE → each territory's active routes (Outlet Updates; itineraries "
                       "will check route names against it)."},
}
FAIL_ACTIONS = ("continue", "stop")
BUILTIN_WAIT_S = 10 * 60          # a built-in item waits this long for its lane (another job using it)
_ACTIVE = {"loop": None, "browser": None, "thread": None}
_RUN = threading.Lock()           # one sync at a time in this Chimera


class SyncError(Exception):
    def __init__(self, step, message):
        super().__init__(message)
        self.step, self.message = step, message


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def init_schema():
    conn = db.get_connection()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sync_items (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT NOT NULL,
            url           TEXT NOT NULL,
            filters       TEXT NOT NULL DEFAULT '[]',
            search_text   TEXT NOT NULL DEFAULT 'SEARCH',
            export_text   TEXT NOT NULL DEFAULT 'Excel',
            enabled       INTEGER NOT NULL DEFAULT 1,
            columns       TEXT NOT NULL DEFAULT '[]',
            row_count     INTEGER NOT NULL DEFAULT 0,
            synced_at     TEXT,
            created_at    TEXT,
            updated_at    TEXT
        );
        CREATE TABLE IF NOT EXISTS sync_rows (
            item_id       INTEGER NOT NULL,
            n             INTEGER NOT NULL,
            data          TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sync_rows_item ON sync_rows(item_id, n);
        CREATE TABLE IF NOT EXISTS sync_runs (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            item_key      TEXT NOT NULL,
            item_label    TEXT NOT NULL,
            trigger       TEXT NOT NULL DEFAULT 'manual',
            started_at    TEXT NOT NULL,
            finished_at   TEXT,
            status        TEXT NOT NULL DEFAULT 'running',   -- running | done | failed | skipped | cancelled
            row_count     INTEGER,
            message       TEXT NOT NULL DEFAULT '',
            log           TEXT NOT NULL DEFAULT ''
        );
    """)
    conn.commit()
    conn.close()


def _q(sql, args=()):
    conn = db.get_connection()
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _x(sql, args=()):
    conn = db.get_connection()
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def mark_interrupted():
    _x("UPDATE sync_runs SET status='failed', finished_at=?, message='Chimera was closed before this sync finished.' "
       "WHERE status='running'", (_now(),))


# ---------------------------------------------------------------------------
# Your own sync items
# ---------------------------------------------------------------------------
_ICOLS = ["id", "name", "url", "filters", "search_text", "export_text", "enabled", "columns", "row_count", "synced_at",
          "created_at", "updated_at"]


def _item(row):
    d = dict(zip(_ICOLS, row))
    d["filters"] = json.loads(d["filters"] or "[]")
    d["columns"] = json.loads(d["columns"] or "[]")
    d["key"] = f"c{d['id']}"
    return d


def list_custom():
    return [_item(r) for r in _q(f"SELECT {', '.join(_ICOLS)} FROM sync_items ORDER BY name COLLATE NOCASE")]


def get_custom(item_id):
    r = _q(f"SELECT {', '.join(_ICOLS)} FROM sync_items WHERE id=?", (int(item_id),))
    return _item(r[0]) if r else None


def save_custom(data):
    """Adds or changes one of your own sync items. Filters are checked like Report Downloads' filters."""
    name = str(data.get("name") or "").strip()
    if not name:
        return {"ok": False, "message": "Give the sync item a name."}
    if name.lower() in {b["label"].lower() for b in BUILTIN.values()}:
        return {"ok": False, "message": "That name is a built-in sync item."}
    url = str(data.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        return {"ok": False, "message": "The SFA page address must start with https://"}
    probe = {"name": name, "url": url, "feeds_into": "download_only", "filters": data.get("filters") or [],
             "wait_seconds": 60, "search_text": data.get("search_text") or "SEARCH",
             "export_text": data.get("export_text") or "Excel"}
    clean, err = AS._clean_profile(probe)           # the same checks as a Report Downloads profile's filters
    if err:
        return {"ok": False, "message": err}
    filters = json.loads(clean["filters"]) if isinstance(clean["filters"], str) else clean["filters"]
    for f in filters:
        if f.get("required") and f["type"] != "date" and f["value"] in ("", None, []):
            return {"ok": False, "message": f"Filter '{f['label']}' is required but has no value."}
    iid = data.get("id")
    dup = _q("SELECT id FROM sync_items WHERE lower(name)=lower(?) AND id != ?", (name, int(iid or 0)))
    if dup:
        return {"ok": False, "message": f"There's already a sync item called '{name}'."}
    vals = (name, url, json.dumps(filters), clean.get("search_text") or "SEARCH",
            clean.get("export_text") or "Excel", 1 if data.get("enabled", True) else 0, _now())
    if iid:
        _x("UPDATE sync_items SET name=?, url=?, filters=?, search_text=?, export_text=?, enabled=?, updated_at=? "
           "WHERE id=?", vals + (int(iid),))
    else:
        iid = _x("INSERT INTO sync_items (name, url, filters, search_text, export_text, enabled, updated_at, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?)", vals + (_now(),))
    return {"ok": True, "message": f"Saved '{name}'.", "id": int(iid)}


def delete_custom(item_id):
    it = get_custom(item_id)
    if not it:
        return {"ok": False, "message": "That sync item no longer exists."}
    _x("DELETE FROM sync_rows WHERE item_id=?", (it["id"],))
    _x("DELETE FROM sync_items WHERE id=?", (it["id"],))
    s = AS.get_automation_settings()
    keys = [k for k in (s.get("sync_before_items") or "").split(",") if k and k != it["key"]]
    AS.save_automation_settings({"sync_before_items": ",".join(keys)})
    return {"ok": True, "message": f"Deleted '{it['name']}' and its synced rows."}


def rows(item_id, limit=None):
    """The rows the last sync of one of your own items brought in: (columns, [dict, …])."""
    it = get_custom(item_id)
    if not it:
        return [], []
    sql = "SELECT data FROM sync_rows WHERE item_id=? ORDER BY n" + (f" LIMIT {int(limit)}" if limit else "")
    return it["columns"], [json.loads(d) for (d,) in _q(sql, (it["id"],))]


def _store_rows(item_id, cols, data):
    conn = db.get_connection()
    try:
        conn.execute("DELETE FROM sync_rows WHERE item_id=?", (item_id,))
        conn.executemany("INSERT INTO sync_rows (item_id, n, data) VALUES (?,?,?)",
                         [(item_id, i, json.dumps(r, default=str)) for i, r in enumerate(data)])
        conn.execute("UPDATE sync_items SET columns=?, row_count=?, synced_at=? WHERE id=?",
                     (json.dumps(cols), len(data), _now(), item_id))
        conn.commit()
    finally:
        conn.close()


def read_export(path):
    """An SFA Excel export: the header is the row (in the first 15) with the most filled text cells — SFA puts a
    title / filter banner above it. Returns (columns, rows as dicts), empty rows left out."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()
    best, hi = -1, 0
    for i, r in enumerate(grid[:15]):
        n = sum(1 for v in r if isinstance(v, str) and v.strip())
        if n > hi:
            best, hi = i, n
    if best < 0 or hi < 2:
        return [], []
    head, cols, seen = grid[best], [], {}
    for j, v in enumerate(head):
        c = str(v).strip() if v not in (None, "") else f"Column {j + 1}"
        if c in seen:
            seen[c] += 1
            c = f"{c} ({seen[c]})"
        else:
            seen[c] = 1
        cols.append(c)
    out = []
    for r in grid[best + 1:]:
        if not any(v not in (None, "") for v in r):
            continue
        d = {}
        for j, c in enumerate(cols):
            v = r[j] if j < len(r) else None
            if isinstance(v, (datetime, date)):
                v = v.isoformat()
            d[c] = v
        out.append(d)
    while cols and cols[-1].startswith("Column ") and all(d.get(cols[-1]) in (None, "") for d in out):
        for d in out:
            d.pop(cols[-1], None)
        cols.pop()
    return cols, out


# ---------------------------------------------------------------------------
# Every item, with when it last synced
# ---------------------------------------------------------------------------
def _last(key):
    r = _q("SELECT finished_at, status, message, row_count FROM sync_runs WHERE item_key=? AND status != 'running' "
           "ORDER BY id DESC LIMIT 1", (key,))
    ok = _q("SELECT MAX(finished_at) FROM sync_runs WHERE item_key=? AND status='done'", (key,))[0][0]
    return (r[0] if r else (None, "", "", None)), ok


def _builtin_ok(key):
    """When the built-in item last synced fine — also counting runs from its own screen."""
    try:
        if key == "distributors":
            return _q("SELECT MAX(finished_at) FROM loading_runs WHERE kind='sync' AND status='done'")[0][0]
        if key == "routes":
            return _q("SELECT MAX(finished_at) FROM seq_runs WHERE kind='routes' AND status='done'")[0][0]
    except Exception:
        return None
    return None


def _builtin_rows(key):
    try:
        if key == "distributors":
            import loading_store as LS
            return len(LS.list_distributors())
        if key == "routes":
            import sequence_store as SS
            return SS.routes_info()["routes"]
    except Exception:
        return None
    return None


def items():
    out = []
    for key, b in BUILTIN.items():
        (fin, st, msg, _n), ok = _last(key)
        ok = max([x for x in (ok, _builtin_ok(key)) if x] or [None]) if (ok or _builtin_ok(key)) else None
        out.append({"key": key, "label": b["label"], "what": b["what"], "builtin": True, "enabled": True,
                    "last_at": fin, "last_status": st, "last_message": msg, "last_ok": ok, "rows": _builtin_rows(key)})
    for it in list_custom():
        (fin, st, msg, _n), ok = _last(it["key"])
        filt = ", ".join(f"{f['label']} = {', '.join(f['value']) if isinstance(f['value'], list) else (f['value'] or f.get('date_mode') or '')}"
                         for f in it["filters"])
        out.append({"key": it["key"], "id": it["id"], "label": it["name"], "builtin": False, "enabled": bool(it["enabled"]),
                    "what": it["url"] + (f" › {filt}" if filt else "") + f" › {it['search_text']} › {it['export_text']}",
                    "url": it["url"], "filters": it["filters"], "search_text": it["search_text"],
                    "export_text": it["export_text"], "columns": it["columns"],
                    "last_at": fin, "last_status": st, "last_message": msg, "last_ok": ok or it["synced_at"],
                    "rows": it["row_count"]})
    return out


def label_of(key):
    if key in BUILTIN:
        return BUILTIN[key]["label"]
    it = get_custom(key[1:]) if key.startswith("c") and key[1:].isdigit() else None
    return it["name"] if it else key


def history(limit=30):
    cols = ["id", "item_key", "item_label", "trigger", "started_at", "finished_at", "status", "row_count", "message"]
    return [dict(zip(cols, r)) for r in _q(f"SELECT {', '.join(cols)} FROM sync_runs ORDER BY id DESC LIMIT ?", (int(limit),))]


def run_log(run_id):
    r = _q("SELECT item_label, trigger, started_at, finished_at, status, row_count, message, log FROM sync_runs WHERE id=?",
           (int(run_id),))
    if not r:
        return ""
    lbl, trig, st, fin, status, n, msg, log = r[0]
    return (f"Data Sync — {lbl}\n{status.upper()} · {trig} · {(st or '').replace('T', ' ')} → {(fin or '').replace('T', ' ')}"
            + (f" · {n} row(s)" if n is not None else "") + f"\n{msg}\n\n{log}")


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------
def settings():
    s = AS.get_automation_settings()
    return {"timeout_ms": int(s.get("page_timeout_seconds") or 60) * 1000, "headless": s.get("headless", "1") == "1",
            "before": s.get("sync_before_reports", "1") == "1",
            "before_items": [k for k in (s.get("sync_before_items") or "").split(",") if k],
            "fresh_min": int(s.get("sync_fresh_min") or 30), "fail_action": s.get("sync_fail_action") or "continue"}


def _lane(name):
    return {"name": name, "status": "queued", "message": "", "steps": {s: "pending" for s in STEPS},
            "started": None, "elapsed": 0}


def _builtin(key, trigger, idx, headless):
    """Runs a built-in item through its own code; waits (up to BUILTIN_WAIT_S) if its lane is busy."""
    deadline, told = time.time() + BUILTIN_WAIT_S, False
    while True:
        if key == "distributors":
            import distributor_sync
            r = distributor_sync.run_sync(trigger=trigger, headless=headless)
        else:
            import sequence_automation
            r = sequence_automation.run_routes(trigger=trigger, headless=headless)
        if r.get("status") != "busy":
            return r
        if LIVE.cancelled() or time.time() > deadline:
            return {"ok": False, "status": "failed", "message": "Waited 10 minutes for another job to finish — " + r["message"]}
        if not told:
            LIVE.log(f"{BUILTIN[key]['label']}: {r['message']} Waiting for it to finish…", level="warn")
            LIVE.step(idx, "wait", "active")
            told = True
        time.sleep(10)


async def _custom_async(it, idx, opts):
    from playwright.async_api import async_playwright
    cfg = opts["cfg"]
    t = opts["timeout_ms"]
    async with async_playwright() as p:
        browser = await SA._launch(p, cfg.get("browser", "chrome"), opts["headless"])
        _ACTIVE.update(loop=asyncio.get_running_loop(), browser=browser)
        try:
            ctx = await browser.new_context(viewport={"width": 1500, "height": 950}, accept_downloads=True)
            page = await ctx.new_page()
            LIVE.step(idx, "login", "active")
            try:
                _ok, msg = await SA._login(page, cfg, t)
            except Exception as e:
                raise SyncError("login", e.message if isinstance(e, SA.StepError) else
                                f"Couldn't reach SFA: {str(e).splitlines()[0]}")
            LIVE.log(msg, lane=it["name"])
            LIVE.step(idx, "login", "done")
            LIVE.step(idx, "open", "active")
            await page.goto(it["url"], wait_until="domcontentloaded", timeout=t)
            await SA._settle(page)
            if await SA._ensure_logged_in(page, cfg, t):
                await page.goto(it["url"], wait_until="domcontentloaded", timeout=t)
                await SA._settle(page)
            if it["filters"]:
                first, deadline = it["filters"][0]["label"], time.time() + t / 1000
                while (await SA._find_field(page, first))[0] is None:
                    if time.time() > deadline:
                        raise SyncError("open", f"The page opened but its '{first}' filter never appeared — check the "
                                                "address and the filter label.")
                    if LIVE.cancelled():
                        raise SyncError("open", "Stopped.")
                    await page.wait_for_timeout(400)
            LIVE.step(idx, "open", "done")
            LIVE.step(idx, "filters", "active")
            for f in it["filters"]:
                try:
                    got = await SA.fill_filter(page, f, date.today().isoformat())
                    LIVE.log(f"{f['label']}: {got if not isinstance(got, list) else ', '.join(got)}", lane=it["name"])
                except SA.StepError as e:
                    raise SyncError("filters", e.message)
            LIVE.step(idx, "filters", "done")
            if it["search_text"]:
                LIVE.step(idx, "search", "active")
                btn, _l, seen = await SA._find_button(page, it["search_text"], 10000)
                if btn is None:
                    raise SyncError("search", f"No '{it['search_text']}' button found. Buttons on the page: "
                                              + ("; ".join(seen[:12]) or "none"))
                await btn.click()
                await SA._settle(page, 15000)
                await page.wait_for_timeout(1500)
                LIVE.step(idx, "search", "done")
            else:
                LIVE.step(idx, "search", "skipped")
            LIVE.step(idx, "export", "active")
            el, _m, seen = await SA._find_button(page, it["export_text"], t, export_mode=True)
            if el is None:
                if SA.NO_DATA_PATTERNS.search(await page.inner_text("body")):
                    LIVE.step(idx, "export", "skipped")
                    return None                         # SFA has nothing for these filters
                raise SyncError("export", f"No '{it['export_text']}' button appeared. Buttons Chimera can see: "
                                          + ("; ".join(seen[:20]) or "none"))
            dl = await SA._click_and_download(page, el, t)
            if dl is None:
                raise SyncError("export", f"Clicked '{it['export_text']}' but no file downloaded.")
            fail = await dl.failure()
            if fail:
                raise SyncError("export", f"Download failed: {fail}")
            os.makedirs(DOWNLOAD_DIR, exist_ok=True)
            slug = re.sub(r"[^A-Za-z0-9]+", "_", it["name"]).strip("_")[:40] or "item"
            ext = os.path.splitext(dl.suggested_filename or "")[1] or ".xlsx"
            path = os.path.join(DOWNLOAD_DIR, f"{slug}_{datetime.now():%Y%m%d_%H%M%S}{ext}")
            await dl.save_as(path)
            LIVE.step(idx, "export", "done")
            return path
        finally:
            _ACTIVE.update(loop=None, browser=None)
            try:
                await browser.close()
            except Exception:
                pass


def _custom(key, idx, headless):
    it = get_custom(key[1:])
    if not it:
        return {"ok": False, "status": "failed", "message": "That sync item no longer exists."}
    cfg = sfa_config.load_config()
    if not (cfg.get("login_url") and cfg.get("username") and cfg.get("password")):
        return {"ok": False, "status": "failed", "message": "SFA login isn't set up — Settings › SFA Connection."}
    st = settings()
    try:
        path = asyncio.run(_custom_async(it, idx, {"cfg": cfg, "timeout_ms": st["timeout_ms"],
                                                    "headless": st["headless"] if headless is None else headless}))
    except SyncError as e:
        LIVE.step(idx, e.step, "failed")
        return {"ok": False, "status": "cancelled" if LIVE.cancelled() else "failed", "message": e.message}
    except Exception as e:
        if LIVE.cancelled():
            return {"ok": False, "status": "cancelled", "message": "Stopped by you."}
        return {"ok": False, "status": "failed", "message": f"Unexpected error: {type(e).__name__}: {str(e).splitlines()[0][:200]}"}
    LIVE.step(idx, "read", "active")
    if path is None:
        cols, data = it["columns"], []
    else:
        try:
            cols, data = read_export(path)
        except Exception as e:
            LIVE.step(idx, "read", "failed")
            return {"ok": False, "status": "failed", "message": f"Couldn't read the downloaded file: {e}"}
    _store_rows(it["id"], cols, data)
    LIVE.step(idx, "read", "done")
    return {"ok": True, "status": "done", "rows": len(data),
            "message": f"{len(data)} row(s) saved in Chimera" + (" (SFA had no data for these filters)." if path is None else ".")}


def _fresh(key, minutes):
    if minutes <= 0:
        return None
    ok = next((i["last_ok"] for i in items() if i["key"] == key), None)
    try:
        age = (datetime.now() - datetime.fromisoformat(ok)).total_seconds() / 60 if ok else None
    except ValueError:
        age = None
    return age if age is not None and age < minutes else None


def run(keys=None, trigger="manual", fresh_min=0, headless=None, wait_s=0):
    """Syncs the items (all enabled ones if keys is empty), one after the other.
    fresh_min: an item that synced fine in the last N minutes is skipped. wait_s: wait this long for another sync
    to finish first (before-report syncs). Returns {ok, status, message, results: [...]}."""
    every = {i["key"]: i for i in items()}
    keys = [k for k in (keys or [k for k, i in every.items() if i["enabled"]]) if k in every]
    if not keys:
        return {"ok": False, "status": "failed", "message": "No sync items chosen.", "results": []}
    t0 = time.time()
    while True:
        got = _RUN.acquire(blocking=False)
        if got and AS.acquire_lock(lane=LOCK_LANE, owner=f"data sync ({datetime.now():%H:%M})"):
            break
        if got:
            _RUN.release()
        if time.time() - t0 >= wait_s:
            holder = AS.lock_holder(LOCK_LANE) or {}
            return {"ok": False, "status": "busy", "results": [],
                    "message": f"Another Data Sync is already running ({holder.get('owner', 'in this Chimera')})."}
        time.sleep(3)
    results = []
    try:
        LIVE.reset(kind="sync", trigger=trigger, steps=STEPS, lanes=[_lane(every[k]["label"]) for k in keys])
        LIVE.set(run_id=int(time.time()))
        LIVE.log(f"Syncing {len(keys)} item(s) from SFA — read only, nothing is changed in SFA.")
        for idx, key in enumerate(keys):
            label = every[key]["label"]
            if LIVE.cancelled():
                LIVE.lane(idx, status="cancelled", message="Stopped before it started.")
                results.append({"key": key, "label": label, "status": "cancelled", "ok": False, "message": "Stopped."})
                continue
            age = _fresh(key, fresh_min)
            if age is not None:
                msg = f"Synced {age:.0f} min ago — fresh enough (under {fresh_min} min), skipped."
                LIVE.lane(idx, status="skipped", message=msg)
                LIVE.log(f"{label}: {msg}", lane=label)
                rid = _x("INSERT INTO sync_runs (item_key, item_label, trigger, started_at, finished_at, status, message) "
                         "VALUES (?,?,?,?,?,?,?)", (key, label, trigger, _now(), _now(), "skipped", msg))
                results.append({"key": key, "label": label, "status": "skipped", "ok": True, "message": msg, "run_id": rid})
                continue
            rid = _x("INSERT INTO sync_runs (item_key, item_label, trigger, started_at) VALUES (?,?,?,?)",
                     (key, label, trigger, _now()))
            LIVE.lane(idx, status="running", started=time.time())
            LIVE.log(f"{label}: syncing…", lane=label)
            n0 = len(LIVE.snapshot().get("log") or [])
            try:
                r = _builtin(key, trigger, idx, headless) if key in BUILTIN else _custom(key, idx, headless)
            except Exception as e:
                r = {"ok": False, "status": "failed", "message": f"Unexpected error: {type(e).__name__}: {e}"}
            status = "done" if r.get("ok") else ("cancelled" if r.get("status") == "cancelled" else "failed")
            rows_n = r.get("rows") if key not in BUILTIN else _builtin_rows(key)
            if key in BUILTIN:
                LIVE.step(idx, "read", "done" if r.get("ok") else "failed")
            LIVE.lane(idx, status=status, message=r.get("message", ""),
                      elapsed=round(time.time() - (LIVE.snapshot()["lanes"][idx].get("started") or time.time()), 1))
            LIVE.log(f"{label}: {r.get('message', '')}", lane=label, level="info" if r.get("ok") else "error")
            log = "\n".join(f"{x['t']}  {x['msg']}" for x in (LIVE.snapshot().get("log") or [])[n0:])
            _x("UPDATE sync_runs SET finished_at=?, status=?, row_count=?, message=?, log=? WHERE id=?",
               (_now(), status, rows_n, r.get("message", ""), log, rid))
            results.append({"key": key, "label": label, "status": status, "ok": bool(r.get("ok")),
                            "message": r.get("message", ""), "run_id": rid})
        bad = [r for r in results if not r["ok"]]
        cancelled = any(r["status"] == "cancelled" for r in results)
        msg = ("Stopped. " if cancelled else "") + (
            f"Synced {sum(r['status'] == 'done' for r in results)} item(s)"
            + (f", {sum(r['status'] == 'skipped' for r in results)} fresh enough" if any(r['status'] == 'skipped' for r in results) else "")
            + (f"; failed: " + "; ".join(f"{r['label']} — {r['message']}" for r in bad if r['status'] != 'cancelled')
               if any(r['status'] == 'failed' for r in bad) else "") + ".")
        status = "cancelled" if cancelled else ("done" if not bad else ("partial" if len(bad) < len(results) else "failed"))
        res = {"ok": not bad, "status": status, "message": msg, "results": results}
        LIVE.set(active=False, phase="done", result={k: v for k, v in res.items() if k != "results"})
        LIVE.log(msg, level="info" if not bad else "warn")
        return res
    finally:
        AS.release_lock(lane=LOCK_LANE)
        _RUN.release()


def before_reports(what="scheduled report"):
    """Called by the scheduler right before a scheduled report job. Returns {ran, ok, stop, message}."""
    st = settings()
    if not st["before"]:
        return {"ran": False, "ok": True, "stop": False, "message": ""}
    known = {i["key"] for i in items() if i["enabled"]}
    keys = [k for k in st["before_items"] if k in known]
    if not keys:
        return {"ran": False, "ok": True, "stop": False, "message": ""}
    r = run(keys, trigger=f"before {what}", fresh_min=st["fresh_min"], wait_s=10 * 60)
    if r["status"] == "busy":
        r = {**r, "ok": False, "message": "Data Sync was still busy after 10 minutes — " + r["message"]}
    stop = (not r["ok"]) and st["fail_action"] == "stop"
    if not r["ok"]:
        try:
            import desktop_notify
            desktop_notify.event("failed", "datasync", f"Data Sync before {what}",
                                 r["message"] + (" The report was NOT built (Data Sync › If a sync fails)." if stop
                                                 else " The report is built with the last synced data."),
                                 action="data-sync")
        except Exception:
            pass
    return {"ran": True, "ok": r["ok"], "stop": stop, "message": r["message"]}


def start_background(keys=None, trigger="manual", headless=None):
    import lanes
    busy = lanes.busy_message(LOCK_LANE)
    if busy:
        return {"ok": False, "message": busy}
    if not _RUN.acquire(blocking=False):
        return {"ok": False, "message": "A Data Sync is already running."}
    _RUN.release()
    LIVE.reset(kind="sync", trigger=trigger)
    t = threading.Thread(target=run, kwargs={"keys": keys, "trigger": trigger, "headless": headless}, daemon=True,
                         name="chimera-data-sync")
    _ACTIVE["thread"] = t
    t.start()
    return {"ok": True, "message": "Data Sync started."}


def force_stop(timeout=10):
    was = bool(LIVE.snapshot().get("active")) or _ACTIVE["browser"] is not None
    if was:
        LIVE.cancel()
        LIVE.log("Stopped immediately by the user.", level="warn")
    for modname in ("distributor_sync", "sequence_automation"):        # a built-in item running right now
        try:
            import importlib
            m = importlib.import_module(modname)
            if modname == "sequence_automation" and m.LIVE.snapshot().get("kind") == "routes" and m.LIVE.snapshot().get("active"):
                m.force_stop(timeout)
            elif modname == "distributor_sync":
                import loading_automation as LA
                if LA.LIVE.snapshot().get("kind") == "sync" and LA.LIVE.snapshot().get("active"):
                    LA.force_stop(timeout)
        except Exception:
            pass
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
