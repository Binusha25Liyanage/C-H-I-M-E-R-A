"""
bill_cancel_store.py
What Bill Cancellation keeps: its settings (set once on the Setup screen), every invoice photo found in the watched
WhatsApp groups (one row per photo, so a photo is read only once), the transcript of each scanned chat day (for the
chat beside the "Find requests" pop-up) and the runs.

A request (bc_requests.status):
  unread        a photo saved from WhatsApp, not read yet (or the reader couldn't be reached — tried again next run)
  not_invoice   a photo that isn't an invoice — kept so it isn't read again (and so a typed number can react to it)
  ready         an invoice photo with a cancel word: Chimera cancels it on the next run
  approval      waits for you: odd wording / no cancel word, or SFA's row didn't match the photo
  unreadable    an invoice photo whose number Chimera couldn't read: type it
  approved      you approved it (or typed its number): cancelled on the next run
  not_in_sfa    SFA's invoice list doesn't have it yet: the rep was asked to sync, it's tagged and checked every run
  cancelled     cancelled in SFA (Chimera) and reacted to
  already       SFA already had a delivery return for it — reacted to so nobody does it again
  others        someone on your "people who also cancel invoices" list reacted to it — left alone
  done_by_you   you had reacted to it yourself already — left alone
  dry_run       a dry run filled everything in SFA but didn't save
  skipped       you said it isn't a cancel request, or its territory is locked
  failed        something went wrong — the reason is kept; it's tried again on the next run
"""

import json
import re
from datetime import date, datetime, timedelta

import db

STATES = ("unread", "not_invoice", "ready", "approval", "unreadable", "approved", "not_in_sfa", "cancelled", "already",
          "others", "done_by_you", "dry_run", "skipped", "failed")
TO_CANCEL = ("ready", "approved", "dry_run", "failed")          # what a run sends to SFA
NEEDS_YOU = ("approval", "unreadable")
FINAL = ("cancelled", "already", "others", "done_by_you", "skipped", "not_invoice")

# WhatsApp's own quick reactions first (one click in the reaction tray), then a few others found by search
EMOJIS = [("👍", "thumbs up"), ("❤️", "red heart"), ("😂", "face with tears of joy"), ("😮", "face with open mouth"),
          ("😢", "crying face"), ("🙏", "folded hands"), ("✅", "check mark button"), ("👌", "ok hand"),
          ("✔️", "check mark")]
QUICK = ("👍", "❤️", "😂", "😮", "😢", "🙏")

BASE = "https://lakmee.salespro.lk"
DEFAULTS = {
    "chats": [],                        # WhatsApp groups watched by the automatic runs
    "trusted": [],                      # [{name, phone}] people who also cancel invoices
    "return_type": "Whole Invoice Based",
    "reason": "Wrong Billing",
    "options": {"return_types": [], "reasons": [], "read_at": ""},   # read from SFA (Setup › Read the options)
    "emoji": "👍",
    "reply_text": "Please Sync your Device. The invoice isn't synced to the SFA yet",
    "reply_once": True,
    "tag_days": 3,                      # keep checking tagged invoices this many days, then remind
    "every_photo": True,                 # every invoice photo in the groups is a cancel request (no cancel word needed)
    "cancel_words": ["cancel", "cancal", "cansel", "cancle", "කැන්සල්"],
    "dry_run": True,
    "check_amount": True,
    "skip_locked": True,
    "look_back_days": 0,                # SFA's Date From = the message's day minus this
    "invoice_url": BASE + "/it/invoice",
    "return_index_url": BASE + "/it/Invoice_Delivery_Return/index",
    "approval_url": BASE + "/it/Outlet/Approval/index",   # OUTLET ACTIVATION APPROVAL (for "Outlet is not approved")
    "approve_outlets": True,            # on "Outlet is not approved": Bulk Approve this month's pending outlets, try again
}
INV_RE = re.compile(r"^(?:[A-Z]{2,8}/)?INV(?:/\d{1,10}){3,7}$")     # INV/… or e.g. SMMT/INV/… (every invoice type)


def _now():
    return datetime.now().isoformat(timespec="seconds")


def init_schema():
    conn = db.get_connection()
    cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS bc_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bc_requests (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            msg_key       TEXT NOT NULL UNIQUE,         -- chat + WhatsApp's message id (or a typed number's own key)
            chat          TEXT NOT NULL DEFAULT '',
            data_id       TEXT NOT NULL DEFAULT '',     -- WhatsApp's message id, to find the photo again
            msg_date      TEXT NOT NULL DEFAULT '',     -- YYYY-MM-DD
            msg_time      TEXT NOT NULL DEFAULT '',     -- HH:MM
            sender        TEXT NOT NULL DEFAULT '',
            sender_phone  TEXT NOT NULL DEFAULT '',
            caption       TEXT NOT NULL DEFAULT '',     -- the photo's caption + the sender's next message(s)
            image_path    TEXT NOT NULL DEFAULT '',
            shot_path     TEXT NOT NULL DEFAULT '',     -- screenshot of the chat around it
            source        TEXT NOT NULL DEFAULT 'scan', -- scan | typed
            invoice_read  TEXT NOT NULL DEFAULT '',     -- as the reader saw it ('?' = not sure)
            invoice_no    TEXT NOT NULL DEFAULT '',     -- the number used in SFA
            photo_amount  TEXT NOT NULL DEFAULT '',
            photo_date    TEXT NOT NULL DEFAULT '',
            photo_customer TEXT NOT NULL DEFAULT '',
            territory_text TEXT NOT NULL DEFAULT '',    -- territory written with it (or typed)
            cancel_word   TEXT NOT NULL DEFAULT '',     -- the cancel word found ('' = none)
            status        TEXT NOT NULL DEFAULT 'ready',
            reason        TEXT NOT NULL DEFAULT '',
            approved      INTEGER NOT NULL DEFAULT 0,   -- you approved it (wording / mismatch accepted)
            reacted_by    TEXT NOT NULL DEFAULT '',     -- who had reacted when Chimera found it
            sfa_territory TEXT NOT NULL DEFAULT '',
            sfa_amount    TEXT NOT NULL DEFAULT '',
            sfa_customer  TEXT NOT NULL DEFAULT '',
            sfa_rep       TEXT NOT NULL DEFAULT '',
            sfa_return    TEXT NOT NULL DEFAULT '',     -- ON DELIVERY RETURN after cancelling (e.g. Whole Return)
            cancelled_at  TEXT NOT NULL DEFAULT '',
            reacted_at    TEXT NOT NULL DEFAULT '',
            replied_at    TEXT NOT NULL DEFAULT '',
            tagged        INTEGER NOT NULL DEFAULT 0,
            tag_since     TEXT NOT NULL DEFAULT '',
            last_checked  TEXT NOT NULL DEFAULT '',
            checks        INTEGER NOT NULL DEFAULT 0,
            reminded_on   TEXT NOT NULL DEFAULT '',
            run_id        INTEGER,
            created_at    TEXT NOT NULL,
            updated_at    TEXT NOT NULL
        )""")
    # every step of every invoice Chimera handled, never changed afterwards (Cancelled invoices tab + its report)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bc_history (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id  INTEGER NOT NULL,
            status      TEXT NOT NULL,
            invoice_no  TEXT NOT NULL DEFAULT '',
            reason      TEXT NOT NULL DEFAULT '',
            run_id      INTEGER,
            at          TEXT NOT NULL
        )""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_bc_history_req ON bc_history(request_id)")
    if not cur.execute("SELECT 1 FROM bc_history LIMIT 1").fetchone():     # the requests from before the history began
        cur.execute("INSERT INTO bc_history (request_id, status, invoice_no, reason, run_id, at) SELECT id, status, invoice_no, "
                    "reason, run_id, COALESCE(NULLIF(cancelled_at,''), updated_at) FROM bc_requests")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bc_messages (
            chat       TEXT NOT NULL,
            day        TEXT NOT NULL,
            data_id    TEXT NOT NULL,
            seq        INTEGER NOT NULL DEFAULT 0,
            msg_time   TEXT NOT NULL DEFAULT '',
            sender     TEXT NOT NULL DEFAULT '',
            outgoing   INTEGER NOT NULL DEFAULT 0,
            text       TEXT NOT NULL DEFAULT '',
            image_path TEXT NOT NULL DEFAULT '',
            reactions  TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (chat, day, data_id)
        )""")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bc_runs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at  TEXT NOT NULL,
            finished_at TEXT,
            trigger     TEXT NOT NULL DEFAULT 'manual',
            mode        TEXT NOT NULL DEFAULT 'auto',
            dry_run     INTEGER NOT NULL DEFAULT 1,
            status      TEXT NOT NULL DEFAULT 'running',
            message     TEXT NOT NULL DEFAULT '',
            log         TEXT NOT NULL DEFAULT ''
        )""")
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def settings():
    conn = db.get_connection()
    rows = dict(conn.execute("SELECT key, value FROM bc_settings").fetchall())
    conn.close()
    out = json.loads(json.dumps(DEFAULTS))
    for k, v in rows.items():
        if k in DEFAULTS:
            try:
                out[k] = json.loads(v)
            except ValueError:
                pass
    return out


def _clean_list(v, limit=40):
    seen, out = set(), []
    for x in v or []:
        x = re.sub(r"\s+", " ", str(x)).strip()
        if x and x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out[:limit]


def save_settings(values):
    """Validates and saves the keys given. -> (ok, message)."""
    clean = {}
    for k, v in (values or {}).items():
        if k not in DEFAULTS:
            continue
        if k in ("chats", "cancel_words"):
            v = _clean_list(v)
            if k == "cancel_words":
                v = [w.lower() for w in v]
        elif k == "trusted":
            out = []
            for t in v or []:
                name = re.sub(r"\s+", " ", str((t or {}).get("name", ""))).strip()
                phone = re.sub(r"[^\d+]", "", str((t or {}).get("phone", "")))
                if name or phone:
                    out.append({"name": name, "phone": phone})
            v = out[:40]
        elif k in ("dry_run", "check_amount", "skip_locked", "reply_once", "every_photo", "approve_outlets"):
            v = v in (True, 1, "1", "true", "on", "yes")
        elif k in ("tag_days", "look_back_days"):
            try:
                v = int(v)
            except (TypeError, ValueError):
                return False, f"{'Tag days' if k == 'tag_days' else 'Look back days'} must be a whole number."
            if not (0 <= v <= 30):
                return False, "Use 0 to 30 days."
        elif k == "emoji":
            v = str(v or "").strip()
            if not v or len(v) > 8:
                return False, "Pick one emoji for the reaction."
        elif k == "reply_text":
            v = str(v or "").strip()
            if not v:
                return False, "The reply message can't be empty."
            v = v[:500]
        elif k in ("return_type", "reason"):
            v = re.sub(r"\s+", " ", str(v or "")).strip()
            if not v:
                return False, ("Return Type" if k == "return_type" else "Reasons") + " can't be empty."
        elif k in ("invoice_url", "return_index_url", "approval_url"):
            v = str(v or "").strip()
            if not re.match(r"^https?://", v):
                return False, "Page addresses must start with http:// or https://."
        elif k == "options":
            v = {"return_types": _clean_list((v or {}).get("return_types")), "reasons": _clean_list((v or {}).get("reasons")),
                 "read_at": str((v or {}).get("read_at") or "")}
        clean[k] = v
    conn = db.get_connection()
    for k, v in clean.items():
        conn.execute("INSERT OR REPLACE INTO bc_settings (key, value) VALUES (?, ?)", (k, json.dumps(v, ensure_ascii=False)))
    conn.commit()
    conn.close()
    return True, "Saved."


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def norm_invoice(s):
    """'inv / 1000/496/80/495/001238 ' -> 'INV/1000/496/80/495/001238'; 'smmt/inv/1000/…' -> 'SMMT/INV/1000/…'
    ('' if it isn't shaped like one)."""
    t = re.sub(r"\s+", "", str(s or "")).upper().replace("\\", "/").replace("|", "/")
    t = t.replace("INV-", "INV/")
    return t if INV_RE.match(t) else ""


def cancel_word_in(text, words):
    """The cancel word in the text ('' if none). Whole words, any case; a word may be part of a longer one
    ('cancelled', 'cancelling')."""
    low = (text or "").lower()
    for w in words or []:
        w = w.strip().lower()
        if not w:
            continue
        if re.search(r"(?<![a-z])" + re.escape(w), low) if re.match(r"^[a-z]", w) else w in low:
            return w
    return ""


def odd_words(text, words):
    """Words that look like a misspelt cancel word (shown in the approval pop-up): 'remov', 'cansl'..."""
    out = []
    for tok in re.findall(r"[A-Za-z]{4,}", text or ""):
        t = tok.lower()
        for w in words or []:
            if re.match(r"^[a-z]+$", w) and t != w and _close(t, w):
                out.append(tok)
                break
    return out[:3]


def _close(a, b):
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.72


def amount_value(s):
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(s or ""))
    if not m:
        return None
    try:
        return float(m[0].replace(",", ""))
    except ValueError:
        return None


def squash(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def is_trusted(name, phone, trusted):
    n, p = squash(name), re.sub(r"\D", "", phone or "")
    for t in trusted or []:
        tn, tp = squash(t.get("name")), re.sub(r"\D", "", t.get("phone") or "")
        if tn and n and (tn == n or tn in n):
            return True
        if tp and p and (p.endswith(tp[-9:]) or tp.endswith(p[-9:])):
            return True
    return False


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------
_COLS = None


def _cols(conn):
    global _COLS
    if _COLS is None:
        _COLS = [r[1] for r in conn.execute("PRAGMA table_info(bc_requests)").fetchall()]
    return _COLS


def _row(conn, r):
    return dict(zip(_cols(conn), r)) if r else None


def get(rid):
    conn = db.get_connection()
    r = _row(conn, conn.execute("SELECT * FROM bc_requests WHERE id=?", (rid,)).fetchone())
    conn.close()
    return r


def by_key(msg_key):
    conn = db.get_connection()
    r = _row(conn, conn.execute("SELECT * FROM bc_requests WHERE msg_key=?", (msg_key,)).fetchone())
    conn.close()
    return r


def by_invoice(invoice_no, exclude_id=None):
    conn = db.get_connection()
    rows = conn.execute("SELECT * FROM bc_requests WHERE invoice_no=? AND id<>?", (invoice_no, exclude_id or -1)).fetchall()
    out = [_row(conn, r) for r in rows]
    conn.close()
    return out


def add(values):
    """Adds a request (or returns the existing one with the same msg_key). -> id."""
    now = _now()
    conn = db.get_connection()
    cols = _cols(conn)
    r = conn.execute("SELECT id FROM bc_requests WHERE msg_key=?", (values["msg_key"],)).fetchone()
    if r:
        conn.close()
        return r[0]
    v = {k: values[k] for k in values if k in cols and k != "id"}
    v.update(created_at=now, updated_at=now)
    conn.execute(f"INSERT INTO bc_requests ({', '.join(v)}) VALUES ({', '.join('?' for _ in v)})", list(v.values()))
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    _history(conn, rid, v.get("status") or "ready", v.get("invoice_no", ""), v.get("reason", ""), v.get("run_id"), now)
    conn.commit()
    conn.close()
    return rid


def update(rid, **kw):
    if not kw:
        return
    conn = db.get_connection()
    cols = _cols(conn)
    kw = {k: v for k, v in kw.items() if k in cols and k != "id"}
    kw["updated_at"] = _now()
    old = conn.execute("SELECT status, invoice_no, run_id FROM bc_requests WHERE id=?", (rid,)).fetchone() if "status" in kw else None
    conn.execute(f"UPDATE bc_requests SET {', '.join(k + '=?' for k in kw)} WHERE id=?", list(kw.values()) + [rid])
    if old is not None and kw["status"] != old[0]:          # a new step: kept in the history for good
        _history(conn, rid, kw["status"], kw.get("invoice_no", old[1]), kw.get("reason", ""), kw.get("run_id", old[2]),
                 kw.get("cancelled_at") or kw["updated_at"])
    conn.commit()
    conn.close()


def query(where="1=1", params=(), order="msg_date DESC, msg_time DESC, id DESC", limit=500):
    conn = db.get_connection()
    rows = conn.execute(f"SELECT * FROM bc_requests WHERE {where} ORDER BY {order} LIMIT ?", list(params) + [limit]).fetchall()
    out = [_row(conn, r) for r in rows]
    conn.close()
    return out


def for_day(day, chats=None, include_photos=False):
    out = query("msg_date=?", (day,), order="msg_time, id")
    if chats:
        cs = {c.lower() for c in chats}
        out = [r for r in out if r["chat"].lower() in cs or r["source"] in ("typed", "browse")]
    if not include_photos:
        out = [r for r in out if r["status"] != "not_invoice"]
    return out


def screen_list(today=None):
    """The main screen: today's requests, anything still waiting for you, tagged ones, and what's left to do."""
    today = today or date.today().isoformat()
    rows = query("status<>'not_invoice' AND (msg_date=? OR status IN ('approval','unreadable','approved','ready','dry_run',"
                 "'failed') OR tagged=1 OR (status IN ('cancelled','already') AND reacted_at=''))", (today,), limit=300)
    return rows


def tagged(active_only=True):
    return query("tagged=1" + (" AND status='not_in_sfa'" if active_only else ""), order="tag_since, id")


def counts(today=None):
    today = today or date.today().isoformat()
    rows = screen_list(today)
    c = {"cancelled": 0, "others": 0, "not_in_sfa": 0, "needs_you": 0}
    for r in rows:
        if r["status"] in ("cancelled", "already") and r["msg_date"] == today:
            c["cancelled"] += 1
        elif r["status"] in ("others", "done_by_you") and r["msg_date"] == today:
            c["others"] += 1
        elif r["status"] == "not_in_sfa":
            c["not_in_sfa"] += 1
        elif r["status"] in NEEDS_YOU:
            c["needs_you"] += 1
    return c


def to_cancel(ids=None, include_tagged=True, tag_days=3, today=None):
    """Requests a run sends to SFA: ready / approved / failed (and dry-run ones again), plus tagged ones still within
    their tag days. ids: only these (a manual run)."""
    today = today or date.today()
    out = []
    for r in query("status IN ('ready','approved','dry_run','failed','not_in_sfa')", order="msg_date, msg_time, id"):
        if ids is not None and r["id"] not in ids:
            continue
        if not r["invoice_no"]:
            continue
        if r["status"] == "not_in_sfa" and ids is None:
            if not include_tagged:
                continue
            try:
                since = date.fromisoformat((r["tag_since"] or r["msg_date"])[:10])
            except ValueError:
                since = today
            if (today - since).days > max(tag_days, 0):
                continue
        out.append(r)
    return out


def to_react(ids=None):
    rows = query("status IN ('cancelled','already') AND reacted_at='' AND data_id<>''", order="chat, msg_date, msg_time")
    return [r for r in rows if ids is None or r["id"] in ids]


def to_reply(reply_once=True, ids=None):
    rows = query("status='not_in_sfa' AND data_id<>''" + (" AND replied_at=''" if reply_once else ""),
                 order="chat, msg_date, msg_time")
    return [r for r in rows if ids is None or r["id"] in ids]


def overdue_tags(tag_days, today=None):
    """Tagged invoices still not in SFA after tag_days (each reminded once a day)."""
    today = today or date.today()
    out = []
    for r in tagged():
        try:
            since = date.fromisoformat((r["tag_since"] or r["msg_date"])[:10])
        except ValueError:
            continue
        if (today - since).days >= max(tag_days, 1):
            out.append(r)
    return out


def untag(rid):
    update(rid, tagged=0, status="skipped", reason="Tag removed by you.")


def decide(rid, action, invoice_no=None, territory=None):
    """From the approval / unreadable pop-ups. action: approve | skip | later. -> (ok, message)."""
    r = get(rid)
    if not r:
        return False, "That request is gone."
    if action == "later":
        return True, "Left for later."
    if action == "skip":
        update(rid, status="skipped", reason="You said it isn't a cancel request.", tagged=0)
        return True, "Skipped — Chimera won't ask about it again."
    if action != "approve":
        return False, "Unknown choice."
    inv = norm_invoice(invoice_no if invoice_no is not None else r["invoice_no"])
    if not inv:
        return False, "Type the whole invoice number, like INV/1000/496/80/495/001238."
    dup = [x for x in by_invoice(inv, rid) if x["status"] in ("cancelled", "already", "ready", "approved")]
    if dup:
        d = dup[0]
        return False, f"{inv} is already {('cancelled' if d['status'] in ('cancelled', 'already') else 'waiting to be cancelled')} " \
                      f"(from {d['sender'] or 'a typed number'} {d['msg_date']} {d['msg_time']})."
    kw = {"invoice_no": inv, "status": "approved", "approved": 1, "reason": "Approved by you."}
    if territory is not None:
        kw["territory_text"] = territory.strip()
    update(rid, **kw)
    return True, f"{inv} approved — it's cancelled on the next run (or press Cancel now)."


def add_typed(invoice_no, day, territory="", link_id=None, chat=""):
    """An invoice number you typed in the Find pop-up. link_id: the photo it belongs to (Chimera reacts to that one)."""
    inv = norm_invoice(invoice_no)
    if not inv:
        return False, "Type the whole invoice number, like INV/1000/496/80/495/001238.", None
    dup = [x for x in by_invoice(inv) if x["status"] not in ("not_invoice", "skipped")]
    if dup:
        return False, f"{inv} is already on the list ({dup[0]['status'].replace('_', ' ')}).", dup[0]["id"]
    if link_id:
        r = get(link_id)
        if not r:
            return False, "That photo isn't on the list any more.", None
        update(link_id, invoice_no=inv, status="approved", approved=1, territory_text=territory or r["territory_text"],
               reason="Number typed by you.")
        return True, f"{inv} added — Chimera reacts to that photo when it's cancelled.", link_id
    rid = add({"msg_key": f"typed:{inv}:{_now()}", "chat": chat, "msg_date": day, "msg_time": datetime.now().strftime("%H:%M"),
               "source": "typed", "invoice_no": inv, "invoice_read": inv, "territory_text": territory, "status": "approved",
               "approved": 1, "sender": "", "reason": "Typed by you (no photo to react to)."})
    return True, f"{inv} added.", rid


# ---------------------------------------------------------------------------
# Chat transcript (for the chat beside the Find pop-up)
# ---------------------------------------------------------------------------
def save_messages(chat, day, msgs):
    conn = db.get_connection()
    for i, m in enumerate(msgs):
        conn.execute("""INSERT OR REPLACE INTO bc_messages (chat, day, data_id, seq, msg_time, sender, outgoing, text,
                        image_path, reactions) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                     (chat, day, m["data_id"], i, m.get("time", ""), m.get("sender", ""), 1 if m.get("outgoing") else 0,
                      m.get("text", ""), m.get("image_path", ""), m.get("reactions", "")))
    conn.commit()
    conn.close()


def messages(chat, day):
    conn = db.get_connection()
    rows = conn.execute("""SELECT data_id, msg_time, sender, outgoing, text, image_path, reactions FROM bc_messages
                           WHERE chat=? AND day=? ORDER BY seq""", (chat, day)).fetchall()
    conn.close()
    return [{"data_id": r[0], "time": r[1], "sender": r[2], "outgoing": bool(r[3]), "text": r[4], "image_path": r[5],
             "reactions": r[6]} for r in rows]


def scanned_chats(day):
    conn = db.get_connection()
    rows = conn.execute("SELECT DISTINCT chat FROM bc_messages WHERE day=? ORDER BY chat", (day,)).fetchall()
    conn.close()
    return [r[0] for r in rows]


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------
def start_run(trigger, mode, dry_run):
    conn = db.get_connection()
    conn.execute("INSERT INTO bc_runs (started_at, trigger, mode, dry_run) VALUES (?,?,?,?)",
                 (_now(), trigger, mode, 1 if dry_run else 0))
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    conn.close()
    return rid


def finish_run(rid, status, message="", log=""):
    conn = db.get_connection()
    conn.execute("UPDATE bc_runs SET finished_at=?, status=?, message=?, log=? WHERE id=?",
                 (_now(), status, message, log, rid))
    conn.commit()
    conn.close()


def list_runs(limit=15):
    conn = db.get_connection()
    rows = conn.execute("""SELECT id, started_at, finished_at, trigger, mode, dry_run, status, message FROM bc_runs
                           ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    conn.close()
    return [{"id": r[0], "started_at": r[1], "finished_at": r[2], "trigger": r[3], "mode": r[4], "dry_run": bool(r[5]),
             "status": r[6], "message": r[7]} for r in rows]


def run_log(rid):
    conn = db.get_connection()
    r = conn.execute("SELECT log FROM bc_runs WHERE id=?", (rid,)).fetchone()
    conn.close()
    return r[0] if r else ""


def mark_interrupted():
    conn = db.get_connection()
    conn.execute("""UPDATE bc_runs SET status='interrupted', finished_at=?, message='Chimera was closed before this run
                    finished.' WHERE status='running'""", (_now(),))
    conn.commit()
    conn.close()


def days_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


def add_browsed(entries, day):
    """The numbers you typed in Chimera's box inside WhatsApp ("I'll look myself"). An entry linked to a photo becomes
    that photo's request (Chimera reacts to it after cancelling). -> (ids, problems)"""
    ids, problems = [], []
    for e in entries or []:
        raw = (e.get("inv") or "").strip()
        if not raw:
            continue
        inv = norm_invoice(raw)
        if not inv:
            problems.append(f"{raw}: not a whole invoice number")
            continue
        dup = [x for x in by_invoice(inv) if x["status"] not in ("not_invoice", "skipped")]
        if dup and dup[0]["status"] in ("cancelled", "already"):
            problems.append(f"{inv}: already cancelled")
            continue
        terr = (e.get("terr") or "").strip()
        data_id, chat = (e.get("data_id") or "").strip(), (e.get("chat") or "").strip()
        if dup:                                  # on the list already: approve it (and link the photo if it had none)
            r = dup[0]
            kw = {"status": "approved", "approved": 1, "reason": "Typed by you in WhatsApp."}
            if terr:
                kw["territory_text"] = terr
            if data_id and not r["data_id"]:
                kw.update(data_id=data_id, chat=chat or r["chat"])
            update(r["id"], **kw)
            ids.append(r["id"])
            continue
        if data_id:
            key = f"{chat}|{data_id}"
            old = by_key(key)
            if old:
                update(old["id"], invoice_no=inv, status="approved", approved=1, territory_text=terr or old["territory_text"],
                       reason="Number typed by you in WhatsApp.")
                ids.append(old["id"])
                continue
            pre_t, pre_d, pre_who = "", None, ""
            try:
                import bill_cancel_wa as BW
                pre_t, pre_d, pre_who = BW.parse_pre(e.get("pre", ""))
            except Exception:
                pass
            ids.append(add({"msg_key": key, "chat": chat, "data_id": data_id, "msg_date": day,
                            "msg_time": pre_t or (e.get("time") or "")[:5], "sender": e.get("sender") or pre_who,
                            "source": "browse", "invoice_no": inv, "invoice_read": inv, "territory_text": terr,
                            "status": "approved", "approved": 1, "reason": "Number typed by you in WhatsApp."}))
        else:
            ok, msg, rid = add_typed(inv, day, terr, chat=chat)
            if ok and rid:
                ids.append(rid)
            else:
                problems.append(f"{inv}: {msg}")
    return ids, problems


# ---------------------------------------------------------------------------
# Cancelled invoices: the record of every invoice Chimera handled, and its report
# ---------------------------------------------------------------------------
def _history(conn, rid, status, invoice_no, reason, run_id, at):
    conn.execute("INSERT INTO bc_history (request_id, status, invoice_no, reason, run_id, at) VALUES (?,?,?,?,?,?)",
                 (rid, status, invoice_no or "", reason or "", run_id, at))


# what a record is, for the screen and the report
GROUPS = {
    "cancelled": ("cancelled",),                              # Chimera added the delivery return in SFA
    "already": ("already", "others", "done_by_you"),           # dealt with before Chimera: SFA / someone you trust / you
    "dry_run": ("dry_run",),                                   # filled in SFA, not saved
    "not_cancelled": ("failed", "skipped", "not_in_sfa", "unread", "ready", "approval", "unreadable", "approved"),
}
GROUP_OF = {s: g for g, ss in GROUPS.items() for s in ss}
STATUS_WORDS = {"cancelled": "Cancelled", "already": "Already cancelled in SFA", "others": "Already cancelled",
                "done_by_you": "Already cancelled (you)", "dry_run": "Dry run", "failed": "Failed", "skipped": "Skipped",
                "not_in_sfa": "Not in SFA yet", "unread": "Waiting", "ready": "Waiting", "approval": "Waiting for you",
                "unreadable": "Waiting for you", "approved": "Waiting"}


def record(r):
    """One row of the Cancelled invoices tab / report from a request."""
    grp = GROUP_OF.get(r["status"], "not_cancelled")
    amount = amount_value(r.get("sfa_amount")) if r.get("sfa_amount") else amount_value(r.get("photo_amount"))
    if grp == "cancelled" and r.get("cancelled_at"):
        when, exact = r["cancelled_at"], True                # Chimera cancelled it: the real time
    else:                                                   # only when Chimera found / handled it — not SFA's own time
        when, exact = r.get("cancelled_at") or (f"{r['msg_date']}T{r['msg_time'] or '00:00'}:00" if r.get("msg_date")
                                                  else r.get("updated_at", "")), False
    by = ""
    if r["status"] == "others":
        by = r.get("reacted_by") or ""
    return {"id": r["id"], "invoice_no": r.get("invoice_no") or r.get("invoice_read") or "",
            "territory": r.get("sfa_territory") or r.get("territory_text") or "",
            "outlet": r.get("sfa_customer") or r.get("photo_customer") or "", "rep": r.get("sfa_rep") or "",
            "amount": amount, "when": when, "when_exact": exact, "group": grp, "status": r["status"],
            "status_text": STATUS_WORDS.get(r["status"], r["status"]) + (f" ({by})" if by else ""),
            "chat": r.get("chat") or "", "sender": r.get("sender") or "", "msg_date": r.get("msg_date") or "",
            "msg_time": r.get("msg_time") or "", "return_text": r.get("sfa_return") or "", "reason": r.get("reason") or "",
            "source": r.get("source") or "", "has_photo": bool(r.get("image_path"))}


def register(date_from="", date_to="", territories=None, groups=None, search="", limit=5000):
    """The Cancelled invoices tab: every invoice Chimera handled (photos that aren't invoices left out), newest first.
    Dates match the day it was cancelled (Chimera's) or the day of the WhatsApp message (the others)."""
    groups = [g for g in (groups or ["cancelled", "already"]) if g in GROUPS]
    states = [s for g in groups for s in GROUPS[g]]
    if not states:
        return []
    where, params = [f"status IN ({','.join('?' * len(states))})"], list(states)
    day = "COALESCE(NULLIF(substr(cancelled_at,1,10),''), msg_date, substr(updated_at,1,10))"
    if date_from:
        where.append(f"{day} >= ?")
        params.append(date_from)
    if date_to:
        where.append(f"{day} <= ?")
        params.append(date_to)
    rows = [record(r) for r in query(" AND ".join(where), params,
                                     order=f"{day} DESC, COALESCE(NULLIF(cancelled_at,''), msg_time) DESC, id DESC", limit=limit)]
    if territories:
        want = {t.strip().lower() for t in territories if t and t.strip()}
        rows = [r for r in rows if r["territory"].strip().lower() in want]
    q = (search or "").strip().lower()
    if q:
        rows = [r for r in rows if any(q in str(r[k]).lower() for k in ("invoice_no", "territory", "outlet", "rep", "chat",
                                                                           "sender", "status_text"))]
    return rows


def register_territories():
    conn = db.get_connection()
    rows = conn.execute("SELECT DISTINCT COALESCE(NULLIF(sfa_territory,''), territory_text) FROM bc_requests "
                        "WHERE status<>'not_invoice'").fetchall()
    conn.close()
    return sorted({r[0] for r in rows if r[0]}, key=str.lower)


def history(rid):
    conn = db.get_connection()
    rows = conn.execute("SELECT status, invoice_no, reason, at FROM bc_history WHERE request_id=? ORDER BY id", (rid,)).fetchall()
    conn.close()
    return [{"status": s, "status_text": STATUS_WORDS.get(s, s), "invoice_no": i, "reason": rs, "at": at}
            for s, i, rs, at in rows]


def summarise(rows):
    terr = {}
    for r in rows:
        t = terr.setdefault(r["territory"] or "(no territory)", {"territory": r["territory"] or "(no territory)", "n": 0,
                                                                   "already": 0, "amount": 0.0})
        t["n"] += 1
        t["already"] += r["group"] == "already"
        t["amount"] += r["amount"] or 0
    by = sorted(terr.values(), key=lambda x: (-x["n"], x["territory"].lower()))
    return {"n": len(rows), "amount": round(sum(r["amount"] or 0 for r in rows), 2),
            "cancelled": sum(r["group"] == "cancelled" for r in rows), "already": sum(r["group"] == "already" for r in rows),
            "dry_run": sum(r["group"] == "dry_run" for r in rows), "not_cancelled": sum(r["group"] == "not_cancelled" for r in rows),
            "territories": by}
