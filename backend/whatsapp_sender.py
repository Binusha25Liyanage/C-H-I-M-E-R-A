"""
whatsapp_sender.py
Sends the finished report images to WhatsApp chats/groups through
WhatsApp Web, using the user's own WhatsApp account.

How it works
  * Chimera keeps its own browser profile (~/Chimera/whatsapp_profile), so
    WhatsApp Web stays linked after the user scans the QR code ONCE
    ("Link WhatsApp"). Nothing else on the PC is touched.
  * Delivery rules say which chat gets which reports, for which manager
    groups, with an optional caption. One send opens WhatsApp Web, and for
    each rule: search the chat -> open it -> attach the images -> caption ->
    send -> wait until WhatsApp shows the message left the phone (no clock
    icon). Every send is logged.

Caveats (told to the user in the UI):
  * WhatsApp Web's page changes from time to time; selectors below try
    several known variants and every failure saves a screenshot.
  * WhatsApp does not officially support automated sending from personal
    accounts. Sending a few report messages to your own groups a few times
    a day is low-risk, but bulk/spam-like use can get a number restricted.
"""

import asyncio
import uuid
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

import automation_store as AS
import browser_timeouts as BT
import db
import report_pipeline

BT.install()

WA_URL = os.environ.get("CHIMERA_WA_URL", "https://web.whatsapp.com/")
PROFILE_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "whatsapp_profile")
SHOT_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "screenshots", "whatsapp")
BATCH = 10   # images per message (WhatsApp allows up to 30)

SEL_READY = "#pane-side, div[aria-label='Chat list'], div[aria-label='Chats']"
SEL_QR = "canvas[aria-label*='Scan' i], div[data-ref] canvas, [data-testid='qrcode']"
SEL_SEARCH = ("#side div[contenteditable='true'][role='textbox'], div[aria-label='Search input textbox'], "
              "#side input[role='textbox'], div[contenteditable='true'][data-tab='3']")
SEL_COMPOSE = "footer div[contenteditable='true'][role='textbox'], #main footer div[contenteditable='true']"
SEL_ATTACH = ("#main [aria-label='Attach'], #main [title='Attach'], #main span[data-icon='plus-rounded'], "
              "#main span[data-icon='plus'], #main span[data-icon='attach-menu-plus'], #main span[data-icon='clip']")
SEL_IMG_INPUT = "input[type='file'][accept*='image']"
SEL_CAPTION = ("div[contenteditable='true'][aria-label*='caption' i], "
               "div[contenteditable='true'][aria-placeholder*='caption' i]")
SEL_SEND = ("[aria-label='Send'], span[data-icon='send'], span[data-icon='wds-ic-send-filled'], "
            "div[role='button'][aria-label='Send']")
# The "still sending" clock. WhatsApp draws it with different icon names in different places (msg-time on the
# message itself, status-time on the chat-list preview) and sometimes with a prefix; the "Pending" label is the
# same clock read out for screen readers. All of them count — missing one is what closed WhatsApp too early.
_CLOCK = ("[data-icon$='msg-time']", "[data-icon$='status-time']", "span[aria-label*='Pending' i]")
SEL_PENDING = ", ".join("#main " + c for c in _CLOCK)                      # in the open chat
SEL_PENDING_LIST = ", ".join("#pane-side " + c for c in _CLOCK)            # in the chat list
SEL_PENDING_ANY = ", ".join(_CLOCK)                                        # anywhere on the page
SEL_FAILED = ("#main [data-icon$='msg-error'], #main span[data-icon='error'], #main span[data-icon='failed'], "
              "#main span[aria-label*='Failed' i]")
_LIST_CLOCKS_JS = """(sel) => [...document.querySelectorAll(sel)].map(ic => {
  const row = ic.closest("[role='listitem'], [role='row'], [role='gridcell']") || ic.parentElement;
  const t = row && row.querySelector("span[title]");
  return t ? (t.getAttribute('title') || '').trim() : '';
})"""


def _reloaded(e):
    """WhatsApp Web reloaded / navigated by itself while Chimera was working in it."""
    t = str(e)
    return "Execution context was destroyed" in t or "because of a navigation" in t or "frame was detached" in t


async def _after_reload(page, why=""):
    """WhatsApp Web reloaded itself: wait until it shows the chats again."""
    WA.log("WhatsApp Web reloaded itself" + (f" {why}" if why else "") + " — waiting for it to come back…", "warn")
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=60000)
    except Exception:
        pass
    if await _state(page, BT.seconds(150)) != "ready":
        raise WAError("WhatsApp Web reloaded itself and didn't come back.")


class WAError(Exception):
    pass


class WAPending(WAError):
    """The message was handed to WhatsApp (Enter/Send pressed) but still shows the clock — never send it again."""
    pass


# ===========================================================================
# Storage: rules + deliveries
# ===========================================================================
def init_schema():
    conn = db.get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wa_rules (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_name TEXT NOT NULL,
            kinds     TEXT NOT NULL DEFAULT 'sku,pivot,hourly',
            groups    TEXT NOT NULL DEFAULT '["*"]',
            caption   TEXT NOT NULL DEFAULT '{report} - {date}',
            enabled   INTEGER NOT NULL DEFAULT 1
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wa_deliveries (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            report_run_id INTEGER,
            chat_name     TEXT NOT NULL,
            files         INTEGER NOT NULL,
            status        TEXT NOT NULL,       -- sent | failed | skipped
            message       TEXT,
            sent_at       TEXT NOT NULL
        )""")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wa_rules)")}
    if "send_as" not in cols:      # images | pdf | both
        conn.execute("ALTER TABLE wa_rules ADD COLUMN send_as TEXT NOT NULL DEFAULT 'images'")
    if "orientation" not in cols:  # portrait (wide pages turned upright) | landscape (pages as they are)
        conn.execute("ALTER TABLE wa_rules ADD COLUMN orientation TEXT NOT NULL DEFAULT 'portrait'")
    if "pre_message" not in cols:  # text sent to the chat right before its reports ('' = none)
        conn.execute("ALTER TABLE wa_rules ADD COLUMN pre_message TEXT NOT NULL DEFAULT ''")
    dcols = {r[1] for r in conn.execute("PRAGMA table_info(wa_deliveries)")}
    if "detail" not in dcols:      # JSON: every try, its steps with times, screenshots, page details
        conn.execute("ALTER TABLE wa_deliveries ADD COLUMN detail TEXT")
    if "planned" not in dcols:     # files that should have gone to the chat
        conn.execute("ALTER TABLE wa_deliveries ADD COLUMN planned INTEGER")
    if "retry_of" not in dcols:    # a resend from the Activity Monitor: the failed delivery it repeats
        conn.execute("ALTER TABLE wa_deliveries ADD COLUMN retry_of INTEGER")
    conn.commit()
    conn.close()


def list_rules():
    conn = db.get_connection()
    rows = conn.execute("SELECT id, chat_name, kinds, groups, caption, enabled, send_as, orientation, pre_message "
                        "FROM wa_rules ORDER BY id").fetchall()
    conn.close()
    return [{"id": r[0], "chat_name": r[1], "kinds": [k for k in r[2].split(",") if k],
             "groups": json.loads(r[3] or '["*"]'), "caption": r[4], "enabled": bool(r[5]),
             "send_as": r[6] or "images", "orientation": r[7] or "portrait", "pre_message": r[8] or ""} for r in rows]


ATT_KINDS = ("att_nlo", "att_lo", "att_mgr")   # rep attendance images: not logged out yet / logged out / Field Force (by ASM)
RULE_KINDS = tuple(report_pipeline.REPORT_KINDS) + ATT_KINDS
ATT_GROUP = {"att_nlo": "not_logged_out", "att_lo": "logged_out", "att_mgr": "by_manager"}


def daily_rules(enabled_only=True):
    """Rules that send at least one daily report (SKU / Pivot / Hourly) — the ones a report run delivers to."""
    return [r for r in list_rules() if (r["enabled"] or not enabled_only)
            and any(k in report_pipeline.REPORT_KINDS for k in r["kinds"])]


def attendance_rules(enabled_only=True):
    """Rules that send rep attendance images."""
    return [r for r in list_rules() if (r["enabled"] or not enabled_only) and any(k in ATT_KINDS for k in r["kinds"])]


def rename_group_in_rules(old, new):
    """A manager group was renamed: delivery rules that named it follow the new name."""
    conn = db.get_connection()
    n = 0
    for rid, g in conn.execute("SELECT id, groups FROM wa_rules").fetchall():
        groups = json.loads(g or '["*"]')
        if old in groups:
            groups = list(dict.fromkeys(new if x == old else x for x in groups))
            conn.execute("UPDATE wa_rules SET groups=? WHERE id=?", (json.dumps(groups), rid))
            n += 1
    conn.commit()
    conn.close()
    return n


def save_rule(data):
    chat = str(data.get("chat_name", "")).strip()
    if not chat:
        return False, "Choose or type the chat / group name."
    kinds = [k for k in RULE_KINDS if k in (data.get("kinds") or [])]
    if not kinds:
        return False, "Tick at least one report to send."
    groups = data.get("groups") or ["*"]
    if not isinstance(groups, list) or not groups:
        groups = ["*"]
    caption = str(data.get("caption", "")).strip()[:500]
    send_as = data.get("send_as") or "images"
    if send_as not in ("images", "pdf", "both"):
        return False, "Send as must be photos, PDF documents or both."
    orientation = data.get("orientation") or "portrait"
    if orientation not in ("portrait", "landscape"):
        return False, "Orientation must be portrait or landscape."
    pre = str(data.get("pre_message") or "").replace("\r\n", "\n").strip()
    if len(pre) > 2000:
        return False, "The message before the reports is too long (2,000 characters at most)."
    conn = db.get_connection()
    try:
        vals = (chat, ",".join(kinds), json.dumps(groups), caption, 1 if data.get("enabled", True) else 0, send_as,
                orientation, pre)
        if data.get("id"):
            n = conn.execute("UPDATE wa_rules SET chat_name=?, kinds=?, groups=?, caption=?, enabled=?, send_as=?, "
                             "orientation=?, pre_message=? WHERE id=?", vals + (data["id"],)).rowcount
            if not n:
                return False, "That rule no longer exists."
        else:
            conn.execute("INSERT INTO wa_rules (chat_name, kinds, groups, caption, enabled, send_as, orientation, pre_message) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", vals)
        conn.commit()
    finally:
        conn.close()
    return True, "Delivery rule saved."


def delete_rule(rid):
    conn = db.get_connection()
    conn.execute("DELETE FROM wa_rules WHERE id=?", (rid,))
    conn.commit()
    conn.close()


def _log_delivery(run_id, chat, files, status, message, detail=None, planned=None, retry_of=None):
    conn = db.get_connection()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wa_deliveries)")}
    if "detail" in cols:
        cur = conn.execute("""INSERT INTO wa_deliveries (report_run_id, chat_name, files, status, message, sent_at,
                                                         detail, planned, retry_of)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (run_id, chat, files, status, message, datetime.now().isoformat(timespec="seconds"),
                            json.dumps(detail) if detail else None, planned, retry_of))
    else:
        cur = conn.execute("""INSERT INTO wa_deliveries (report_run_id, chat_name, files, status, message, sent_at)
                              VALUES (?, ?, ?, ?, ?, ?)""",
                           (run_id, chat, files, status, message, datetime.now().isoformat(timespec="seconds")))
    did = cur.lastrowid
    conn.commit()
    conn.close()
    return did


# ---------------------------------------------------------------------------
# What happened in one chat, step by step (shown in Activity Monitor › Details)
# ---------------------------------------------------------------------------
class _Trace:
    def __init__(self, chat, planned, run_id=None):
        self.chat, self.planned, self.run_id = chat, planned, run_id
        self.sent_files, self.tries, self.started = 0, [], time.time()

    def attempt(self, n, why=""):
        if not self.tries:
            self.started = time.time()
        self.tries.append({"n": n, "start": datetime.now().strftime("%H:%M:%S"), "t0": time.time(), "why": why,
                           "steps": [], "shots": [], "dumps": [], "result": "", "error": ""})

    def _cur(self):
        if not self.tries:
            self.attempt(1)
        return self.tries[-1]

    def step(self, what, level="info"):
        c = self._cur()
        if c["steps"] and c["steps"][-1]["what"] == what:
            return
        c["steps"].append({"t": datetime.now().strftime("%H:%M:%S"), "s": round(time.time() - c["t0"], 1),
                           "what": what, "level": level})

    def file(self, kind, path):
        if path:
            self._cur()["shots" if kind == "shot" else "dumps"].append(path)

    def end(self, result, error=""):
        c = self._cur()
        c.update(result=result, error=error, secs=round(time.time() - c["t0"], 1), end=datetime.now().strftime("%H:%M:%S"))

    def json(self):
        return {"chat": self.chat, "planned": self.planned, "sent_files": self.sent_files, "report_run_id": self.run_id,
                "waits": BT.describe(), "upload_wait_s": BT.settings()["wa_upload_wait_s"],
                "tries": [{k: v for k, v in t.items() if k != "t0"} for t in self.tries],
                "total_s": round(time.time() - self.started, 1)}


_TRACE = {"t": None}
_CUR = {"chat": None}         # the chat that is open right now
_TOUCHED = {"chats": []}      # chats a message was sent to in this WhatsApp session — checked before closing
_HANDED = {"chats": set()}   # already given to "open WhatsApp again later to finish" — not waited for twice
FINISH_RETRY_S = 5 * 60       # still uploading when Chimera had to stop waiting: open WhatsApp again after this
FINISH_TRIES = 3
FINAL_IDLE_MIN_S = 10 * 60    # before closing: keep waiting at least this long while an upload hasn't moved


def _touch():
    c = _CUR["chat"]
    if c and c not in _TOUCHED["chats"]:
        _TOUCHED["chats"].append(c)
_PASTE_FIRST = set()          # chats (this send) where the + menu failed but pasting worked


def list_deliveries(limit=30):
    conn = db.get_connection()
    rows = conn.execute("""SELECT id, report_run_id, chat_name, files, status, message, sent_at
                           FROM wa_deliveries ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    conn.close()
    keys = ["id", "report_run_id", "chat_name", "files", "status", "message", "sent_at"]
    return [dict(zip(keys, r)) for r in rows]


KIND_ORDER = ("early", "sku", "pivot", "hourly")


def _landscape_copy(path):
    """The page as it was drawn (wide), from the portrait-turned image: made once, kept next to it."""
    folder = os.path.join(os.path.dirname(path), "landscape")
    out = os.path.join(folder, os.path.basename(path))
    if not os.path.exists(out):
        from PIL import Image
        os.makedirs(folder, exist_ok=True)
        with Image.open(path) as im:
            im.rotate(-90, expand=True).save(out, optimize=True)
    return out


def _caption(rule, run, label):
    return (rule["caption"] or "").replace("{date}", run["report_date"]).replace("{report}", label) \
        .replace("{time}", datetime.now().strftime("%H:%M"))


def fill_message(text, report_date, now=None):
    """The message before the reports: {date} = report date, {time} = send time, {day} = today's weekday."""
    now = now or datetime.now()
    return (text or "").replace("{date}", report_date or "").replace("{time}", now.strftime("%H:%M")) \
        .replace("{day}", now.strftime("%A"))


def plan_delivery(run, rules=None):
    """
    What goes to which chat for this report run. Images are sent report by
    report — SKU, then Pivot, then Hourly — each as its own message with its
    own caption; then the PDFs. Portrait or landscape per chat.
    """
    s = AS.get_automation_settings()
    styles_built = {o["style"] for rep in run["summary"].get("reports", []) for o in rep.get("outputs", [])}
    style = s["wa_style"] if s["wa_style"] in styles_built else (sorted(styles_built)[0] if styles_built else None)
    items = report_pipeline.image_items(run, style)
    plan = []
    rules = daily_rules() if rules is None else [r for r in rules if any(k in KIND_ORDER for k in r["kinds"])]
    for rule in rules:
        send_as = rule.get("send_as", "images")
        landscape = rule.get("orientation", "portrait") == "landscape"
        batches = []
        if send_as in ("images", "both"):
            for kind in KIND_ORDER:
                chosen = [it for it in items if it["kind"] == kind and kind in rule["kinds"]
                          and ("*" in rule["groups"] or it["group"] == "*" or it["group"] in rule["groups"])]
                if not chosen:
                    continue
                files = []
                for it in chosen:
                    p = it["path"]
                    if landscape and it.get("rotated") and os.path.exists(p):
                        try:
                            p = _landscape_copy(p)
                        except Exception:
                            pass
                    files.append(p)
                batches.append({"kind": kind, "label": chosen[0]["label"], "files": files,
                                "pages": [it["page"] for it in chosen],
                                "caption": _caption(rule, run, chosen[0]["label"])})
        pdfs = []
        if send_as in ("pdf", "both"):    # whole report PDFs (all managers) for the ticked reports, in the sent style
            reps = sorted([r for r in run["summary"].get("reports", []) if r.get("ok") and r["kind"] in rule["kinds"]],
                          key=lambda r: KIND_ORDER.index(r["kind"]) if r["kind"] in KIND_ORDER else 9)
            for rep in reps:
                for o in rep.get("outputs") or [{"style": style, "pdf": rep.get("pdf")}]:
                    if o.get("pdf") and (o.get("style") in (style, None)):
                        pdfs.append(o["pdf"])
        labels = ", ".join(b["label"] for b in batches) or ", ".join(
            r["label"] for r in run["summary"].get("reports", []) if r.get("ok") and r["kind"] in rule["kinds"])
        plan.append({"rule_id": rule["id"], "chat_name": rule["chat_name"], "batches": batches,
                     "pre_message": fill_message(rule.get("pre_message", ""), run["report_date"]),
                     "files": [f for b in batches for f in b["files"]], "pdfs": pdfs, "send_as": send_as,
                     "orientation": "landscape" if landscape else "portrait",
                     "pages": [pg for b in batches for pg in b["pages"]], "caption": _caption(rule, run, labels),
                     "rule_kinds": list(rule["kinds"]), "rule_groups": list(rule.get("groups") or [])})
    return plan


# ===========================================================================
# Live state for the UI
# ===========================================================================
class _State:
    PAUSE_LIMIT_S = 30 * 60

    def __init__(self):
        self.lock = threading.Lock()
        self.s = {"active": False, "action": None, "log": [], "result": None}
        self._pause = threading.Event()

    def start(self, action):
        with self.lock:
            if self.s["active"]:
                return False
            self._pause.clear()
            self.s = {"active": True, "action": action, "log": [], "result": None,
                      "started_at": datetime.now().isoformat(timespec="seconds")}
            return True

    # Pause / Resume: takes effect before the next chat — a message already being sent always finishes.
    def pause(self):
        with self.lock:
            if not self.s.get("active") or self._pause.is_set():
                return False
            self._pause.set()
            self.s["pause"] = "pausing"
        self.log("Pause requested — pausing before the next chat.", "warn")
        return True

    def resume(self):
        if not self._pause.is_set():
            return False
        self._pause.clear()
        with self.lock:
            self.s["pause"] = ""
        self.log("Resumed.")
        return True

    async def checkpoint(self):
        if not self._pause.is_set():
            return False
        with self.lock:
            self.s["pause"] = "paused"
        self.log("Paused. Press Resume to continue (WhatsApp stays open; stops by itself after 30 minutes).", "warn")
        start = time.time()
        while self._pause.is_set():
            if time.time() - start > self.PAUSE_LIMIT_S:
                self._pause.clear()
                self.log("Paused for 30 minutes — continuing so WhatsApp isn't left open.", "warn")
                break
            await asyncio.sleep(0.5)
        with self.lock:
            self.s["pause"] = ""
        return False

    def log(self, msg, level="info"):
        with self.lock:
            self.s["log"].append({"t": datetime.now().strftime("%H:%M:%S"), "msg": msg, "level": level})
            self.s["log"] = self.s["log"][-200:]
        if _TRACE["t"] is not None:
            _TRACE["t"].step(msg, level)

    def finish(self, result):
        with self.lock:
            self.s["active"] = False
            self.s["result"] = result

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.s, default=str))


WA = _State()
_ACTIVE = {"loop": None, "ctx": None, "stopped": False}


def force_stop(timeout=10):
    """Close the WhatsApp Web window of a send / link in progress, immediately."""
    loop, ctx = _ACTIVE["loop"], _ACTIVE["ctx"]
    if not (loop and ctx):
        return False
    _ACTIVE["stopped"] = True
    WA.log("Stopped immediately by the user.", level="warn")
    try:
        asyncio.run_coroutine_threadsafe(ctx.close(), loop).result(timeout)
    except Exception:
        pass
    return True


# ===========================================================================
# Browser
# ===========================================================================
PROFILE_LOCK = os.path.join(os.path.expanduser("~"), "Chimera", "data", "whatsapp.lock")
PROFILE_WAIT_SECONDS = 15 * 60


def _profile_in_use_error(e):
    t = str(e).lower()
    return "existing browser session" in t or "already in use" in t or "profile appears to be in use" in t


def _lock_profile(wait_s=PROFILE_WAIT_SECONDS):
    """Only one Chimera window/process uses the WhatsApp browser at a time — the app, a scheduled run started
    by Windows, a reminder, rep attendance... The others wait their turn (up to 15 minutes) instead of failing
    with 'profile is already in use'. A lock left by a Chimera that was closed mid-send is ignored."""
    import automation_store as AS
    os.makedirs(os.path.dirname(PROFILE_LOCK), exist_ok=True)
    start, told = time.time(), False
    while True:
        try:
            fd = os.open(PROFILE_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as f:
                json.dump({"pid": os.getpid(), "since": time.time(), "action": WA.snapshot().get("action")}, f)
            return True
        except FileExistsError:
            try:
                with open(PROFILE_LOCK) as f:
                    info = json.load(f)
                pid = int(info.get("pid", 0))
                stale = pid == os.getpid() or not AS.pid_alive(pid)   # in this process WA.start already queues
            except Exception:
                stale, info = True, {}
            if stale:
                try:
                    os.remove(PROFILE_LOCK)
                except OSError:
                    pass
                continue
            if time.time() - start > wait_s:
                raise WAError("WhatsApp is still being used by another Chimera task after 15 minutes — try again later.")
            if not told:
                WA.log(f"Waiting — another Chimera task is using WhatsApp ({info.get('action') or 'sending'}). "
                       "This continues by itself when it finishes.")
                told = True
            time.sleep(2)


def _unlock_profile():
    try:
        with open(PROFILE_LOCK) as f:
            if int(json.load(f).get("pid", 0)) != os.getpid():
                return
        os.remove(PROFILE_LOCK)
    except Exception:
        pass


def _close_leftover_browser():
    """Closes a WhatsApp browser Chimera left running (Chimera was closed or crashed mid-send) — only the
    browser using Chimera's own WhatsApp profile, never your normal Chrome — and clears its lock files."""
    closed = 0
    try:
        import subprocess
        if os.name == "nt":
            ps = ("$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*whatsapp_profile*' -and "
                  "($_.Name -eq 'chrome.exe' -or $_.Name -eq 'chromium.exe' -or $_.Name -eq 'msedge.exe') }; "
                  "$p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; $p.Count")
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                                 text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            closed = int((out.stdout or "0").strip().splitlines()[-1] or 0) if (out.stdout or "").strip() else 0
        else:
            out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=15)
            for line in out.stdout.splitlines():
                pid, _, args = line.strip().partition(" ")
                if PROFILE_DIR in args and ("chrom" in args.lower()) and int(pid) != os.getpid():
                    try:
                        os.kill(int(pid), 9)
                        closed += 1
                    except OSError:
                        pass
    except Exception:
        pass
    time.sleep(1.5)
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"):
        try:
            os.remove(os.path.join(PROFILE_DIR, name))
        except OSError:
            pass
    return closed


async def _launch(p, kw):
    try:
        return await p.chromium.launch_persistent_context(channel="chrome", **kw)
    except Exception as e:
        if _profile_in_use_error(e):
            raise
        return await p.chromium.launch_persistent_context(**kw)


async def _open(p, headless):
    os.makedirs(PROFILE_DIR, exist_ok=True)
    if os.environ.get("CHIMERA_WA_FORCE_HEADLESS") == "1":   # automated tests only (no screen)
        headless = True
    kw = dict(user_data_dir=PROFILE_DIR, headless=headless, viewport={"width": 1280, "height": 860},
              args=["--disable-blink-features=AutomationControlled"])
    if os.name == "nt":
        kw["chromium_sandbox"] = True        # no "--no-sandbox" flag: no warning bar, Chrome's normal protection
    try:
        return await _launch(p, kw)
    except Exception as e:
        if not _profile_in_use_error(e):
            raise
        # We hold the WhatsApp lock, so no other Chimera task is using it: it's a WhatsApp browser left
        # open by an earlier Chimera (closed or crashed mid-send). Close that one and try again.
        n = await asyncio.to_thread(_close_leftover_browser)
        WA.log(f"Closed a WhatsApp browser an earlier Chimera left open{f' ({n})' if n else ''} — trying again.", "warn")
        try:
            return await _launch(p, kw)
        except Exception as e2:
            if _profile_in_use_error(e2):
                raise WAError("Chimera's WhatsApp browser is still open from an earlier run and couldn't be closed. "
                              "Close any 'Chrome for Testing' / WhatsApp window Chimera opened (or restart the "
                              "laptop) and try again.")
            raise


async def _state(page, timeout_s, ready_only=False):
    """
    'ready' when the chat list shows, 'qr' when WhatsApp asks to link the
    device. ready_only=True keeps waiting through the QR screen (used while
    the user is scanning).
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if await page.locator(SEL_READY).count():
            return "ready"
        if not ready_only and await page.locator(SEL_QR).count():
            return "qr"
        await page.wait_for_timeout(500)
    return "timeout"


async def _shot(page, name):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        path = os.path.join(SHOT_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{name}.png")
        await page.screenshot(path=path)
        if _TRACE["t"] is not None:
            _TRACE["t"].file("shot", path)
        return path
    except Exception:
        return None


async def _first(page, selector, timeout_ms=10000):
    loc = page.locator(selector)
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        n = await loc.count()
        for i in range(n):
            if await loc.nth(i).is_visible():
                return loc.nth(i)
        await page.wait_for_timeout(250)
    return None


# ---------------------------------------------------------------------------
# Clicking robustly + knowing which step we're on (for clear error messages)
# ---------------------------------------------------------------------------
_STEP = {"name": ""}


def _at(step):
    _STEP["name"] = step
    if _TRACE["t"] is not None:
        _TRACE["t"].step(step)


async def _click(loc, what, js_ok=True, escape=True):
    """
    Click like a person; if WhatsApp has something on top (a banner, a tip, a
    pop-up), press Escape and force the click; finally click from inside the page.
    Never waits Playwright's default 30 s.
    """
    try:
        await loc.click(timeout=6000)
        return
    except Exception:
        pass
    try:
        if escape:
            await loc.page.keyboard.press("Escape")
        await loc.click(timeout=4000, force=True)
        return
    except Exception:
        pass
    try:                                    # a real mouse click at its centre
        box = await loc.bounding_box()
        if box:
            await loc.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            return
    except Exception:
        pass
    if js_ok:
        try:
            await loc.evaluate("e => e.click()")
            return
        except Exception:
            pass
    raise WAError(f"Couldn't click {what} — something on WhatsApp's screen was in the way.")


async def _chat_in_list(page, name):
    """The chat's row if it's already visible in the chat list (recent chats) — no search needed."""
    cands = page.locator("#pane-side span[title]")
    for i in range(await cands.count()):
        t = (await cands.nth(i).get_attribute("title") or "").strip()
        if t.lower() == name.strip().lower() and await cands.nth(i).is_visible():
            return cands.nth(i)
    return None


async def _search_for(page, name):
    """Put the name in WhatsApp's search box. Types into whatever has the focus (no waiting on one particular
    element, which WhatsApp keeps redrawing — that's what timed out), then checks the text really landed."""
    for attempt in (1, 2, 3):
        if attempt == 1:
            box = await _first(page, SEL_SEARCH, 15000)
            if box is not None:
                try:
                    await box.click(timeout=5000)
                except Exception:
                    box = None
            if box is None:
                await page.keyboard.press("Control+Alt+/")      # WhatsApp's own "search" shortcut
        else:
            await page.keyboard.press("Escape")
            await page.keyboard.press("Control+Alt+/")
            box = await _first(page, SEL_SEARCH, 5000)
            if box is not None:
                try:
                    await box.click(timeout=5000)
                except Exception:
                    pass
        await page.wait_for_timeout(300)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
        await page.keyboard.insert_text(name)                   # in one go, into the focused search box
        await page.wait_for_timeout(500)
        typed = await page.evaluate("() => { const e = document.activeElement; return e ? (e.value || e.innerText || '') : ''; }")
        if name.strip().lower() in (typed or "").strip().lower():
            return True
        WA.log(f"The search box didn't take the name (try {attempt}) — trying again.", "warn")
    return False


async def _open_chat(page, name, _retry=True):
    _at(f"opening the chat '{name}'")
    await page.keyboard.press("Escape")
    hit = await _chat_in_list(page, name)           # a recent chat: just click it
    searched = False
    if hit is None:
        if not await _search_for(page, name):
            if _retry and await page.locator("#pane-side").count() == 0:
                # WhatsApp shows a blank page (it happens): reload it once and try again
                WA.log("WhatsApp Web looks blank — reloading it once.", "warn")
                await page.reload(wait_until="domcontentloaded")
                if await _state(page, BT.seconds(150)) != "ready":
                    raise WAError("WhatsApp Web didn't come back after reloading.")
                return await _open_chat(page, name, _retry=False)
            raise WAError("Couldn't type in WhatsApp's search box (it kept changing). Try again.")
        searched = True
        await page.wait_for_timeout(1200)
        deadline = time.time() + BT.seconds(20)      # search results can be slow on a big account / slow PC
        while time.time() < deadline and hit is None:
            cands = page.locator("#pane-side span[title], div[aria-label*='Search results' i] span[title]")
            for i in range(await cands.count()):
                t = (await cands.nth(i).get_attribute("title") or "").strip()
                if t.lower() == name.strip().lower() and await cands.nth(i).is_visible():
                    hit = cands.nth(i)
                    break
            if hit is None:
                await page.wait_for_timeout(400)
    if hit is None:
        raise WAError(f"No chat called '{name}' found. Check the exact name (it must match WhatsApp).")
    await _click(hit, f"the chat '{name}'")
    header = page.locator("#main header")
    try:
        await header.wait_for(state="visible", timeout=20000)
    except Exception:
        raise WAError(f"Clicked '{name}' but the chat didn't open.")
    if name.strip().lower() not in (await header.inner_text()).lower():
        raise WAError(f"The open chat isn't '{name}' — stopped to avoid sending to the wrong chat.")
    # Put the focus IN the chat. (Before, a searched chat was left with the focus back in the search box,
    # which is when attaching failed — chats found by search, mostly personal chats; the next search clears
    # the box anyway.)
    await _focus_chat(page)
    await page.wait_for_timeout(400)
    _CUR["chat"] = name


async def _focus_chat(page):
    try:
        box = await _first(page, SEL_COMPOSE, BT.ms(8000))
        if box is not None:
            await box.click(timeout=4000)
            return True
    except Exception:
        pass
    return False


async def _reset_screen(page):
    """A clean chat screen before each chat: no menu, preview, pop-up or voice recording left open."""
    try:
        await _cancel_recording(page)
        for _ in range(3):
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(150)
    except Exception:
        pass


async def _fresh_page(page):
    """Reloads WhatsApp Web (a fresh page clears whatever state made a chat fail) and waits for the chats."""
    try:
        await page.reload(wait_until="domcontentloaded")
    except Exception as e:
        if not _reloaded(e):
            WA.log(f"Couldn't reload WhatsApp Web ({str(e).splitlines()[0][:80]}) — carrying on.", "warn")
    if await _state(page, BT.seconds(150)) != "ready":
        raise WAError("WhatsApp Web didn't come back after reloading it.")
    await page.wait_for_timeout(1500)


async def _wait_sent(page, timeout_s=150):
    """Waits until no outgoing message in the open chat still shows the pending clock. On a slow connection
    WhatsApp can take a while; Chimera says so in the log instead of giving up early."""
    await page.wait_for_timeout(1200)
    start = time.time(); deadline = start + timeout_s; told = False
    sel = SEL_PENDING
    try:
        failed_before = await page.locator(SEL_FAILED).count()
    except Exception:
        failed_before = 0
    while time.time() < deadline:
        try:
            if await page.locator(sel).count() == 0:
                return True
            if sel == SEL_PENDING and await page.locator(SEL_FAILED).count() > failed_before:
                raise WAError("WhatsApp shows the message as failed (red ! in the chat) — it couldn't upload it. "
                              "Check the internet on this PC; nothing was sent twice.")
        except WAError:
            raise
        except Exception as e:
            if not _reloaded(e):
                raise
            await _after_reload(page, "while the message was going out")
            sel = SEL_PENDING_ANY          # the chat isn't open any more: watch the clock in the chat list
            continue
        if not told and time.time() - start > 20:
            WA.log("Still waiting for WhatsApp to send (clock icon) — slow connection? Waiting up to "
                   f"{timeout_s // 60} min.", "warn")
            told = True
        await page.wait_for_timeout(700)
    return False


_PICK_PHOTO_INPUT_JS = r"""
([token]) => {
  // Only the "Photos & videos" input: it accepts video too and takes several
  // files. The image-only, single-file input is WhatsApp's STICKER maker —
  // never use it (it turns report pages into stickers).
  const ins = [...document.querySelectorAll("input[type='file']")]
    .filter(i => /image/.test(i.accept || '') && /video/.test(i.accept || ''));
  ins.sort((a, b) => (b.multiple ? 1 : 0) - (a.multiple ? 1 : 0));
  if (!ins.length) return null;
  ins[0].setAttribute('data-chimera-input', token);
  return {multiple: !!ins[0].multiple, accept: ins[0].accept || ''};
}
"""
SEL_SEND_MEDIA = ("div[role='button'][aria-label='Send'], button[aria-label='Send'], [aria-label='Send' i], "
                  "span[data-icon='send'], span[data-icon*='send'], div[role='button'] span[data-icon*='send']")


_MENU_TEXT = {"photos": re.compile(r"^\s*photos?\s*(&|and)\s*videos?\s*$", re.I),
              "document": re.compile(r"^\s*documents?\s*$", re.I)}
_ATTACH_NAME = re.compile(r"attach", re.I)

_PAGE_DUMP_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const d = e => [e.tagName.toLowerCase(), e.getAttribute('role') && 'role=' + e.getAttribute('role'),
                  e.getAttribute('aria-label') && 'aria=' + e.getAttribute('aria-label'),
                  e.getAttribute('title') && 'title=' + e.getAttribute('title'),
                  e.querySelector && e.querySelector('[data-icon]') && 'icon=' + e.querySelector('[data-icon]').getAttribute('data-icon'),
                  (e.innerText || '').trim().split('\n')[0].slice(0, 40)].filter(Boolean).join(' | ');
  return {
    footer: [...document.querySelectorAll('#main footer button, #main footer [role=button], #main footer span[data-icon]')].filter(vis).map(d).slice(0, 25),
    menu: [...document.querySelectorAll('li, [role=menuitem], [role=button], button')]
            .filter(e => vis(e) && !e.closest('#pane-side, #side')).map(d).slice(-30),
    inputs: [...document.querySelectorAll("input[type='file']")].map(i => `accept=${i.accept} multiple=${i.multiple}`),
    send_like: [...document.querySelectorAll("[aria-label*='send' i], [data-icon*='send'], [data-icon*='ptt']")].filter(vis)
                 .map(e => { const r = e.getBoundingClientRect(); return d(e) + ` | at ${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}`
                             + (e.closest('#main footer') ? ' | in chat footer' : ''); }),
    text_boxes: [...document.querySelectorAll("[contenteditable='true']")].filter(vis)
                 .map(e => `${e.getAttribute('aria-label') || ''} / ${e.getAttribute('aria-placeholder') || ''}` + (e.closest('#main footer') ? ' | in chat footer' : '')),
  };
}
"""


_DROP_FILES_JS = r"""
async ([items]) => {
  // Drop the images on the open chat, like dragging them in from Explorer.
  const dt = new DataTransfer();
  for (const it of items) {
    const bin = atob(it.b64); const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    dt.items.add(new File([u8], it.name, {type: it.type}));
  }
  const target = document.querySelector('#main [role=application]') || document.querySelector('#main .copyable-area')
              || document.querySelector('#main') ;
  if (!target) return false;
  for (const type of ['dragenter', 'dragover', 'drop']) {
    target.dispatchEvent(new DragEvent(type, {bubbles: true, cancelable: true, dataTransfer: dt}));
    await new Promise(r => setTimeout(r, 150));
  }
  return true;
}
"""


_PASTE_FILES_JS = r"""
async ([items]) => {
  // Paste the images into the chat's message box, like Ctrl+V after copying them.
  const box = document.querySelector("#main footer div[contenteditable='true']");
  if (!box) return false;
  const dt = new DataTransfer();
  for (const it of items) {
    const bin = atob(it.b64); const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    dt.items.add(new File([u8], it.name, {type: it.type}));
  }
  box.focus();
  box.dispatchEvent(new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: dt}));
  return true;
}
"""


def _file_items(files):
    import base64
    items = []
    for f in files:
        with open(f, "rb") as fh:
            items.append({"name": os.path.basename(f), "type": ("image/png" if f.lower().endswith(".png") else "application/pdf"
                                   if f.lower().endswith(".pdf") else "image/jpeg"),
                          "b64": base64.b64encode(fh.read()).decode()})
    return items


async def _paste_files(page, files):
    try:
        await _focus_chat(page)
        if not await page.evaluate(_PASTE_FILES_JS, [_file_items(files)]):
            return False
        send, box, _how = await _preview(page, BT.ms(8000))
        return send is not None or box is not None
    except Exception:
        return False


async def _drop_files(page, files):
    """Drops the images on the chat. First a real (trusted) drag & drop through Chrome's DevTools,
    then a page-level drop event."""
    try:
        box = await page.locator("#main").first.bounding_box()
        if box:
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            cdp = await page.context.new_cdp_session(page)
            data = {"items": [], "files": [os.path.abspath(f) for f in files], "dragOperationsMask": 1}
            for t in ("dragEnter", "dragOver", "drop"):
                await cdp.send("Input.dispatchDragEvent", {"type": t, "x": x, "y": y, "data": data})
                await page.wait_for_timeout(150)
            send, box, _how = await _preview(page, 5000)
            if send is not None or box is not None:
                return True
    except Exception:
        pass
    if not await page.evaluate(_DROP_FILES_JS, [_file_items(files)]):
        return False
    send, box, _how = await _preview(page, BT.ms(8000))
    return send is not None or box is not None


async def _dump_page(page, name):
    """Saves what WhatsApp Web showed (buttons, menu, upload fields) next to the screenshot, for diagnosis."""
    try:
        info = await page.evaluate(_PAGE_DUMP_JS)
        os.makedirs(SHOT_DIR, exist_ok=True)
        path = os.path.join(SHOT_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{name}.txt")
        with open(path, "w", encoding="utf-8") as f:
            for k, v in info.items():
                f.write(f"== {k}\n" + "\n".join(v) + "\n\n")
        if _TRACE["t"] is not None:
            _TRACE["t"].file("dump", path)
        return path
    except Exception:
        return None


async def _visible(loc):
    try:
        n = await loc.count()
        for i in range(n):
            if await loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        pass
    return None


async def _menu_item(page, which, timeout_ms=5000):
    """The attach-menu entry ('Photos & videos' or 'Document') as a person sees it."""
    pat = _MENU_TEXT[which]
    deadline = time.time() + timeout_ms / 1000
    while True:
        for loc in (page.get_by_role("button", name=pat), page.get_by_role("menuitem", name=pat),
                    page.get_by_role("listitem").filter(has_text=pat), page.get_by_text(pat)):
            el = await _visible(loc)
            if el is not None:
                return el
        if time.time() >= deadline:
            return None
        await page.wait_for_timeout(300)


async def _open_attach(page):
    """Opens the + (Attach) menu in the chat. Returns True when its entries are showing."""
    for attempt in range(2):
        btn = await _visible(page.locator("#main footer").get_by_role("button", name=_ATTACH_NAME))
        if btn is None:
            btn = await _first(page, SEL_ATTACH, 8000)
        if btn is None:
            raise WAError("Couldn't find the attach (+) button.")
        await _click(btn, "the attach (+) button")
        if await _menu_item(page, "document", 2500) or await _menu_item(page, "photos", 500):
            return True
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(400)
        await _focus_chat(page)                     # put the focus in the chat, then open + again
    return False


async def _attach(page, files, which):
    """
    Gets files into WhatsApp's send preview: photos through 'Photos & videos',
    PDFs through 'Document' — exactly like a person. Returns how many it took.
    Fallbacks: the matching hidden upload field, then dropping the files on the chat.
    Never the sticker upload.
    """
    label = "Photos & videos" if which == "photos" else "Document"
    chat = _TRACE["t"].chat if _TRACE["t"] is not None else None
    if which == "photos" and chat in _PASTE_FIRST:     # the + menu already failed in this chat: paste straight away
        _at("pasting the images into the chat (the + menu didn't work here earlier)")
        if await _paste_files(page, files):
            return len(files)
    _at(f"attaching through '{label}'")
    await _cancel_recording(page)
    menu_open = await _open_attach(page)
    item = await _menu_item(page, which, 3000) if menu_open else None
    if item is not None:
        try:
            async with page.expect_file_chooser(timeout=8000) as fc:
                await _click(item, f"'{label}'", js_ok=False, escape=False)
            chooser = await fc.value
            take = files if chooser.is_multiple() else files[:1]
            await chooser.set_files(take)
            return len(take)
        except Exception as e:
            WA.log(f"Clicked '{label}' but no file window opened ({str(e).splitlines()[0][:80]}) — trying another way.",
                   "warn")
    token = uuid.uuid4().hex[:8]
    if which == "photos":
        info = await page.evaluate(_PICK_PHOTO_INPUT_JS, [token])
        if info:
            take = files if info["multiple"] else files[:1]
            await page.locator(f"input[data-chimera-input='{token}']").set_input_files(take)
            return len(take)
    dump = await _dump_page(page, f"attach_{which}")
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(300)
    if which == "photos":
        WA.log(f"'{label}' didn't work here — pasting the images into the chat instead (like Ctrl+V).", "warn")
        if await _paste_files(page, files):
            if chat:
                _PASTE_FIRST.add(chat)
            return len(files)
    WA.log("Dropping the files on the chat instead.", "warn")
    if await _drop_files(page, files):
        return len(files)
    raise WAError(f"Couldn't attach the files: '{label}' in the + menu, pasting and dropping them on the chat all "
                  "didn't open WhatsApp's send preview.")


_PREVIEW_JS = r"""
([token]) => {
  // WhatsApp's send preview (after attaching): its own message box ("Add a caption"
  // / "Type a message") and its green Send button. NEVER anything in the normal
  // chat bar (#main footer): that's where the green MICROPHONE is.
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  const W = innerWidth, H = innerHeight;
  const outside = e => !e.closest('#pane-side, #side, header, #main footer');
  const words = e => ((e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('data-icon') || '') + ' ' +
                      [...e.querySelectorAll('[data-icon], [aria-label]')].map(x => (x.getAttribute('data-icon') || '') + ' ' +
                      (x.getAttribute('aria-label') || '')).join(' '));
  const notMic = e => !/voice|ptt|mic|audio|record|sticker|gif|emoji/i.test(words(e));
  const desc = e => `${e.tagName.toLowerCase()}${e.getAttribute('aria-label') ? ' "' + e.getAttribute('aria-label') + '"' : ''}` +
                    `${e.querySelector('[data-icon]') ? ' icon=' + e.querySelector('[data-icon]').getAttribute('data-icon') : ''}`;
  // the preview's message box (outside the chat bar)
  const boxes = [...document.querySelectorAll("[contenteditable='true']")].filter(e => vis(e) && outside(e));
  const named = boxes.filter(e => /caption|message/i.test((e.getAttribute('aria-label') || '') + ' ' +
                                   (e.getAttribute('aria-placeholder') || '') + ' ' + (e.getAttribute('data-placeholder') || '')));
  const box = (named.length ? named : boxes).slice(-1)[0] || null;
  let send = null, how = '';
  const byLabel = [...document.querySelectorAll('[aria-label]')]
    .filter(e => vis(e) && outside(e) && notMic(e) && /^send(\s*\(?\d*\)?)?$/i.test((e.getAttribute('aria-label') || '').trim()));
  if (byLabel.length) { send = byLabel[byLabel.length - 1]; how = 'label ' + desc(send); }
  if (!send) {
    const icons = [...document.querySelectorAll("[data-icon*='send']")]
      .filter(e => vis(e) && outside(e) && !/voice|ptt|mic|record/i.test(e.getAttribute('data-icon') || ''));
    if (icons.length) { const i = icons[icons.length - 1]; send = i.closest("[role=button], button") || i;
                        if (!notMic(send)) send = null; else how = 'icon ' + i.getAttribute('data-icon'); }
  }
  if (!send && box) {   // only when the preview is surely open: its big green round button, lower right
    const greens = [...document.querySelectorAll('div, span, button')].filter(e => {
      if (!vis(e) || !outside(e) || !notMic(e)) return false;
      const r = e.getBoundingClientRect();
      if (r.width < 36 || r.width > 90 || Math.abs(r.width - r.height) > 8 || r.left < W * 0.45 || r.top < H * 0.55) return false;
      const m = getComputedStyle(e).backgroundColor.match(/\d+/g); if (!m) return false;
      const [R, G, B] = m.map(Number);
      return G > 140 && R < 110 && B < 160 && G - R > 60;
    });
    if (greens.length) { greens.sort((a, b) => b.getBoundingClientRect().right + b.getBoundingClientRect().bottom
                                            - a.getBoundingClientRect().right - a.getBoundingClientRect().bottom);
                         send = greens[0]; how = 'green round button ' + desc(send); }
  }
  // Return where they are on screen: WhatsApp redraws these elements often, so
  // Chimera clicks the spot (like a person) instead of holding on to the element.
  const pt = e => { if (!e) return null; e.scrollIntoView({block: 'nearest'}); const r = e.getBoundingClientRect();
                    return {x: r.left + r.width / 2, y: r.top + r.height / 2}; };
  if (token === 'click-send' && send) send.click();   // in-page click (when something covers the spot)
  return {send: pt(send), how, box: pt(box), open: !!(box || send)};
}
"""
_RECORDING_JS = r"""
() => {
  // A voice recording in the chat bar (timer + delete): cancel it, never send it.
  const f = document.querySelector('#main footer'); if (!f) return false;
  const txt = f.innerText || '';
  const rec = /\b\d{1,2}:\d{2}\b/.test(txt) && f.querySelector("[aria-label*='delete' i], [aria-label*='cancel' i], [data-icon*='delete'], [data-icon*='trash']");
  if (!rec) return false;
  const del = f.querySelector("[aria-label*='delete' i], [aria-label*='cancel' i]") ||
              (f.querySelector("[data-icon*='delete'], [data-icon*='trash']") || {}).closest?.('[role=button], button');
  if (del) { del.click(); return true; }
  return false;
}
"""


async def _cancel_recording(page):
    try:
        if await page.evaluate(_RECORDING_JS):
            WA.log("A voice recording had started in the chat — cancelled it (nothing was sent).", "warn")
            await page.wait_for_timeout(500)
    except Exception:
        pass


async def _preview(page, timeout_ms=20000):
    """Waits for the send preview. Returns (Send button point | None, message box point | None, how)."""
    deadline = time.time() + timeout_ms / 1000
    while True:
        r = await page.evaluate(_PREVIEW_JS, [""])
        if r["open"] or time.time() >= deadline:
            return r["send"], r["box"], r["how"]
        await page.wait_for_timeout(400)


async def _tap(page, pt):
    await page.mouse.click(pt["x"], pt["y"])


async def _send_files(page, files, caption, which="photos", prog=None):
    """Attach (photos or PDF documents) and send, in as many messages as WhatsApp needs.
    prog (a dict) remembers how many already went, so a retry carries on instead of sending them twice."""
    prog = prog if prog is not None else {}
    i = prog.get("i", 0)
    first = i == 0
    what = "images" if which == "photos" else "PDF(s)"
    while i < len(files):
        st = {"pressed": False, "n": 1}
        try:
            await _send_batch(page, files, i, caption, which, first, what, st)
        except WAError:
            raise
        except Exception as e:
            if not _reloaded(e):
                raise
            if not st["pressed"]:          # nothing was handed to WhatsApp yet
                await _after_reload(page, "before Send")
                raise WAError(f"WhatsApp Web reloaded itself before Chimera could press Send — these {what} were not "
                              "sent. Send again.") from e
            await _after_reload(page, "right after Send")     # they're in WhatsApp's queue: let them go
            if not await _wait_sent(page, BT.settings()["wa_upload_wait_s"]):
                raise WAPending(f"WhatsApp Web reloaded itself after Send and the {what} are still uploading — WhatsApp "
                                "finishes them when it can. Chimera won't send them again. Check the chat.")
        i += st["n"]
        prog["i"] = i
        first = False


async def _send_batch(page, files, i, caption, which, first, what, st):
    """One message's worth of files: attach, caption, Send, wait until it went. st gets pressed / n."""
    n = await _attach(page, files[i:], which)
    st["n"] = n
    if n < len(files) - i and first:
        WA.log(f"WhatsApp took one file at a time here — sending {len(files)} {what} one by one.")
    send, box, how = await _preview(page)
    if send is None and box is None:
        shot = await _shot(page, "no_preview")
        dump = await _dump_page(page, "no_preview")
        raise WAError("WhatsApp didn't open the send preview." + (f" Screenshot: {shot}" if shot else "")
                      + (f" Page details: {dump}" if dump else ""))
    _at("sending from WhatsApp's preview")
    await page.wait_for_timeout(600)               # let the preview settle
    if caption and first:
        send, box, how = await _preview(page, 3000)
        if box is not None:
            await _tap(page, box)
            await page.keyboard.insert_text(caption)   # in one go (WhatsApp redraws while typing)
            await page.wait_for_timeout(300)
    send, box, how = await _preview(page, 3000)   # positions fresh, right before sending
    st["pressed"] = True
    _touch()                                       # from here on this chat is checked before WhatsApp closes
    if send is not None:
        WA.log(f"Pressing Send ({how}).")
        await _tap(page, send)                     # the green Send button
    elif box is not None:
        await _tap(page, box)
        await page.keyboard.press("Enter")
    await page.wait_for_timeout(1500)
    still_send, box2, _h = await _preview(page, 1500)
    if still_send is not None or box2 is not None:     # preview still open: try the other way once
        await page.evaluate(_PREVIEW_JS, ["click-send"])
        await page.wait_for_timeout(1500)
        still_send, box2, _h = await _preview(page, 1500)
        if box2 is not None:
            await _tap(page, box2)
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(1500)
        still_send, box2, _h = await _preview(page, 1500)
        if still_send is not None or box2 is not None:
            await _cancel_recording(page)
            shot = await _shot(page, "send_button")
            dump = await _dump_page(page, "send_button")
            raise WAError(f"The preview opened but pressing Send didn't send it (found Send by {how})."
                          + (f" Screenshot: {shot}" if shot else "") + (f" Page details: {dump}" if dump else ""))
    await _cancel_recording(page)
    up = BT.settings()["wa_upload_wait_s"]
    if not await _wait_sent(page, up):               # images upload first — give them longer
        raise WAPending(f"The images were handed to WhatsApp but were still uploading after {up // 60} min "
                        f"{up % 60:02d} s (slow connection?). WhatsApp finishes them when it can — Chimera won't send "
                        "them again. Check the chat. (Settings › Network & Data › Wait times sets how long to wait.)")


async def _send_images(page, files, caption):
    await _send_files(page, files, caption, "photos")


async def _send_text(page, text, what="The test message"):
    box = await _first(page, SEL_COMPOSE, 20000)
    if box is None:
        raise WAError("Couldn't find the message box.")
    await _click(box, "the message box")
    for k, line in enumerate(text.split("\n")):     # Shift+Enter keeps a multi-line message in one message
        if k:
            await page.keyboard.press("Shift+Enter")
        if line:
            await box.type(line, delay=12)
    await page.keyboard.press("Enter")
    _touch()
    if not await _wait_sent(page, BT.seconds(150)):
        raise WAPending(f"{what} was handed to WhatsApp but still shows the clock after 2½ minutes (no internet on this "
                        "PC or WhatsApp is slow). WhatsApp sends it when the connection comes back — Chimera won't send "
                        "it again, so it isn't sent twice.")


async def _session(action, headless, fn, link_timeout=180):
    _STEP["name"] = "opening WhatsApp"
    await asyncio.to_thread(_lock_profile)
    try:
        return await _session_locked(action, headless, fn, link_timeout)
    finally:
        _unlock_profile()


def _closed_error(e):
    return "has been closed" in str(e) or "Target closed" in str(e)


async def _session_locked(action, headless, fn, link_timeout):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        for attempt in (1, 2):
            _TOUCHED["chats"] = []
            _HANDED["chats"] = set()
            _CUR["chat"] = None
            ctx = await _open(p, headless)
            _ACTIVE.update(loop=asyncio.get_running_loop(), ctx=ctx, stopped=False)
            opened = False
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                WA.log("Opening WhatsApp Web…" if attempt == 1 else "Opening WhatsApp Web again…")
                await page.goto(WA_URL, wait_until="domcontentloaded", timeout=120000)
                st = await _state(page, BT.seconds(150))   # WhatsApp Web loads its chats slowly on a slow connection
                if st == "qr":
                    if action != "link":
                        raise WAError("WhatsApp isn't linked yet (or was logged out). Use 'Link WhatsApp' and scan "
                                      "the QR code.")
                    WA.log("Scan the QR code with WhatsApp on your phone: Settings → Linked devices → Link a device.")
                    st = await _state(page, link_timeout, ready_only=True)
                if st != "ready":
                    shot = await _shot(page, "not_ready")
                    raise WAError("WhatsApp Web didn't finish loading." + (f" Screenshot: {shot}" if shot else ""))
                opened = True
                await page.wait_for_timeout(1500)
                res = await fn(page)
                fin = await _finish_sending(page)    # every chat sent to: nothing still uploading
                if fin["pending"]:                   # rep attendance, reminders, tests: finish them later too
                    _set_status(None, fin["pending"], "pending",
                                f"(still uploading — WhatsApp is opened again in {FINISH_RETRY_S // 60} min to finish it)")
                    _schedule_finish(fin["pending"])
                    _HANDED["chats"].update(fin["pending"])
                return res
            except Exception as e:
                # Something went wrong mid-send: don't close the browser on top of a message that's still going
                if opened and not _closed_error(e) and not _ACTIVE.get("stopped"):
                    try:
                        await _finish_sending(page)
                    except Exception:
                        await _let_queue_finish(page)
                # The WhatsApp window closed by itself while it was still loading (nothing sent yet): open it
                # once more instead of failing the whole send. Not when the user pressed Stop.
                if attempt == 1 and not opened and _closed_error(e) and not _ACTIVE.get("stopped"):
                    WA.log("The WhatsApp window closed while it was loading (nothing was sent) — opening it again.",
                           "warn")
                    continue
                if _closed_error(e) and not _ACTIVE.get("stopped"):
                    raise WAError("The WhatsApp window closed by itself" + (" while loading" if not opened else "")
                                  + ". If you closed it, that's expected; otherwise try again — Chimera won't "
                                  "re-send messages that already went.") from e
                raise
            finally:
                _ACTIVE.update(loop=None, ctx=None)
                try:
                    await ctx.close()
                except Exception:
                    pass


async def _finish_sending(page):
    """Before WhatsApp closes: every chat a message went to in this session is opened again and checked. While
    any of them still shows the clock (uploading), WhatsApp stays open — closing it stops the upload half-way,
    and the reports would only arrive the next time WhatsApp is opened. Waits as long as uploads keep moving;
    gives up only when nothing has moved for the upload wait (Settings › Network & Data), or after an hour —
    then it opens WhatsApp again a few minutes later to finish. Returns {pending: [...], failed: [...]}."""
    chats = list(_TOUCHED["chats"])
    if not chats:
        listed, unnamed = await _list_clocks(page)
        if not listed and not unnamed:
            await _let_queue_finish(page)
            return {"pending": [], "failed": []}
        chats = listed                     # nothing sent this time, but an earlier message is still going out
    limit = max(BT.settings()["wa_upload_wait_s"], FINAL_IDLE_MIN_S)
    WA.log(f"Checking that everything has gone out in {len(chats)} chat(s) before closing WhatsApp…")
    pending, failed, told = list(chats), [], False
    started = moved = time.time()
    last_left = None
    while True:
        still = []
        # The chat list too: a clock there is a message still going out — also one from an earlier send that
        # WhatsApp only resumed now. Those chats are checked as well, and WhatsApp stays open for them.
        listed, unnamed = await _list_clocks(page)
        for chat in listed:
            if chat not in pending:
                pending.append(chat)
                WA.log(f"{chat}: the chat list shows a message still sending (clock) — waiting for it too.", "warn")
        for chat in pending:
            if _ACTIVE.get("stopped"):
                return {"pending": pending, "failed": failed}
            try:
                await _open_chat(page, chat)
                await page.wait_for_timeout(1500)
                clocks = await page.locator(SEL_PENDING).count()
                bad = await page.locator(SEL_FAILED).count()
            except Exception as e:
                if _closed_error(e):
                    raise
                if _reloaded(e):
                    await _after_reload(page, "while checking the chats")
                WA.log(f"{chat}: couldn't open it to check ({str(e).splitlines()[0][:90]}) — checking again.", "warn")
                clocks, bad = 1, 0
            if bad and chat not in failed:
                failed.append(chat)
                WA.log(f"{chat}: WhatsApp shows a message that failed (red !). Resend it from the Activity Monitor, "
                       "or tap the ! in WhatsApp.", "error")
            if clocks:
                still.append((chat, clocks))
        if not still:
            await page.keyboard.press("Escape")             # back to the full chat list for one last look
            await page.wait_for_timeout(1000)
            listed, unnamed = await _list_clocks(page)
            if not listed and not unnamed:
                WA.log(f"Everything has gone out ({len(pending)} chat(s) checked, no clock anywhere in the chat "
                       "list) — closing WhatsApp.")
                return {"pending": [], "failed": failed}
            still = [(c, 1) for c in listed] + ([("a chat in the list", unnamed)] if unnamed else [])
            for c in listed:
                if c not in pending:
                    pending.append(c)
        left = sum(n for _c, n in still)
        if last_left is None or left < last_left:       # something went: count the wait from now
            moved, last_left = time.time(), left
        pending = [c for c, _n in still if c != "a chat in the list"]
        names = ", ".join(c for c, _n in still)
        if time.time() - moved > limit or time.time() - started > 3600:
            WA.log(f"Still uploading to {names}, and nothing has moved for {int(time.time() - moved)} s. WhatsApp "
                   f"finishes it the next time it's open — Chimera opens WhatsApp again in "
                   f"{FINISH_RETRY_S // 60} minutes to let it finish.", "error")
            return {"pending": pending, "failed": failed}
        if not told:
            WA.log(f"Still sending to {names} (clock icon) — keeping WhatsApp open until it has all gone. "
                   "Nothing is closed half-way.", "warn")
            told = True
        await page.wait_for_timeout(5000)


async def _list_clocks(page):
    """Chats whose chat-list row shows the clock: ([names], how many clocks had no readable name)."""
    try:
        got = await page.evaluate(_LIST_CLOCKS_JS, SEL_PENDING_LIST)
    except Exception as e:
        if _closed_error(e):
            raise
        return [], 0
    names = []
    for n in got:
        if n and n not in names and n not in _HANDED["chats"]:
            names.append(n)
    return names, sum(1 for n in got if not n)


def _set_status(run_id, chats, status, note):
    """Updates the newest delivery row of each chat (this report run; or, without one, from the last 2 hours)."""
    conn = db.get_connection()
    try:
        for chat in chats:
            if run_id is not None:
                r = conn.execute("SELECT id, message FROM wa_deliveries WHERE report_run_id=? AND chat_name=? "
                                 "ORDER BY id DESC LIMIT 1", (run_id, chat)).fetchone()
            else:
                since = (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")
                r = conn.execute("SELECT id, message FROM wa_deliveries WHERE chat_name=? AND sent_at >= ? "
                                 "ORDER BY id DESC LIMIT 1", (chat, since)).fetchone()
            if r:
                conn.execute("UPDATE wa_deliveries SET status=?, message=? WHERE id=?",
                             (status, ((r[1] or "") + " " + note).strip(), r[0]))
        conn.commit()
    finally:
        conn.close()


def _schedule_finish(chats, run_id=None, tries=1):
    """Some uploads were still going when Chimera had to close WhatsApp: open it again in a few minutes (hidden)
    and wait until they've gone. Up to FINISH_TRIES times; skipped while WhatsApp is busy (it then finishes
    them itself, because WhatsApp Web always resumes its queue when it opens)."""
    def go():
        if not WA.start("finish"):
            if tries < FINISH_TRIES:
                _schedule_finish(chats, run_id, tries + 1)
            return

        async def fn(page):
            _TOUCHED["chats"] = list(chats)
            WA.log(f"Opening WhatsApp again so the upload to {', '.join(chats)} can finish (try {tries}).")
            r = await _finish_sending(page)
            done = [c for c in chats if c not in r["pending"]]
            if done:
                _set_status(run_id, done, "sent", "(finished uploading when WhatsApp was opened again)")
            if r["pending"] and tries < FINISH_TRIES:
                _schedule_finish(r["pending"], run_id, tries + 1)
            _HANDED["chats"].update(r["pending"])     # the session's last check doesn't start over on them
            _TOUCHED["chats"] = []
            return {"ok": not r["pending"], "message": "All uploads finished." if not r["pending"] else
                    f"Still uploading to {', '.join(r['pending'])}."}
        _run("finish", True, fn)
    t = threading.Timer(FINISH_RETRY_S, go)
    t.daemon = True
    t.start()


async def _let_queue_finish(page, max_s=None):
    """Before closing the browser: if a message in the open chat still shows the clock, give it time to go —
    closing now would leave it stuck until WhatsApp Web is next opened (that is what made messages arrive late)."""
    try:
        if await page.locator(SEL_PENDING_ANY).count():
            WA.log("A message is still waiting to go (clock icon) — keeping WhatsApp open a little longer so it "
                   "isn't left stuck.", "warn")
            deadline = time.time() + (max_s or BT.settings()["wa_upload_wait_s"])
            while time.time() < deadline and await page.locator(SEL_PENDING_ANY).count():
                await page.wait_for_timeout(1000)
            if await page.locator(SEL_PENDING_ANY).count():
                WA.log("Still waiting after a while — WhatsApp sends it the next time it's open.", "warn")
    except Exception:
        pass


def _run(action, headless, fn):
    BT.set_logger(WA.log)
    try:
        res = asyncio.run(_session(action, headless, fn))
        WA.finish(res)
        return res
    except WAError as e:
        WA.log(str(e), "error")
        res = {"ok": False, "message": str(e)}
        WA.finish(res)
        return res
    except Exception as e:
        msg = (f"Stopped while {_STEP['name']}: " if _STEP["name"] else "") + str(e).splitlines()[0][:300]
        WA.log(msg, "error")
        res = {"ok": False, "message": f"WhatsApp error: {msg}"}
        WA.finish(res)
        return res


# ===========================================================================
# Public actions (each runs in a background thread; UI polls WA.snapshot())
# ===========================================================================
def _start(action, target):
    if not WA.start(action):
        return {"ok": False, "message": "WhatsApp is busy with another task."}
    threading.Thread(target=target, daemon=True, name=f"wa-{action}").start()
    return {"ok": True, "message": "Started."}


def link_whatsapp():
    async def fn(page):
        _save_chats(await _read_chats(page))
        WA.log("WhatsApp is linked. Chimera will stay signed in.")
        return {"ok": True, "message": "WhatsApp linked."}
    return _start("link", lambda: _run("link", False, fn))


AVATAR_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "data", "wa_avatars")

_CHAT_ROWS_JS = r"""
(token) => {
  // Each visible chat row: name (first title in the row), the time, the last-message
  // preview, unread count, and whether it has a photo (marked so Python can snap it).
  const pane = document.querySelector('#pane-side'); if (!pane) return [];
  let rows = [...pane.querySelectorAll("[role=listitem], [role=row]")];
  if (!rows.length) rows = [...new Set([...pane.querySelectorAll('span[title]')].map(s =>
      s.closest('div[tabindex], [aria-selected]') || s.parentElement))];
  const TIME = /^(\d{1,2}[:.]\d{2}(\s?[ap]\.?m\.?)?|yesterday|today|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{1,2}\/\d{1,2}\/\d{2,4})$/i;
  const out = [];
  rows.forEach((r, k) => {
    const t = r.querySelector('span[title]'); if (!t) return;
    const name = (t.getAttribute('title') || '').trim(); if (!name) return;
    const lines = (r.innerText || '').split('\n').map(x => x.trim()).filter(Boolean);
    let time = '', unread = '';
    const rest = [];
    let skippedName = false;
    for (const l of lines) {
      if (!skippedName && l === name) { skippedName = true; continue; }
      if (!time && TIME.test(l)) { time = l; continue; }
      rest.push(l);
    }
    const ub = r.querySelector('[aria-label*="unread" i]');
    if (ub && /\d/.test(ub.textContent || ub.getAttribute('aria-label'))) unread = ((ub.textContent || '').match(/\d+/) || (ub.getAttribute('aria-label').match(/\d+/)) || [''])[0];
    if (rest.length && /^\d{1,4}$/.test(rest[rest.length - 1])) { const u = rest.pop(); unread = unread || u; }
    let preview = rest.join(' ').replace(/\s+/g, ' ').trim();
    if (unread && ub && preview.endsWith(unread) && !/\s\d+$/.test(preview)) preview = preview.slice(0, -unread.length).trim();
    const titles = [...r.querySelectorAll('span[title]')].map(s => s.getAttribute('title')).filter(x => x && x !== name && !TIME.test(x));
    if (!preview && titles.length) preview = titles[0];
    const icons = [...r.querySelectorAll('[data-icon]')].map(e => e.getAttribute('data-icon'));
    const img = [...r.querySelectorAll('img')].find(im => im.complete && im.naturalWidth > 8 && im.getBoundingClientRect().width >= 24);
    if (img) img.setAttribute('data-chimera-av', token + '-' + k);
    out.push({name, time, unread, preview: preview.slice(0, 120), av: img ? token + '-' + k : '',
              group: icons.some(x => /default-group|group/i.test(x || '')),
              icon: (icons.find(x => /status-(image|video|vcard|document|ptt|location|sticker|gif)|call|missed|mic|camera|photo|video|document/i.test(x || '')) || '')});
  });
  return out;
}
"""


def _avatar_path(name):
    import hashlib
    return os.path.join(AVATAR_DIR, hashlib.sha1(name.encode("utf-8")).hexdigest()[:16] + ".jpg")


async def _read_chats(page, scrolls=12):
    """Chat list as WhatsApp shows it: [{name, time, preview, unread, group, icon, avatar}]."""
    os.makedirs(AVATAR_DIR, exist_ok=True)
    chats, seen = [], set()
    pane = page.locator("#pane-side")
    for n in range(scrolls):
        token = f"c{n}{uuid.uuid4().hex[:4]}"
        try:
            found = await page.evaluate(_CHAT_ROWS_JS, token)
        except Exception:
            found = []
        for c in found:
            name = c["name"]
            if name in seen or re.match(r"^\d{1,2}:\d{2}", name):
                continue
            seen.add(name)
            avatar = ""
            if c.get("av"):
                try:
                    el = page.locator(f"img[data-chimera-av='{c['av']}']").first
                    path = _avatar_path(name)
                    await el.screenshot(path=path, type="jpeg", quality=80, timeout=2500)
                    avatar = path
                except Exception:
                    avatar = _avatar_path(name) if os.path.exists(_avatar_path(name)) else ""
            chats.append({"name": name, "time": c.get("time", ""), "preview": c.get("preview", ""),
                          "unread": c.get("unread", ""), "group": bool(c.get("group")), "icon": c.get("icon", ""),
                          "avatar": avatar})
        if await pane.count():
            await pane.evaluate("el => el.scrollBy(0, el.clientHeight)")
        await page.wait_for_timeout(400)
    return chats[:400]


def _save_chats(chats):
    AS.save_automation_settings({"wa_chats_cache": json.dumps(chats)})


def cached_chats():
    """Chat info from the last read; older Chimera versions cached names only."""
    try:
        raw = json.loads(AS.get_automation_settings()["wa_chats_cache"] or "[]")
    except ValueError:
        raw = []
    out = []
    for c in raw:
        if isinstance(c, str):
            c = {"name": c}
        if isinstance(c, dict) and c.get("name"):
            out.append({"name": c["name"], "time": c.get("time", ""), "preview": c.get("preview", ""),
                        "unread": c.get("unread", ""), "group": bool(c.get("group")), "icon": c.get("icon", ""),
                        "avatar": c.get("avatar", "")})
    return out


def load_chats():
    def go():
        s = AS.get_automation_settings()

        async def fn(page):
            chats = await _read_chats(page)
            _save_chats(chats)
            pics = sum(1 for c in chats if c["avatar"])
            WA.log(f"Found {len(chats)} chats ({pics} with a profile photo).")
            return {"ok": True, "message": f"Found {len(chats)} chats.", "chats": [c["name"] for c in chats]}
        _run("chats", s["wa_show_browser"] != "1", fn)
    return _start("chats", go)


def send_test(chat_name):
    def go():
        s = AS.get_automation_settings()

        async def fn(page):
            await _open_chat(page, chat_name)
            await _send_text(page, f"Chimera test message ({datetime.now():%Y-%m-%d %H:%M}) — WhatsApp delivery works.")
            _log_delivery(None, chat_name, 0, "sent", "Test message")
            WA.log(f"Test message sent to {chat_name}.")
            return {"ok": True, "message": f"Test message sent to {chat_name}."}
        _run("test", s["wa_show_browser"] != "1", fn)
    return _start("test", go)


BUSY_MSG = "WhatsApp is busy with another task."


def _skip_reason(item, run):
    in_run = {r["kind"] for r in run["summary"].get("reports", []) if r.get("ok")}
    want = [k for k in item.get("rule_kinds", []) if k in KIND_ORDER]
    lbl = lambda ks: ", ".join(report_pipeline.REPORT_LABELS.get(k, k) for k in ks) or "none"
    normal = not (set(want) & in_run)
    return normal, (f"Nothing to send — this chat gets {lbl(want)}; this run has "
                    f"{lbl(sorted(in_run, key=lambda k: KIND_ORDER.index(k) if k in KIND_ORDER else 9))}"
                    + (" (normal — nothing for it in this run)." if normal
                       else " — but none of its manager groups' pages matched (check the chat's rule)."))


async def _deliver_item(page, item):
    """Everything for one chat. Picks up where an earlier try stopped: what already went isn't sent again."""
    tr, done, prog = item["_trace"], item["_done"], item["_prog"]
    await _reset_screen(page)
    await _open_chat(page, item["chat_name"])
    if item.get("pre_message") and "pre" not in done:          # the group's own message, right before its reports
        await _send_text(page, item["pre_message"], "The message before the reports")
        done.add("pre")
        WA.log(f"{item['chat_name']}: sent the message before the reports.")
    for bi, bt in enumerate(item.get("batches") or []):        # SKU, then Pivot, then Hourly
        for k in range(0, len(bt["files"]), BATCH):
            key = f"b{bi}_{k}"
            if key in done:
                continue
            chunk = bt["files"][k:k + BATCH]
            p = prog.setdefault(key, {})
            before = p.get("i", 0)
            try:
                await _send_files(page, chunk, bt["caption"] if k == 0 else "", "photos", p)
            finally:
                tr.sent_files += p.get("i", 0) - before
            done.add(key)
            WA.log(f"{item['chat_name']}: sent {len(chunk)} {bt['label']} image(s) ({item.get('orientation', 'portrait')}).")
    pdfs = item.get("pdfs") or []
    if pdfs and "pdf" not in done:
        p = prog.setdefault("pdf", {})
        before = p.get("i", 0)
        try:
            await _send_files(page, pdfs, "" if item["files"] else item["caption"], "document", p)
        finally:
            tr.sent_files += p.get("i", 0) - before
        done.add("pdf")
        WA.log(f"{item['chat_name']}: sent {len(pdfs)} PDF(s) (Document).")


def _short(msg):
    """The error without file paths (they're in Details as buttons)."""
    msg = re.sub(r"\s*\(?(Screenshot|Page details)(?: saved)?:\s*[^)]*?\.(png|txt)\)?", "", msg or "")
    msg = re.sub(r"\s*\([A-Za-z]:\\[^)]*\.(png|txt)\)", "", msg)
    return msg.strip()


def deliver_run(report_run_id, rule_ids=None, wait=False, retry_of=None):
    """Sends a saved report run to every enabled rule (or just rule_ids).
    Every chat gets up to 'WhatsApp tries per chat' tries: the ones that fail are tried again after the others,
    on a freshly reloaded WhatsApp Web, carrying on from what already went (nothing is sent twice).
    retry_of = {chat name: failed delivery id} when this is a resend from the Activity Monitor."""
    run = report_pipeline.get_run(report_run_id)
    if not run:
        return {"ok": False, "message": "That report run no longer exists."}
    if run["status"] == "pending_review":
        return {"ok": False, "message": "Save (approve) the preview before sending it."}
    rules = [r for r in daily_rules(enabled_only=not rule_ids) if not rule_ids or r["id"] in rule_ids]
    if not rules:
        return {"ok": False, "message": "No WhatsApp delivery rules send the daily reports (SKU / Pivot / Hourly)."}
    plan = [p for p in plan_delivery(run, rules)]
    retry_of = retry_of or {}
    styles_built = sorted({o["style"] for rep in run["summary"].get("reports", []) for o in rep.get("outputs", [])})
    _wa = AS.get_automation_settings()["wa_style"]
    used = _wa if _wa in styles_built else (styles_built[0] if styles_built else "?")
    if not any(p["files"] or p.get("pdfs") for p in plan):
        built = sum(len(r.get("images") or []) for r in run["summary"].get("reports", []))
        return {"ok": False, "message": ("No WhatsApp images were made for this run — install the missing package: "
                                         "py -m pip install -r requirements.txt, then build the reports again.")
                if not built else
                "None of the built pages match your delivery rules (check each rule's reports and manager groups)."}
    labels = ", ".join(r.get("label") or r["kind"] for r in run["summary"].get("reports", []) if r.get("ok"))

    def go():
        s = AS.get_automation_settings()
        tries_max = max(1, min(4, int(s.get("wa_attempts") or 3)))

        async def fn(page):
            sent, failed, pending = 0, 0, 0
            WA.log(f"Sending the {used} reports (built: {', '.join(styles_built) or 'none'}"
                   + ("; choose which in WhatsApp › Sending options" if len(styles_built) > 1 else "") + ").")
            WA.log(f"Wait times: {BT.describe()}; uploads up to {BT.settings()['wa_upload_wait_s']} s; "
                   f"up to {tries_max} tr{'y' if tries_max == 1 else 'ies'} per chat.")
            todo = []
            _PASTE_FIRST.clear()
            for item in plan:
                chat = item["chat_name"]
                pdfs = item.get("pdfs") or []
                planned = len(item["files"]) + len(pdfs)
                if not planned:
                    normal, why = _skip_reason(item, run)
                    _log_delivery(report_run_id, chat, 0, "skipped", why, planned=0, retry_of=retry_of.get(chat))
                    WA.log(f"{chat}: skipped — {why}")
                    continue
                missing = [f for f in item["files"] + pdfs if not os.path.exists(f)]
                if missing:
                    _log_delivery(report_run_id, chat, 0, "failed",
                                  f"Report files are missing on disk ({len(missing)} of {planned}) — build the reports "
                                  "again.", planned=planned, retry_of=retry_of.get(chat))
                    failed += 1
                    continue
                item.update(_trace=_Trace(chat, planned, report_run_id), _done=set(), _prog={})
                todo.append(item)
            for attempt in range(1, tries_max + 1):
                if not todo:
                    break
                if attempt > 1:
                    WA.log(f"Trying the {len(todo)} chat(s) that didn't go through again (try {attempt} of {tries_max}) — "
                           "reloading WhatsApp Web first. What already went isn't sent again.", "warn")
                    try:
                        await _fresh_page(page)
                    except WAError as e:
                        WA.log(str(e), "error")
                        break
                again = []
                for item in todo:
                    await WA.checkpoint()
                    chat, tr = item["chat_name"], item["_trace"]
                    tr.attempt(attempt, "" if attempt == 1 else "after a reload")
                    _TRACE["t"] = tr
                    try:
                        WA.log(f"Opening '{chat}'…" + (f" (try {attempt})" if attempt > 1 else ""))
                        await _deliver_item(page, item)
                        tr.end("sent")
                        _log_delivery(report_run_id, chat, tr.sent_files, "sent",
                                      (f"Message first: “{item['pre_message'][:120]}{'…' if len(item['pre_message']) > 120 else ''}” · "
                                       if item.get("pre_message") else "") + labels + f" — {run['report_date']}"
                                      + (f" (went on try {attempt})" if attempt > 1 else ""),
                                      detail=tr.json(), planned=tr.planned, retry_of=retry_of.get(chat))
                        sent += 1
                    except WAPending as e:            # handed to WhatsApp, still uploading: never send again
                        tr.end("uploading", str(e))
                        _log_delivery(report_run_id, chat, tr.sent_files, "pending", _short(str(e)),
                                      detail=tr.json(), planned=tr.planned, retry_of=retry_of.get(chat))
                        WA.log(f"{chat}: {e}", "warn")
                        pending += 1
                    except Exception as e:
                        if _ACTIVE.get("stopped") or _closed_error(e):
                            tr.end("stopped", str(e).splitlines()[0][:200])
                            raise
                        await _shot(page, "send_failed")
                        msg = str(e) if isinstance(e, WAError) else \
                            f"Stopped while {_STEP['name'] or 'working in WhatsApp'}: {str(e).splitlines()[0][:160]}"
                        tr.end("failed", msg)
                        last = attempt >= tries_max
                        WA.log(f"{chat}: {_short(msg)}" + ("" if last else " — will try again after the other chats."),
                               "error" if last else "warn")
                        if last:
                            _log_delivery(report_run_id, chat, tr.sent_files, "failed", _short(msg),
                                          detail=tr.json(), planned=tr.planned, retry_of=retry_of.get(chat))
                            failed += 1
                        else:
                            again.append(item)
                        await _reset_screen(page)
                    finally:
                        _TRACE["t"] = None
                todo = again
            fin = await _finish_sending(page)         # nothing still uploading before the result is written
            done_late = [c for c in _TOUCHED["chats"] if c not in fin["pending"]]
            if done_late:
                conn = db.get_connection()
                late = [c for c in done_late if conn.execute(
                    "SELECT status FROM wa_deliveries WHERE report_run_id=? AND chat_name=? ORDER BY id DESC LIMIT 1",
                    (report_run_id, c)).fetchone() in (("pending",),)]
                conn.close()
                if late:
                    _set_status(report_run_id, late, "sent", "(finished uploading before WhatsApp closed)")
                    pending -= len(late)
                    sent += len(late)
            if fin["pending"]:
                _set_status(report_run_id, fin["pending"], "pending",
                            f"(still uploading when Chimera had to stop waiting — WhatsApp is opened again in "
                            f"{FINISH_RETRY_S // 60} min to finish it)")
                _schedule_finish(fin["pending"], report_run_id)
                _HANDED["chats"].update(fin["pending"])
            _TOUCHED["chats"] = []                    # checked: the session's own check has nothing left to do
            for item in todo:                         # tries left over (WhatsApp didn't come back after a reload)
                tr = item["_trace"]
                _log_delivery(report_run_id, item["chat_name"], tr.sent_files, "failed",
                              _short((tr.tries[-1]["error"] if tr.tries else "") or "Not sent — WhatsApp Web didn't come back."),
                              detail=tr.json(), planned=tr.planned, retry_of=retry_of.get(item["chat_name"]))
                failed += 1
            msg = f"Sent to {sent} chat(s)" + (f", {failed} failed" if failed else "") + \
                  (f", {pending} still uploading" if pending else "") + "."
            try:
                import desktop_notify
                desktop_notify.event("failed" if failed else "finished", "whatsapp",
                                     f"WhatsApp — reports for {run['report_date']}",
                                     msg + (" Open the Activity Monitor to resend." if failed else ""), action="activity")
            except Exception:
                pass
            return {"ok": failed == 0 and sent + pending > 0, "message": msg, "sent": sent, "failed": failed,
                    "pending": pending}
        return _run("send", s["wa_show_browser"] != "1", fn)

    if wait:
        if not WA.start("send"):
            return {"ok": False, "message": BUSY_MSG}
        return go()
    return _start("send", go)


def resend(delivery_ids):
    """Activity Monitor › Resend: sends the report run again to just the chats whose delivery failed —
    the same built files, nothing rebuilt. Runs in the background; waits its turn if WhatsApp is busy."""
    ids = [int(x) for x in delivery_ids or []]
    if not ids:
        return {"ok": False, "message": "Nothing chosen to resend."}
    conn = db.get_connection()
    rows = conn.execute(f"SELECT id, report_run_id, chat_name, status FROM wa_deliveries WHERE id IN "
                        f"({','.join('?' * len(ids))})", ids).fetchall()
    conn.close()
    groups, skipped = {}, []
    for did, rid, chat, status in rows:
        if rid is None:
            skipped.append(chat)                       # rep attendance / reminder / test — resend from their screen
            continue
        groups.setdefault(rid, {})[chat] = did
    if not groups:
        return {"ok": False, "message": "These aren't report deliveries — resend rep attendance from Rep Attendance "
                                        "and reminders from WhatsApp › Reminders."}
    rules = list_rules()
    plan = []
    for rid, chats in groups.items():
        rule_ids = [r["id"] for r in rules if r["chat_name"] in chats and any(k in report_pipeline.REPORT_KINDS
                                                                              for k in r["kinds"])]
        lost = [c for c in chats if not any(r["chat_name"] == c for r in rules)]
        if rule_ids:
            plan.append((rid, rule_ids, chats))
        skipped += lost
    if not plan:
        return {"ok": False, "message": "Those chats no longer have a WhatsApp delivery rule."}

    def worker():
        for rid, rule_ids, chats in plan:
            deadline = time.time() + 20 * 60
            while True:
                r = deliver_run(rid, rule_ids, wait=True, retry_of=chats)
                if r.get("message") != BUSY_MSG or time.time() > deadline:
                    break
                time.sleep(5)                         # another WhatsApp task is running: wait for it
    threading.Thread(target=worker, daemon=True, name="wa-resend").start()
    n = sum(len(c) for _r, _i, c in plan)
    return {"ok": True, "message": f"Resending to {n} chat(s)" + (f" from {len(plan)} report runs" if len(plan) > 1 else "")
            + " — watch it in WhatsApp › Live, or refresh the Activity Monitor when it's done."
            + (f" Not resent (no rule any more, or not a report): {', '.join(skipped)}." if skipped else ""),
            "chats": n}


def linked_status():
    exists = os.path.isdir(PROFILE_DIR) and any(os.scandir(PROFILE_DIR))
    return {"profile_exists": exists, "chats": [c["name"] for c in cached_chats()]}
