"""
itinerary_planner.py
Route wise Target Planner sheets -> next month's SR itineraries (the reading and review half; the SFA half is
itinerary_update.py).

  Reading     a photo / scan (JPG, PNG, PDF) is read by the Claude API (handwriting); an Excel planner
              (Chimera's template, or the same layout) is read directly. One sheet = one territory's month:
              Month, Territory, TSO/CSR Name, Distributor Name, then a row per date with the route
              (and its SFA code if written) and the day target.
  Matching    each written route is matched to one of the territory's ACTIVE SFA routes (sfa_routes, kept up to
              date by Data Sync › Routes): by SFA code first, else by name (spaces, case, "to" and punctuation
              ignored). Close-but-not-sure matches and unknown routes are marked for checking.
  Day types   a route = WD (working day). "Poya" written on the row = PD. Sundays (shaded, no route) and
              written holidays (Christmas, …) = H. A route on a Sunday is kept but marked for checking —
              handwriting that sits over a row line often ends up one row off.
  Review      nothing goes to SFA until you have checked the sheet and approved it.

The sheet image is sent only to the reader you choose — the Claude API (api.anthropic.com) or the Gemini API
(generativelanguage.googleapis.com) — with your API key. Keys are kept in ~/Chimera/config/claude_api.json, never in
the project folder. Gemini's free tier lets Google use what you send to improve its products; the paid tier doesn't.
"""

import base64
import calendar
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import urllib.error
import urllib.request
from datetime import date, datetime

import db
import outlet_store as OS
import sequence_store as SS

MONTHS = OS.MONTHS
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
TYPES = ("WD", "H", "PD")
TYPE_NAMES = {"WD": "Working day", "H": "Holiday", "PD": "Poya day"}
FILE_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "data", "planners")
KEY_PATH = os.path.join(os.path.expanduser("~"), "Chimera", "config", "claude_api.json")
API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-sonnet-5-5"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
READERS = {"claude": "Claude", "gemini": "Gemini"}
_KEY_FIELD = {"claude": "api_key", "gemini": "gemini_key"}
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
EXCEL_TYPES = (".xlsx", ".xlsm")
MATCH_SURE, MATCH_CLOSE = 0.86, 0.6
STATES = ("review", "approved", "running", "saved", "dry_run", "exists", "failed", "discarded")


class ReadError(Exception):
    pass


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------
def init_schema():
    conn = db.get_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ip_plans (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at   TEXT NOT NULL,
            source        TEXT NOT NULL DEFAULT 'upload',
            file_name     TEXT NOT NULL DEFAULT '',
            file_path     TEXT NOT NULL DEFAULT '',
            file_hash     TEXT NOT NULL DEFAULT '',
            page          INTEGER NOT NULL DEFAULT 1,   -- which sheet of the file (a PDF can hold several)
            reader        TEXT NOT NULL DEFAULT '',     -- claude | excel
            year          INTEGER,
            month         INTEGER,
            written_territory   TEXT NOT NULL DEFAULT '',
            written_rep         TEXT NOT NULL DEFAULT '',
            written_distributor TEXT NOT NULL DEFAULT '',
            territory     TEXT NOT NULL DEFAULT '',     -- SFA names (what Chimera picks in SFA)
            rep           TEXT NOT NULL DEFAULT '',
            distributor   TEXT NOT NULL DEFAULT '',
            status        TEXT NOT NULL DEFAULT 'review',
            message       TEXT NOT NULL DEFAULT '',
            warnings      TEXT NOT NULL DEFAULT '[]',
            approved_at   TEXT NOT NULL DEFAULT '',
            done_at       TEXT NOT NULL DEFAULT '',
            run_id        INTEGER,
            sfa_approved  INTEGER NOT NULL DEFAULT 0,
            sfa_extra     TEXT NOT NULL DEFAULT '[]'    -- SFA routes on days the planner doesn't have (notified)
        )""")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ip_days (
            plan_id     INTEGER NOT NULL,
            day         INTEGER NOT NULL,
            day_type    TEXT NOT NULL DEFAULT 'WD',     -- WD | H | PD
            written     TEXT NOT NULL DEFAULT '',       -- the route as written on the sheet
            code        TEXT NOT NULL DEFAULT '',       -- route code as written (if any)
            route_code  TEXT NOT NULL DEFAULT '',       -- the SFA route chosen
            route       TEXT NOT NULL DEFAULT '',
            match       TEXT NOT NULL DEFAULT '',       -- code | sure | close | none | blank | holiday | you
            score       REAL NOT NULL DEFAULT 0,
            target      TEXT NOT NULL DEFAULT '',
            note        TEXT NOT NULL DEFAULT '',
            check_msg   TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (plan_id, day)
        )""")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ip_templates (
            year       INTEGER NOT NULL,
            month      INTEGER NOT NULL,
            days       TEXT NOT NULL DEFAULT '{}',      -- {"1": "WD", ...}
            sfa_state  TEXT NOT NULL DEFAULT '',        -- '' (not checked) | exists | created | dry_run
            checked_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (year, month)
        )""")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ip_runs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at  TEXT NOT NULL,
            finished_at TEXT,
            trigger     TEXT NOT NULL DEFAULT 'manual',
            dry_run     INTEGER NOT NULL DEFAULT 1,
            status      TEXT NOT NULL DEFAULT 'running',
            message     TEXT NOT NULL DEFAULT '',
            log         TEXT NOT NULL DEFAULT ''
        )""")
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Claude API key (kept outside the project folder)
# ---------------------------------------------------------------------------
def _keys():
    try:
        with open(KEY_PATH, encoding="utf-8") as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def api_key(provider="claude"):
    return str(_keys().get(_KEY_FIELD.get(provider, "api_key")) or "").strip()


def key_info(provider="claude"):
    k = api_key(provider)
    return {"set": bool(k), "ends": k[-4:] if k else ""}


def save_key(key, provider="claude"):
    key = (key or "").strip()
    if provider not in READERS:
        return False, "Unknown reader."
    if key and provider == "claude" and not key.startswith("sk-"):
        return False, "That doesn't look like a Claude API key (they start with sk-)."
    if key and provider == "gemini" and (len(key) < 30 or " " in key):
        return False, "That doesn't look like a Gemini API key (copy it from Google AI Studio › Get API key)."
    keys = _keys()
    keys[_KEY_FIELD[provider]] = key
    os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
    with open(KEY_PATH, "w", encoding="utf-8") as f:
        json.dump(keys, f)
    return True, f"{READERS[provider]} API key saved." if key else f"{READERS[provider]} API key removed."


# ---------------------------------------------------------------------------
# Small parsers
# ---------------------------------------------------------------------------
def parse_month(text, today=None):
    """'December/26', 'Dec-2026', '2026-12', a date -> (year, month) or (None, None)."""
    today = today or date.today()
    if isinstance(text, (date, datetime)):
        return text.year, text.month
    t = str(text or "").strip()
    m = re.match(r"^(\d{4})[-/.](\d{1,2})", t)
    if m and 1 <= int(m[2]) <= 12:
        return int(m[1]), int(m[2])
    mon = None
    for i, name in enumerate(MONTHS):
        if re.search(r"\b" + name[:3], t.upper()):
            mon = i + 1
            break
    if mon is None:
        m = re.match(r"^(\d{1,2})[-/.](\d{2,4})$", t)
        if m and 1 <= int(m[1]) <= 12:
            mon = int(m[1])
            t = m[2]
    if mon is None:
        return None, None
    y = re.findall(r"\d{4}|\d{2}", t)
    year = int(y[-1]) if y else None
    if year is not None and year < 100:
        year += 2000
    if year is None:
        year = today.year if mon >= today.month else today.year + 1
    return year, mon


def _day_of(v, year, month):
    """A planner Date cell -> day number."""
    if isinstance(v, (date, datetime)):
        return v.day if (v.year, v.month) == (year, month) or year is None else v.day
    t = str(v or "").strip()
    m = re.match(r"^(\d{1,2})(?:\s*[/\-. ]\s*[A-Za-z]{3,}|\s*$|\s*[/\-.]\s*\d{1,2})", t)
    return int(m[1]) if m else None


def norm_name(s):
    """For comparing route names: case, spaces, punctuation and the word 'to' don't matter."""
    s = str(s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(w for w in s.split() if w not in ("to", "upto", "up", "and", "rd", "road"))


def similarity(a, b):
    a, b = norm_name(a), norm_name(b)
    if not a or not b:
        return 0.0
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return 1.0
    whole = difflib.SequenceMatcher(None, a.replace(" ", ""), b.replace(" ", "")).ratio()
    ta, tb = sorted(a.split()), sorted(b.split())
    tokens = difflib.SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    return round(max(whole, tokens), 3)


# ---------------------------------------------------------------------------
# Territories, reps, routes (from what Chimera already synced from SFA)
# ---------------------------------------------------------------------------
def known_territories():
    names = {r["territory"] for r in OS.list_territories()} | {r["territory"] for r in SS.list_routes()}
    return sorted(n for n in names if n)


def match_territory(written, choices=None):
    choices = choices if choices is not None else known_territories()
    best, score = "", 0.0
    for c in choices:
        s = similarity(written, c)
        if s > score:
            best, score = c, s
    return (best, score) if score >= 0.7 else ("", score)


def territory_people(territory):
    """SFA's rep and distributor names for a territory (learnt from its itineraries in SFA)."""
    t = OS.get_territory(territory) if territory else None
    return {"rep": (t or {}).get("rep", ""), "distributor": (t or {}).get("distributor", "")}


def routes_for(territory):
    return [r for r in SS.list_routes(territory=territory)] if territory else []


def match_route(written, code="", hint="", routes=None):
    """-> (route dict | None, how, score). how: code | sure | close | none | blank."""
    routes = routes or []
    if not str(written or "").strip() and not str(code or "").strip():
        return None, "blank", 0.0
    if code:
        for r in routes:
            if r["code"].upper() == str(code).strip().upper():
                return r, "code", 1.0
    best, score = None, 0.0
    for r in routes:
        s = similarity(written, r["name"])
        if hint and SS.squash(hint) == SS.squash(r["name"]):
            s = max(s, min(0.95, s + 0.15)) if s >= 0.5 else s      # the reader thought so too
        if s > score:
            best, score = r, s
    if best is None or score < MATCH_CLOSE:
        return None, "none", score
    return best, ("sure" if score >= MATCH_SURE else "close"), score


# ---------------------------------------------------------------------------
# Turning a reading into a plan
# ---------------------------------------------------------------------------
_POYA = re.compile(r"\bpoya\b|\bposon\b|\bvesak\b|\besala\b|\bpoh?oya\b", re.I)
_HOLIDAY = re.compile(r"holiday|christmas|new\s*year|deepavali|diwali|thai\s*pongal|ramazan|ramadan|hajj|"
                      r"good\s*friday|independence|may\s*day|mahasivarathri|milad|leave|closed|off\b", re.I)


def classify(year, month, raw_days, routes):
    """Raw rows from a reader -> the plan's days (every date of the month)."""
    n = calendar.monthrange(year, month)[1]
    by_day = {}
    for r in raw_days or []:
        try:
            d = int(r.get("day"))
        except (TypeError, ValueError):
            continue
        if 1 <= d <= n:
            prev = by_day.get(d)
            if prev and (prev.get("route") or "").strip():
                continue
            by_day[d] = r
    out = []
    for d in range(1, n + 1):
        r = by_day.get(d, {})
        wd = date(year, month, d).weekday()
        written = re.sub(r"\s+", " ", str(r.get("route") or "")).strip()
        code = str(r.get("route_code") or "").strip()
        note = re.sub(r"\s+", " ", str(r.get("note") or "")).strip()
        target = str(r.get("target") if r.get("target") not in (None, "") else "").strip()
        if _POYA.search(written) and not code:
            note, written = (note + " " + written).strip(), ""
        elif _HOLIDAY.search(written) and not code and not routes_hit(written, routes):
            note, written = (note + " " + written).strip(), ""
        day = {"day": d, "weekday": WEEKDAYS[wd], "written": written, "code": code, "target": target, "note": note,
               "route_code": "", "route": "", "match": "", "score": 0.0, "check_msg": ""}
        if written or code:
            hit, how, score = match_route(written, code, r.get("sfa_route") or "", routes)
            day.update(day_type="WD", match=how, score=score)
            if hit and how in ("code", "sure", "close"):
                day.update(route_code=hit["code"], route=hit["name"])
            if how == "close":
                day["check_msg"] = f"Close to '{hit['name']}' — check it's the same route."
            elif how == "none":
                day["check_msg"] = "Not one of this territory's active SFA routes — pick the route."
            if wd == 6:
                day["check_msg"] = ("A route on a Sunday — check the handwriting isn't one row off. "
                                    + day["check_msg"]).strip()
        elif _POYA.search(note):
            day.update(day_type="PD", match="holiday")
        elif _HOLIDAY.search(note) or wd == 6 or r.get("shaded"):
            day.update(day_type="H", match="holiday")
        else:
            day.update(day_type="WD", match="blank", check_msg="No route written for this working day.")
        out.append(day)
    return out


def routes_hit(text, routes):
    return any(similarity(text, r["name"]) >= MATCH_SURE for r in routes or [])


def build_plan(reading, file_name="", file_path="", source="upload", fhash="", page=1, reader=""):
    """A reader's result -> a saved plan waiting for review. Returns the plan id."""
    year, month = reading.get("year"), reading.get("month")
    if not (year and month):
        y, m = parse_month(reading.get("month_text") or "")
        year, month = year or y, month or m
    if not (year and month):
        raise ReadError("Couldn't read the month on the sheet — it must say which month the plan is for.")
    wt = (reading.get("territory") or "").strip()
    territory, _s = match_territory(wt)
    people = territory_people(territory)
    routes = routes_for(territory)
    days = classify(int(year), int(month), reading.get("days") or [], routes)
    warnings = [str(w) for w in reading.get("warnings") or [] if str(w).strip()]
    if not territory:
        warnings.insert(0, f"The territory '{wt or '(blank)'}' isn't one Chimera knows from SFA — choose it.")
    elif not routes:
        warnings.insert(0, f"Chimera has no active SFA routes for {territory} — run Data Sync › Routes first.")
    conn = db.get_connection()
    cur = conn.execute(
        "INSERT INTO ip_plans (received_at, source, file_name, file_path, file_hash, page, reader, year, month, "
        "written_territory, written_rep, written_distributor, territory, rep, distributor, status, warnings) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'review', ?)",
        (_now(), source, file_name, file_path, fhash, page, reader, int(year), int(month), wt,
         (reading.get("rep") or "").strip(), (reading.get("distributor") or "").strip(), territory,
         people["rep"], people["distributor"], json.dumps(warnings)))
    pid = cur.lastrowid
    conn.executemany("INSERT INTO ip_days (plan_id, day, day_type, written, code, route_code, route, match, score, "
                     "target, note, check_msg) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     [(pid, d["day"], d["day_type"], d["written"], d["code"], d["route_code"], d["route"], d["match"],
                       d["score"], d["target"], d["note"], d["check_msg"]) for d in days])
    conn.commit()
    conn.close()
    return pid


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------
def read_excel(path):
    """Chimera's planner template (or the same layout typed into Excel). -> [reading] (one per sheet)."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as e:
        raise ReadError(f"Couldn't open {os.path.basename(path)}: {e}")
    out = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        hdr = None
        for i, r in enumerate(rows[:40]):
            cells = [str(c or "").strip().lower() for c in r]
            if any(c == "date" for c in cells) and any("route" in c and "name" in c for c in cells):
                hdr = i
                break
        if hdr is None:
            continue
        meta = {}
        for r in rows[:hdr]:
            cells = [c for c in r if c not in (None, "")]
            for k, c in enumerate(cells[:-1]):
                lab = str(c).strip().lower().rstrip(":")
                val = cells[k + 1]
                if lab.startswith("month"):
                    meta["month"] = val
                elif lab.startswith("territory"):
                    meta["territory"] = str(val).strip()
                elif lab.startswith(("tso", "csr", "sales rep", "rep")):
                    meta["rep"] = str(val).strip()
                elif lab.startswith("distributor"):
                    meta["distributor"] = str(val).strip()
        year, month = parse_month(meta.get("month"))
        heads = [str(c or "").strip().lower() for c in rows[hdr]]
        col = lambda f: next((i for i, h in enumerate(heads) if f(h)), None)     # noqa: E731
        i_date = col(lambda h: h == "date")
        i_code = col(lambda h: "code" in h or h.startswith("route no"))
        i_name = col(lambda h: "route" in h and "name" in h)
        i_tgt = col(lambda h: "target" in h)
        i_note = col(lambda h: h.startswith(("note", "remark")))
        days = []
        for r in rows[hdr + 1:]:
            if i_date is None or i_date >= len(r):
                continue
            first = str(r[0] or "").strip().lower()
            if first.startswith("total"):
                break
            d = _day_of(r[i_date], year, month)
            if not d:
                continue
            g = lambda i: (r[i] if i is not None and i < len(r) and r[i] is not None else "")   # noqa: E731
            days.append({"day": d, "route_code": str(g(i_code)).strip(), "route": str(g(i_name)).strip(),
                         "target": g(i_tgt), "note": str(g(i_note)).strip()})
        if days:
            out.append({"year": year, "month": month, "month_text": str(meta.get("month") or ""),
                        "territory": meta.get("territory", ""), "rep": meta.get("rep", ""),
                        "distributor": meta.get("distributor", ""), "days": days, "warnings": []})
    wb.close()
    if not out:
        raise ReadError(f"{os.path.basename(path)} doesn't look like a planner: no sheet has a 'Date' and a "
                        "'Route Name' column. Use Chimera's planner template.")
    return out


def _prompt(route_text):
    return f"""This is a "Route wise Target Planner" sheet (a Sri Lankan sales rep's monthly route plan). It may be a
photo of a handwritten sheet. Read it and reply with ONLY a JSON object, no other text:

{{"planners": [{{
  "month_text": "the Month as written, e.g. December/26",
  "year": 2026, "month": 12,
  "territory": "Territory as written", "rep": "TSO/CSR Name as written", "distributor": "Distributor Name as written",
  "days": [{{"day": 1, "route_code": "Route No (SFA Code) if written, else empty", "route": "Route Name as written",
             "sfa_route": "the exact name from the known routes list if the written route is clearly one of them, else empty",
             "target": "Day Target number as written, else empty", "note": "any other text on the row, e.g. Poya Day",
             "shaded": true}}],
  "warnings": ["anything you were unsure of, naming the date"]
}}]}}

Rules:
- One "planners" entry per sheet in the file (a PDF can hold several sheets, usually one per territory).
- One "days" entry per date row of the table, 1 to the last day of the month, in order.
- Handwriting often sits slightly above or across a row line. Put each written route on the ONE date row it
  belongs to (where most of the writing sits, keeping the list in order), never on two rows. Sundays are usually
  shaded and have no route; if a route seems to sit on a Sunday, check whether the whole column is one row off,
  and say so in "warnings".
- Copy route names as written; only fix letters that are clearly misread. Printed text in the Route Name cell
  such as "Poya Day" or "Christmas Day" goes in "note", not "route".
- Ignore signatures and the Total row.

Known active SFA routes (Territory: routes), to help you read the names:
{route_text or "(none known yet)"}"""


def _route_text(limit=1500):
    by_t = {}
    for r in SS.list_routes():
        by_t.setdefault(r["territory"] or "?", []).append(r["name"])
    lines, total = [], 0
    for t in sorted(by_t):
        names = sorted(set(by_t[t]))
        total += len(names)
        if total > limit:
            break
        lines.append(f"{t}: " + "; ".join(names))
    return "\n".join(lines)


def _image_block(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        with open(path, "rb") as f:
            data = f.read()
        if len(data) > 30 * 1024 * 1024:
            raise ReadError("That PDF is over 30 MB — scan it at a lower resolution.")
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                               "data": base64.b64encode(data).decode()}}
    if ext not in IMAGE_TYPES:
        raise ReadError(f"{os.path.basename(path)}: Chimera reads JPG, PNG, PDF and Excel planners.")
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")       # phone photos: upright
        im.thumbnail((2000, 2000))                             # plenty for handwriting, far fewer tokens
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


def _ask_claude(block, prompt, model, key, timeout=240):
    body = json.dumps({"model": model, "max_tokens": 8000,
                       "messages": [{"role": "user", "content": [block, {"type": "text", "text": prompt}]}]}).encode()
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    last = ""
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode())
            return "".join(c.get("text", "") for c in data.get("content", []) if c.get("type") == "text")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode()).get("error", {}).get("message", "")
            except Exception:
                pass
            if e.code in (401, 403):
                raise ReadError("The Claude API refused the key (" + (detail or f"HTTP {e.code}") + "). Check it in "
                                "Itinerary Update › Settings.")
            if e.code == 400:
                raise ReadError(f"The Claude API couldn't take this file: {detail or 'bad request'}.")
            if e.code == 404:
                raise ReadError(f"The Claude API doesn't know the model '{model}' — change it in Itinerary Update › "
                                "Settings.")
            last = detail or f"HTTP {e.code}"
            if e.code not in (429, 500, 502, 503, 529):
                break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = str(getattr(e, "reason", e))
        import time as _t
        _t.sleep(4 * attempt)
    raise ReadError(f"Couldn't reach the Claude API ({last}). Check the internet and try again.")


def parse_reply(text):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < start:
        raise ReadError("The Claude API didn't return a readable answer for this sheet.")
    try:
        obj = json.loads(t[start:end + 1])
    except ValueError:
        raise ReadError("The Claude API's answer wasn't complete — try reading the sheet again.")
    planners = obj.get("planners") if isinstance(obj, dict) else None
    if planners is None and isinstance(obj, dict) and obj.get("days"):
        planners = [obj]
    if not planners:
        raise ReadError("No planner table was found on this sheet.")
    return planners


def read_with_claude(path, model=None):
    key = api_key("claude")
    if not key:
        raise ReadError("Add your Claude API key first (Itinerary Update › Settings) — it reads handwritten sheets.")
    text = _ask_claude(_image_block(path), _prompt(_route_text()), model or DEFAULT_MODEL, key)
    return parse_reply(text)


# ---- Gemini (Google AI Studio key; free tier available) ----
_GEMINI_CACHE = {"key": "", "models": [], "at": 0.0}


def _gemini_call(method, path, key, body=None, timeout=240):
    req = urllib.request.Request(f"{GEMINI_URL}/{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"x-goog-api-key": key, "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode() or "{}")


def _gemini_error(e):
    """-> (code, status, message, retry seconds) from a Gemini HTTPError."""
    try:
        err = json.loads(e.read().decode()).get("error", {})
    except Exception:
        err = {}
    retry = 0
    for d in err.get("details") or []:
        m = re.match(r"^(\d+(?:\.\d+)?)s$", str(d.get("retryDelay") or ""))
        if m:
            retry = float(m[1])
    return e.code, str(err.get("status") or ""), str(err.get("message") or f"HTTP {e.code}"), retry


def gemini_models(key):
    """Flash models this key can use, newest first (Google renames them often, so Chimera looks them up)."""
    import time as _t
    if _GEMINI_CACHE["key"] == key and _GEMINI_CACHE["models"] and _t.time() - _GEMINI_CACHE["at"] < 3600:
        return _GEMINI_CACHE["models"]
    try:
        data = _gemini_call("GET", "models?pageSize=200", key, timeout=30)
    except urllib.error.HTTPError as e:
        code, _st, msg, _r = _gemini_error(e)
        if code in (400, 401, 403):
            raise ReadError(f"Google refused the Gemini API key ({msg}). Check it in Itinerary Update › Settings.")
        raise ReadError(f"Couldn't list the Gemini models ({msg}).")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ReadError(f"Couldn't reach the Gemini API ({getattr(e, 'reason', e)}). Check the internet and try again.")
    names = []
    for m in data.get("models") or []:
        n = str(m.get("name") or "").split("/")[-1]
        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        if not re.match(r"^gemini-\d+(\.\d+)?-flash(-lite)?$", n):       # plain Flash / Flash-Lite, no preview/tts/live
            continue
        names.append(n)

    def rank(n):
        v = re.match(r"^gemini-(\d+(?:\.\d+)?)", n)
        return (0 if n.endswith("-lite") else 1, float(v[1]) if v else 0)
    names.sort(key=rank, reverse=True)
    _GEMINI_CACHE.update(key=key, models=names, at=_t.time())
    return names


def _ask_gemini(block, prompt, model, key):
    """-> (reply text, model used). model '' = the newest Flash model this key may use."""
    import time as _t
    src = block["source"]
    body = {"contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": src["media_type"], "data": src["data"]}},
                                                    {"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    candidates = [model] if model else (gemini_models(key) or ["gemini-3.5-flash"])
    last = ""
    for name in candidates[:6]:
        for attempt in (1, 2, 3):
            try:
                data = _gemini_call("POST", f"models/{name}:generateContent", key, body)
                cand = (data.get("candidates") or [{}])[0]
                text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or [])
                if not text:
                    why = cand.get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason") or "empty"
                    raise ReadError(f"Gemini returned no answer for this sheet ({why}).")
                return text, name
            except urllib.error.HTTPError as e:
                code, status, msg, retry = _gemini_error(e)
                last = f"{name}: {msg}"
                if code in (401, 403) or "API_KEY" in msg.upper() or "API key not valid" in msg:
                    raise ReadError(f"Google refused the Gemini API key ({msg}). Check it in Itinerary Update › Settings.")
                if code == 404:
                    if model:
                        raise ReadError(f"Gemini doesn't know the model '{model}' — clear the Gemini model box in "
                                        "Settings so Chimera picks one itself.")
                    break                                               # try the next model
                if code == 429 and re.search(r"limit:\s*0\b|free.?tier.*not|not available", msg, re.I):
                    break                                               # not in this key's free tier: next model
                if code == 429 and attempt < 3:
                    _t.sleep(min(max(retry, 15), 65))                   # free tier: a few requests a minute
                    continue
                if code == 400:
                    raise ReadError(f"Gemini couldn't take this file: {msg}")
                if code in (500, 503) and attempt < 3:
                    _t.sleep(5 * attempt)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = str(getattr(e, "reason", e))
                if attempt < 3:
                    _t.sleep(4 * attempt)
                    continue
                raise ReadError(f"Couldn't reach the Gemini API ({last}). Check the internet and try again.")
        if model:
            break
    raise ReadError(f"Gemini couldn't read the sheet ({last or 'no model available for this key'}). If it says the "
                    "quota is used up, wait a minute (the free tier allows a few sheets a minute) and add it again.")


def read_with_gemini(path, model=None):
    key = api_key("gemini")
    if not key:
        raise ReadError("Add your Gemini API key first (Itinerary Update › Settings) — it reads handwritten sheets.")
    text, _used = _ask_gemini(_image_block(path), _prompt(_route_text()), (model or "").strip(), key)
    return parse_reply(text)


def read_sheet(path, reader="claude", model=None):
    if reader == "gemini":
        return read_with_gemini(path, model)
    return read_with_claude(path, model)


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_files(paths, source="upload", model=None, reader="claude"):
    """Reads planner files into plans waiting for review. -> [{file, ok, message, plan_ids}]."""
    results = []
    os.makedirs(FILE_DIR, exist_ok=True)
    for p in paths:
        name = os.path.basename(p)
        try:
            h = file_hash(p)
            conn = db.get_connection()
            dup = conn.execute("SELECT id FROM ip_plans WHERE file_hash=? AND status!='discarded'", (h,)).fetchall()
            conn.close()
            if dup:
                results.append({"file": name, "ok": False, "plan_ids": [r[0] for r in dup],
                                "message": "Already added (same file) — open it from the list."})
                continue
            keep = os.path.join(FILE_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9._-]+', '_', name)}")
            shutil.copy2(p, keep)
            ext = os.path.splitext(p)[1].lower()
            if ext in EXCEL_TYPES:
                readings, how = read_excel(keep), "excel"
            elif ext == ".xls":
                raise ReadError("Old .xls files can't be read — save it as .xlsx in Excel first.")
            else:
                readings, how = read_sheet(keep, reader, model), reader
            ids = [build_plan(r, name, keep, source, h, i + 1, how) for i, r in enumerate(readings)]
            results.append({"file": name, "ok": True, "plan_ids": ids,
                            "message": f"Read {len(ids)} sheet(s) — check {'it' if len(ids) == 1 else 'them'} and approve."})
        except ReadError as e:
            results.append({"file": name, "ok": False, "plan_ids": [], "message": str(e)})
        except Exception as e:
            results.append({"file": name, "ok": False, "plan_ids": [], "message": f"{type(e).__name__}: {e}"})
    return results


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------
_PCOLS = ["id", "received_at", "source", "file_name", "file_path", "file_hash", "page", "reader", "year", "month",
          "written_territory", "written_rep", "written_distributor", "territory", "rep", "distributor", "status",
          "message", "warnings", "approved_at", "done_at", "run_id", "sfa_approved", "sfa_extra"]
_DCOLS = ["day", "day_type", "written", "code", "route_code", "route", "match", "score", "target", "note", "check_msg"]


def _plan(r):
    p = dict(zip(_PCOLS, r))
    for k in ("warnings", "sfa_extra"):
        try:
            p[k] = json.loads(p[k] or "[]")
        except ValueError:
            p[k] = []
    p["month_name"] = MONTHS[p["month"] - 1].title() if p.get("month") else ""
    return p


def get_plan(pid, days=True):
    conn = db.get_connection()
    r = conn.execute(f"SELECT {', '.join(_PCOLS)} FROM ip_plans WHERE id=?", (pid,)).fetchone()
    if not r:
        conn.close()
        return None
    p = _plan(r)
    if days:
        rows = conn.execute(f"SELECT {', '.join(_DCOLS)} FROM ip_days WHERE plan_id=? ORDER BY day", (pid,)).fetchall()
        p["days"] = [dict(zip(_DCOLS, x)) | {"weekday": WEEKDAYS[date(p["year"], p["month"], x[0]).weekday()]}
                     for x in rows]
    conn.close()
    if days:
        p["summary"] = summarize(p)
    return p


def summarize(p):
    ds = p.get("days") or []
    wd = [d for d in ds if d["day_type"] == "WD"]
    return {"days": len(ds), "working": len(wd), "routes": sum(1 for d in wd if d["route"]),
            "check": sum(1 for d in ds if d["check_msg"]), "holidays": sum(1 for d in ds if d["day_type"] == "H"),
            "poya": sum(1 for d in ds if d["day_type"] == "PD"),
            "no_route": sum(1 for d in wd if not d["route"])}


def list_plans(include_old=False):
    conn = db.get_connection()
    q = f"SELECT {', '.join(_PCOLS)} FROM ip_plans"
    if not include_old:
        q += " WHERE status!='discarded'"
    rows = conn.execute(q + " ORDER BY id DESC LIMIT 300").fetchall()
    conn.close()
    out = []
    for r in rows:
        p = get_plan(r[0])
        p.pop("days", None)
        out.append(p)
    return out


def problems(p):
    """What stops a plan from being approved (plain words)."""
    out = []
    if not p.get("territory"):
        out.append("Choose the SFA territory.")
    if not p.get("distributor"):
        out.append("Enter the distributor exactly as in SFA.")
    if not (p.get("year") and p.get("month")):
        out.append("Set the month.")
    bad = [d["day"] for d in p.get("days", []) if d["day_type"] == "WD" and d["written"] and not d["route"]]
    if bad:
        out.append("Pick the SFA route for day " + ", ".join(map(str, bad[:10])) + ("…" if len(bad) > 10 else "") + ".")
    return out


def update_plan(pid, values):
    """From the review screen: header fields and/or days [{day, day_type, route_code}]."""
    p = get_plan(pid)
    if not p:
        return False, "That plan no longer exists."
    if p["status"] in ("running",):
        return False, "It's being entered in SFA right now — wait until that finishes."
    v = values or {}
    conn = db.get_connection()
    sets, args = [], []
    for k in ("territory", "rep", "distributor"):
        if k in v:
            sets.append(f"{k}=?")
            args.append(str(v[k] or "").strip())
    if "year" in v or "month" in v:
        y, m = int(v.get("year") or p["year"]), int(v.get("month") or p["month"])
        if not (2020 <= y <= 2100 and 1 <= m <= 12):
            conn.close()
            return False, "That month isn't valid."
        sets += ["year=?", "month=?"]
        args += [y, m]
    if sets:
        conn.execute(f"UPDATE ip_plans SET {', '.join(sets)} WHERE id=?", args + [pid])
    terr = str(v.get("territory", p["territory"]) or "")
    routes = {r["code"]: r for r in routes_for(terr)}
    for d in v.get("days") or []:
        t = str(d.get("day_type") or "WD").upper()
        if t not in TYPES:
            continue
        code = str(d.get("route_code") or "")
        r = routes.get(code)
        if t != "WD":
            route_code, route = "", ""
        elif r:
            route_code, route = r["code"], r["name"]
        else:
            route_code, route = "", ""
        msg = "" if (t != "WD" or route) else "No route for this working day."
        conn.execute("UPDATE ip_days SET day_type=?, route_code=?, route=?, match=CASE WHEN ?='' THEN match ELSE "
                     "'you' END, check_msg=? WHERE plan_id=? AND day=?",
                     (t, route_code, route, "1" if d.get("changed") else "", msg, pid, int(d["day"])))
    if p["status"] in ("approved", "failed", "dry_run", "exists"):
        conn.execute("UPDATE ip_plans SET status='review', message='Changed — approve it again.' WHERE id=?", (pid,))
    conn.commit()
    conn.close()
    if terr != p["territory"] and terr:
        rematch(pid)
    return True, "Saved."


def rematch(pid):
    """The territory changed: match the written routes again against that territory's routes."""
    p = get_plan(pid)
    routes = routes_for(p["territory"])
    people = territory_people(p["territory"])
    conn = db.get_connection()
    if people["distributor"] and not p["distributor"]:
        conn.execute("UPDATE ip_plans SET distributor=? WHERE id=?", (people["distributor"], pid))
    if people["rep"] and not p["rep"]:
        conn.execute("UPDATE ip_plans SET rep=? WHERE id=?", (people["rep"], pid))
    for d in p["days"]:
        if d["day_type"] != "WD" or not (d["written"] or d["code"]):
            continue
        hit, how, score = match_route(d["written"], d["code"], "", routes)
        rc, rn = (hit["code"], hit["name"]) if hit else ("", "")
        msg = "" if how in ("code", "sure") else (f"Close to '{rn}' — check it's the same route." if how == "close"
                                                  else "Not one of this territory's active SFA routes — pick the route.")
        conn.execute("UPDATE ip_days SET route_code=?, route=?, match=?, score=?, check_msg=? WHERE plan_id=? AND day=?",
                     (rc, rn, how, score, msg, pid, d["day"]))
    conn.commit()
    conn.close()


def set_status(pid, status, message="", **kw):
    conn = db.get_connection()
    sets, args = ["status=?", "message=?"], [status, message]
    for k, v in kw.items():
        sets.append(f"{k}=?")
        args.append(json.dumps(v) if isinstance(v, (list, dict)) else v)
    conn.execute(f"UPDATE ip_plans SET {', '.join(sets)} WHERE id=?", args + [pid])
    conn.commit()
    conn.close()


def approve(pid):
    p = get_plan(pid)
    if not p:
        return False, "That plan no longer exists."
    if p["status"] not in ("review", "failed", "dry_run", "approved"):
        return False, f"It can't be approved now ({p['status']})."
    probs = problems(p)
    if probs:
        return False, " ".join(probs)
    set_status(pid, "approved", "Approved — waiting to be entered in SFA.", approved_at=_now())
    return True, "Approved."


def discard(pid):
    p = get_plan(pid, days=False)
    if not p:
        return False, "That plan no longer exists."
    if p["status"] == "running":
        return False, "It's being entered in SFA right now."
    set_status(pid, "discarded", "Discarded.")
    return True, "Discarded."


def mark_interrupted():
    conn = db.get_connection()
    conn.execute("UPDATE ip_plans SET status='approved', message='Chimera closed while entering it — it is entered "
                 "again on the next run.' WHERE status='running'")
    conn.execute("UPDATE ip_runs SET status='interrupted', finished_at=? WHERE status='running'", (_now(),))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Month template (one per month for everyone)
# ---------------------------------------------------------------------------
def proposed_template(year, month):
    """Sundays = holiday; days the month's planners mark as poya / holiday follow most planners."""
    n = calendar.monthrange(year, month)[1]
    days = {d: ("H" if date(year, month, d).weekday() == 6 else "WD") for d in range(1, n + 1)}
    conn = db.get_connection()
    rows = conn.execute("SELECT d.day, d.day_type, COUNT(*) FROM ip_days d JOIN ip_plans p ON p.id=d.plan_id "
                        "WHERE p.year=? AND p.month=? AND p.status!='discarded' GROUP BY d.day, d.day_type",
                        (year, month)).fetchall()
    conn.close()
    votes = {}
    for d, t, n_ in rows:
        votes.setdefault(d, {})[t] = n_
    for d, v in votes.items():
        if v.get("PD"):
            days[d] = "PD"
        elif v.get("H", 0) > v.get("WD", 0) and date(year, month, d).weekday() != 6:
            days[d] = "H"
    return days


def get_template(year, month):
    conn = db.get_connection()
    r = conn.execute("SELECT days, sfa_state, checked_at, updated_at FROM ip_templates WHERE year=? AND month=?",
                     (year, month)).fetchone()
    conn.close()
    if r:
        days = {int(k): v for k, v in json.loads(r[0] or "{}").items()}
        return {"year": year, "month": month, "days": days, "sfa_state": r[1], "checked_at": r[2],
                "saved": True, "month_name": MONTHS[month - 1].title()}
    return {"year": year, "month": month, "days": proposed_template(year, month), "sfa_state": "", "checked_at": "",
            "saved": False, "month_name": MONTHS[month - 1].title()}


def save_template(year, month, days):
    n = calendar.monthrange(int(year), int(month))[1]
    clean = {}
    for k, v in (days or {}).items():
        d, t = int(k), str(v).upper()
        if 1 <= d <= n and t in TYPES:
            clean[d] = t
    if len(clean) != n:
        return False, "Every day of the month needs a type."
    conn = db.get_connection()
    prev = conn.execute("SELECT sfa_state, checked_at FROM ip_templates WHERE year=? AND month=?",
                        (year, month)).fetchone()
    conn.execute("INSERT OR REPLACE INTO ip_templates (year, month, days, sfa_state, checked_at, updated_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (int(year), int(month), json.dumps(clean),
                                               prev[0] if prev else "", prev[1] if prev else "", _now()))
    conn.commit()
    conn.close()
    return True, "Saved."


def set_template_state(year, month, state):
    t = get_template(year, month)
    conn = db.get_connection()
    conn.execute("INSERT OR REPLACE INTO ip_templates (year, month, days, sfa_state, checked_at, updated_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (year, month, json.dumps(t["days"]), state, _now(), _now()))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------
def start_run(trigger, dry_run):
    conn = db.get_connection()
    cur = conn.execute("INSERT INTO ip_runs (started_at, trigger, dry_run) VALUES (?, ?, ?)",
                       (_now(), trigger, 1 if dry_run else 0))
    rid = cur.lastrowid
    conn.commit()
    conn.close()
    return rid


def finish_run(rid, status, message="", log=""):
    conn = db.get_connection()
    conn.execute("UPDATE ip_runs SET finished_at=?, status=?, message=?, log=? WHERE id=?",
                 (_now(), status, message, log, rid))
    conn.commit()
    conn.close()


def list_runs(limit=15):
    conn = db.get_connection()
    rows = conn.execute("SELECT id, started_at, finished_at, trigger, dry_run, status, message FROM ip_runs "
                        "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(zip(["id", "started_at", "finished_at", "trigger", "dry_run", "status", "message"], r)) for r in rows]


def run_log(rid):
    conn = db.get_connection()
    r = conn.execute("SELECT log, message FROM ip_runs WHERE id=?", (rid,)).fetchone()
    conn.close()
    return (r[0] or r[1] or "") if r else ""


# ---------------------------------------------------------------------------
# The Excel template (for planners typed in rather than photographed)
# ---------------------------------------------------------------------------
def make_template(path, year=None, month=None, territory="", rep="", distributor=""):
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    today = date.today()
    if not (year and month):
        year, month = (today.year + (today.month == 12), today.month % 12 + 1)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Planner"
    ws["A1"] = "Route wise Target Planner"
    ws["A1"].font = Font(bold=True, size=14)
    meta = [("Month", f"{MONTHS[month - 1].title()}/{str(year)[2:]}"), ("Territory", territory),
            ("TSO/CSR Name", rep), ("Distributor Name", distributor)]
    for i, (k, v) in enumerate(meta, start=3):
        ws.cell(i, 1, k).font = Font(bold=True)
        ws.cell(i, 2, v)
    heads = ["Date", "Day", "Route No (SFA Code)", "Route Name", "Day Target", "Note"]
    thin = Side(style="thin", color="999999")
    for c, h in enumerate(heads, start=1):
        cell = ws.cell(8, c, h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="8B1A1A")
        cell.alignment = Alignment(horizontal="center")
    grey = PatternFill("solid", fgColor="DDDDDD")
    n = calendar.monthrange(year, month)[1]
    for d in range(1, n + 1):
        r = 8 + d
        wd = date(year, month, d).weekday()
        ws.cell(r, 1, f"{d}/{MONTHS[month - 1][:3].title()}")
        ws.cell(r, 2, WEEKDAYS[wd])
        for c in range(1, 7):
            ws.cell(r, c).border = Border(top=thin, bottom=thin, left=thin, right=thin)
            if wd == 6:
                ws.cell(r, c).fill = grey
    ws.cell(9 + n, 1, "Total").font = Font(bold=True)
    for col, w in zip("ABCDEF", (10, 12, 20, 44, 14, 20)):
        ws.column_dimensions[col].width = w
    wb.save(path)
    return path
