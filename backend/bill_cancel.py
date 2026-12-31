"""
bill_cancel.py
Bill Cancellation: invoices that reps / sales staff ask to cancel in the watched WhatsApp groups are cancelled in SFA
(as an invoice delivery return) and the photo is reacted to. Writes to SFA — dry run by default (everything filled in,
SAVE not pressed, no reaction or reply) until you switch it off after testing on the test distributor.

A run (each part in its own browser; WhatsApp uses Chimera's linked WhatsApp profile, as the report sending does):
  1  WhatsApp   each group: the day's photos nobody has dealt with yet (no reaction from you or from the people on
                your "also cancel invoices" list) are saved, with their caption and the sender's next message
  2  reading    each new photo is read by the reader chosen in Itinerary Update (Claude or Gemini): is it an invoice,
                its number, net amount, date. A clear number + a cancel word -> cancelled automatically. Odd wording /
                no cancel word -> waits for your approval (with a screenshot of the chat). A number it can't read ->
                waits for you to type it.
  3  SFA        each invoice to cancel: View Invoices for the message's day -> the row. Not there -> the rep is asked to
                sync (a reply to the photo, once) and the invoice is tagged and looked for again on every run. Already
                returned -> just reacted to. Territory / amount different from the photo -> waits for your approval.
                Otherwise Add Invoice Delivery Return with your Return Type and Reasons -> SAVE -> Yes -> OK, then
                checked again on View Invoices.
  4  WhatsApp   reacts with your emoji to every photo cancelled, and sends the "please sync" replies.

Modes:  auto     the scheduled run / Run now: today's messages in the watched groups (and tagged invoices)
        scan     Find requests: one day, the groups you pick — read only, for the pop-up
        process  the invoices you ticked in the pop-up (and approvals / typed numbers): SFA, then reactions
        options  read Return Type / Reasons from SFA for Setup (nothing saved)
Stop ends it between invoices; an invoice is never half-saved.
"""

import asyncio
import json
import os
import re
import tempfile
import threading
import time
from datetime import date, datetime, timedelta

import automation_store as AS
import bill_cancel_store as BS
import bill_cancel_sfa as BF
import bill_cancel_wa as BW
import itinerary_planner as IP
import sfa_automation as SA
import sfa_config
import sfa_store
import whatsapp_sender as WS

BC_VERSION = "2026-12-31a"          # the screen (bill_cancel.js) checks it matches
LOCK_LANE = "sales"
LIVE = SA.LiveState("billcancel")
_ACTIVE = {"loop": None, "browser": None, "thread": None}
SHOT_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "screenshots", "bill_cancel")
STEP_LABELS = {"find": "Find in SFA", "check": "Check", "cancel": "Cancel", "verify": "Verify"}
INV_STEPS = ["find", "check", "cancel", "verify"]
ME = ("you", "ඔබ", "நீங்கள்")


class Cancelled(Exception):
    pass


# What Bill Cancellation uses from Chimera's other files. If one of those files is from an older update, the screen says
# which file to replace (instead of failing on the first missing piece).
NEEDS = {
    "itinerary_planner.py": ("itinerary_planner", ["READERS", "DEFAULT_MODEL", "ReadError", "_ask_claude", "_ask_gemini",
                                                    "_image_block", "api_key", "key_info", "known_territories", "similarity"]),
    "whatsapp_sender.py": ("whatsapp_sender", ["PROFILE_WAIT_SECONDS", "WA", "WAError", "_click", "_dump_page", "_first",
                                                "_open_chat", "_reset_screen", "_send_text", "_session", "force_stop",
                                                "linked_status", "SEL_PENDING_LIST"]),
    "sfa_automation.py": ("sfa_automation", ["LiveState", "OPTION_SEL", "PANEL_SEL", "StepError", "_close_panel",
                                              "_ensure_logged_in", "_find_button", "_find_field", "_launch", "_login",
                                              "_open_panel", "_settle", "fill_filter", "goto"]),
    "loading_create.py": ("loading_create", ["_dialog", "_dismiss"]),
    "sequence_store.py": ("sequence_store", ["squash"]),
    "sfa_store.py": ("sfa_store", ["excluded_territories", "is_excluded"]),
    "automation_store.py": ("automation_store", ["acquire_lock", "release_lock", "lock_holder", "get_automation_settings"]),
    "lanes.py": ("lanes", ["busy_message"]),
    "desktop_notify.py": ("desktop_notify", ["event"]),
    "browser_timeouts.py": ("browser_timeouts", ["set_logger"]),
}


def self_check():
    """-> list of 'backend\\file.py (missing: a, b)' for every file that's older than this update."""
    import importlib
    out = []
    for fname, (mod, names) in NEEDS.items():
        try:
            m = importlib.import_module(mod)
        except Exception as e:
            out.append(f"backend\\{fname} (can't be loaded: {type(e).__name__}: {e})")
            continue
        miss = [n for n in names if not hasattr(m, n)]
        if mod == "automation_store" and "sales" not in getattr(m, "LANES", ()):
            miss.append("the 'sales' lane")
        if miss:
            out.append(f"backend\\{fname} (missing: {', '.join(miss)})")
    return out


def settings():
    s = AS.get_automation_settings()
    b = BS.settings()
    return {**b, "timeout_ms": int(s.get("page_timeout_seconds") or 60) * 1000,
            "headless": s.get("headless", "1") == "1", "wa_headless": s.get("wa_show_browser") != "1",
            "reader": s.get("ip_reader") if s.get("ip_reader") in getattr(IP, "READERS", {"claude": 1}) else "claude",
            "model": s.get("ip_model") or IP.DEFAULT_MODEL, "gemini_model": s.get("ip_gemini_model", ""),
            "auto": s.get("auto_bill_cancel", "1") == "1", "paused": s.get("paused") == "1"}


def _check():
    if LIVE.cancelled():
        raise Cancelled()


def _log(msg, level="info", lane=None):
    LIVE.log(msg, lane=lane, level=level)


async def _shot(page, name):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        p = os.path.join(SHOT_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9]+', '_', name)[:70]}.png")
        await page.screenshot(path=p, full_page=True)
        return p
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Reading the photos (Claude / Gemini — the reader set in Itinerary Update)
# ---------------------------------------------------------------------------
READ_PROMPT = """This picture was posted in a sales team's WhatsApp group. It may be a SalesPro SFA invoice: a phone
screenshot of "Invoice Preview" or a photo of a printed bill. Read it and answer with JSON only:
{"is_invoice": true/false,
 "invoice_no": "the invoice number exactly as printed, with any prefix (e.g. INV/1000/496/80/495/001238 or SMMT/INV/1000/506/38/505/00003) — put ? for any character you can't read for sure; '' if none",
 "sure": true/false (false if any character of the number is unclear, cut off or blurred),
 "net_amount": "Net Amount as printed, e.g. 7,646.00 ('' if not shown)",
 "date": "the invoice date as YYYY-MM-DD ('' if not shown)",
 "customer": "the customer / outlet name ('' if not shown)"}
Don't guess digits. Don't add anything else."""


def read_photo(path, st):
    """-> {'is_invoice', 'invoice_no', 'sure', 'net_amount', 'date', 'customer'}. Raises IP.ReadError."""
    reader = st["reader"]
    key = IP.api_key(reader)
    if not key:
        raise IP.ReadError(f"No {IP.READERS[reader]} API key yet — add it in Itinerary Update › Settings.")
    block = IP._image_block(path)
    if reader == "gemini":
        text, _m = IP._ask_gemini(block, READ_PROMPT, (st.get("gemini_model") or "").strip(), key)
    else:
        text = IP._ask_claude(block, READ_PROMPT, st["model"], key, timeout=120)
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    a, b = t.find("{"), t.rfind("}")
    try:
        obj = json.loads(t[a:b + 1]) if a >= 0 else {}
    except ValueError:
        obj = {}
    if not isinstance(obj, dict) or "is_invoice" not in obj:
        raise IP.ReadError("The reader's answer couldn't be understood.")
    return obj


def territory_in(text, known=None):
    """A known SFA territory written in the caption ('' if none): 'Plz cancel this bill Anuradhapura' -> Anuradhapura."""
    known = known if known is not None else IP.known_territories()
    low = BS.squash(text)
    words = [BS.squash(w) for w in re.findall(r"[A-Za-z]{4,}", text or "")]
    best, score = "", 0.0
    for t in known:
        q = BS.squash(t)
        if len(q) >= 4 and q in low:
            if len(q) > score:
                best, score = t, len(q)
    if best:
        return best
    for t in known:
        q = BS.squash(t)
        for w in words:
            s = IP.similarity(w, q)
            if s >= 0.82 and s > score:
                best, score = t, s
    return best


def classify(r, got, bs, known=None):
    """What a freshly read photo becomes. -> dict of columns to update."""
    if not got.get("is_invoice"):
        return {"status": "not_invoice", "reason": "Not an invoice."}
    raw = str(got.get("invoice_no") or "").strip()
    inv = BS.norm_invoice(raw)
    out = {"invoice_read": raw, "photo_amount": str(got.get("net_amount") or ""), "photo_date": str(got.get("date") or ""),
           "photo_customer": str(got.get("customer") or "")[:120],
           "territory_text": r.get("territory_text") or territory_in(r.get("caption", ""), known)}
    if not inv or "?" in raw or got.get("sure") is False:
        return {**out, "status": "unreadable", "invoice_no": inv if got.get("sure") is not False else "",
                "reason": "Chimera couldn't read the whole invoice number — type it."}
    out["invoice_no"] = inv
    dup = [x for x in BS.by_invoice(inv, r.get("id")) if x["status"] in ("cancelled", "already", "ready", "approved", "not_in_sfa")]
    if dup:
        d = dup[0]
        if d["status"] in ("cancelled", "already"):
            return {**out, "status": "already", "reason": f"Already cancelled (asked earlier by {d['sender'] or 'you'}, "
                                                           f"{d['msg_date']} {d['msg_time']})."}
        return {**out, "status": "skipped", "reason": f"Same invoice as the request from {d['sender'] or 'you'} "
                                                      f"({d['msg_time']}) — handled there."}
    word = BS.cancel_word_in(r.get("caption", ""), bs["cancel_words"])
    if word or bs.get("every_photo", True):     # every invoice photo shared there is a cancel request
        return {**out, "status": "ready", "cancel_word": word or "(every invoice photo)", "reason": ""}
    odd = BS.odd_words(r.get("caption", ""), bs["cancel_words"])
    why = (f"The message says “{odd[0]}”, which isn't one of your cancel words." if odd else
           "No cancel word with the photo." if not (r.get("caption") or "").strip() else
           f"The message (“{' '.join(r.get('caption', '').split())[:80]}”) has none of your cancel words.")
    return {**out, "status": "approval", "reason": why}


def read_new(st, log, ids=None):
    """Reads every photo saved but not read yet. -> number read."""
    rows = BS.query("status='unread'", order="id")
    if ids is not None:
        rows = [r for r in rows if r["id"] in ids]
    known = IP.known_territories()
    n = 0
    for r in rows:
        _check()
        if not r["image_path"] or not os.path.exists(r["image_path"]):
            BS.update(r["id"], status="unreadable", reason="The photo couldn't be saved from WhatsApp — open it there "
                                                          "and type the number.")
            continue
        try:
            got = read_photo(r["image_path"], st)
        except IP.ReadError as e:
            msg = str(e)
            if "API key" in msg or "refused the" in msg:
                BS.update(r["id"], status="unreadable",
                          reason=("No photo reader key — look at the photo and type the invoice number." if "API key yet" in msg
                                  else msg))
            else:
                BS.update(r["id"], reason=f"Couldn't read it yet: {msg}")
            log(f"Photo from {r['sender'] or r['chat']} {r['msg_time']}: {msg}", "warn")
            continue
        upd = classify(r, got, st, known)
        BS.update(r["id"], **upd)
        n += 1
        what = upd.get("invoice_no") or upd.get("invoice_read") or "—"
        log(f"{r['chat']} · {r['sender'] or '?'} {r['msg_time']}: "
            + ("not an invoice." if upd["status"] == "not_invoice" else f"{what} → {upd['status'].replace('_', ' ')}"
               + (f" ({upd['reason']})" if upd.get("reason") else "")))
    return n


# ---------------------------------------------------------------------------
# WhatsApp
# ---------------------------------------------------------------------------
def _wa(fn, headless):
    """Runs fn(page) in a WhatsApp Web session (waits its turn if WhatsApp is busy with another Chimera task)."""
    start, told = time.time(), False
    while not WS.WA.start("billcancel"):
        _check()
        if time.time() - start > WS.PROFILE_WAIT_SECONDS:
            raise WS.WAError("WhatsApp was still busy with another Chimera task after 15 minutes.")
        if not told:
            _log("WhatsApp is busy with another Chimera task — waiting for it to finish.", "warn")
            told = True
        time.sleep(2)
    orig = WS.WA.log

    def both(msg, level="info"):
        orig(msg, level)
        _log(msg, level, "WhatsApp")
    WS.WA.log = both
    try:
        import browser_timeouts as BT
        BT.set_logger(WS.WA.log)
    except Exception:
        pass
    try:
        res = asyncio.run(WS._session("billcancel", headless, fn))
        WS.WA.finish({"ok": True, "message": "Bill cancellation: WhatsApp done."})
        return res
    except Exception as e:
        WS.WA.finish({"ok": False, "message": str(e)[:300]})
        raise
    finally:
        try:
            del WS.WA.log
        except AttributeError:
            pass


def _pair_captions(msgs):
    """Each incoming photo gets its caption plus the same sender's text right after it (within 10 minutes, before
    their next photo) — reps often send the photo, then "Plz cancel this bill Anuradhapura"."""
    out = {}
    for i, m in enumerate(msgs):
        if m.get("outgoing") or not m.get("img"):
            continue
        parts = [m.get("text") or ""]
        who = m.get("member") or m.get("sender")
        t0 = _mins(m.get("time"))
        for n in msgs[i + 1:i + 6]:
            if (n.get("member") or n.get("sender")) != who:
                continue
            if n.get("img"):
                break
            if t0 is not None and _mins(n.get("time")) is not None and _mins(n["time"]) - t0 > 10:
                break
            if n.get("text"):
                parts.append(n["text"])
        if not any(p.strip() for p in parts):                       # nothing after it: the text just before
            for n in reversed(msgs[max(0, i - 2):i]):
                if (n.get("member") or n.get("sender")) == who and n.get("text") and not n.get("img") and \
                        t0 is not None and _mins(n.get("time")) is not None and 0 <= t0 - _mins(n["time"]) <= 3:
                    parts.append(n["text"])
                    break
        out[m["id"]] = "\n".join(p for p in parts if p.strip())
    return out


def _mins(t):
    m = re.match(r"^(\d{1,2}):(\d{2})$", t or "")
    return int(m[1]) * 60 + int(m[2]) if m else None


async def _scan_chat(page, chat, day, st, found):
    _check()
    _log(f"Reading {chat} for {day}…", lane="WhatsApp")
    msgs = await BW.read_day(page, chat, day, lambda m, lv="info": _log(m, lv, "WhatsApp"))
    caps = _pair_captions(msgs)
    photos = [m for m in msgs if m.get("img") and not m.get("outgoing")]
    transcript = []
    new = 0
    for m in msgs:
        tm = {"data_id": m["id"], "time": m.get("time", ""), "sender": m.get("sender", ""), "outgoing": m.get("outgoing"),
              "text": m.get("text", ""), "image_path": "", "reactions": m.get("rxText", "")}
        if m in photos:
            if await LIVE.checkpoint():
                raise Cancelled()
            key = f"{chat}|{m['id']}"
            old = BS.by_key(key)
            row = await BW.fresh_handles(page, m["id"]) or m
            names = await BW.reacted_by(page, row, _log) if row.get("rx") else []
            me = any(n.strip().lower() in ME for n in names)
            trusted = [n for n in names if BS.is_trusted(n, "", st["trusted"])]
            if old:
                tm["image_path"] = old["image_path"]
                if old["status"] not in BS.FINAL and not old["reacted_at"] and (me or trusted):
                    BS.update(old["id"], status="done_by_you" if me else "others", reacted_by=", ".join(names),
                              tagged=0, reason=("You had reacted to it." if me else f"{trusted[0]} reacted to it."))
                    _log(f"{chat} {m.get('time')}: {'you' if me else trusted[0]} reacted to it meanwhile — left alone.",
                         lane="WhatsApp")
                transcript.append(tm)
                continue
            if me or trusted:
                BS.add({"msg_key": key, "chat": chat, "data_id": m["id"], "msg_date": day, "msg_time": m.get("time", ""),
                        "sender": m.get("sender", ""), "sender_phone": m.get("phone", ""), "caption": caps.get(m["id"], ""),
                        "status": "done_by_you" if me else "others", "reacted_by": ", ".join(names),
                        "reason": "You had reacted to it." if me else f"{trusted[0]} reacted to it."})
                transcript.append(tm)
                continue
            path = await BW.save_photo(page, row, BW.photo_path(chat, day, m["id"]))
            shot = await BW.chat_shot(page, row, f"{chat}_{m.get('time', '')}")
            BS.add({"msg_key": key, "chat": chat, "data_id": m["id"], "msg_date": day, "msg_time": m.get("time", ""),
                    "sender": m.get("sender", ""), "sender_phone": m.get("phone", ""), "caption": caps.get(m["id"], ""),
                    "image_path": path, "shot_path": shot, "status": "unread", "reacted_by": ", ".join(names),
                    "reason": ""})
            tm["image_path"] = path
            new += 1
        transcript.append(tm)
    BS.save_messages(chat, day, transcript)
    found[chat] = {"messages": len(msgs), "photos": len(photos), "new": new}
    _log(f"{chat}: {len(msgs)} message(s) on {day}, {len(photos)} photo(s), {new} new.", lane="WhatsApp")


def scan(chats, day, st, headless):
    """WhatsApp part 1: the day's new photos in these groups, saved for reading. -> {chat: counts}."""
    found = {}

    async def fn(page):
        for chat in chats:
            try:
                await _scan_chat(page, chat, day, st, found)
            except WS.WAError as e:
                found[chat] = {"error": str(e)}
                _log(f"{chat}: {e}", "error", "WhatsApp")
        return found
    return _wa(fn, headless)


def act(st, headless, ids=None):
    """WhatsApp part 4: reactions on cancelled photos, 'please sync' replies. -> {'reacted': n, 'replied': n}."""
    react_rows = BS.to_react(ids)
    reply_rows = BS.to_reply(st["reply_once"], ids)
    if not react_rows and not reply_rows:
        return {"reacted": 0, "replied": 0}
    by_chat = {}
    for r in react_rows:
        by_chat.setdefault(r["chat"], []).append(("react", r))
    for r in reply_rows:
        by_chat.setdefault(r["chat"], []).append(("reply", r))
    done = {"reacted": 0, "replied": 0, "failed": 0}
    search = dict(BS.EMOJIS).get(st["emoji"], "")

    async def fn(page):
        for chat, items in by_chat.items():
            try:
                await WS._reset_screen(page)
                await WS._open_chat(page, chat)
                await page.wait_for_timeout(800)
            except WS.WAError as e:
                _log(f"{chat}: {e}", "error", "WhatsApp")
                done["failed"] += len(items)
                continue
            for what, r in items:
                if await LIVE.checkpoint():
                    raise Cancelled()
                try:
                    row = await BW.fresh_handles(page, r["data_id"])
                    if not row:
                        raise WS.WAError("the photo wasn't found in the chat any more")
                    if what == "react":
                        await BW.react(page, row, st["emoji"], search)
                        BS.update(r["id"], reacted_at=BS._now())
                        done["reacted"] += 1
                        _log(f"Reacted {st['emoji']} to {r['invoice_no'] or 'the photo'} ({r['sender']} {r['msg_time']}).",
                             lane="WhatsApp")
                    else:
                        await BW.reply(page, row, st["reply_text"])
                        BS.update(r["id"], replied_at=BS._now())
                        done["replied"] += 1
                        _log(f"Replied “{st['reply_text'][:60]}” to {r['invoice_no']} ({r['sender']} {r['msg_time']}).",
                             lane="WhatsApp")
                except WS.WAError as e:
                    done["failed"] += 1
                    _log(f"{chat} · {r['invoice_no']}: couldn't {what} — {e}", "warn", "WhatsApp")
        return done
    return _wa(fn, headless)


# ---------------------------------------------------------------------------
# SFA
# ---------------------------------------------------------------------------
async def _with_sfa(st, headless, body):
    from playwright.async_api import async_playwright
    cfg = sfa_config.load_config()
    async with async_playwright() as p:
        browser = await SA._launch(p, cfg.get("browser", "chrome"), headless)
        _ACTIVE.update(loop=asyncio.get_running_loop(), browser=browser)
        try:
            ctx = await browser.new_context(viewport={"width": 1500, "height": 950})
            page = await ctx.new_page()
            try:
                _ok, msg = await SA._login(page, cfg, st["timeout_ms"])
            except Exception as e:
                raise BF.StepError("login", e.message if isinstance(e, SA.StepError) else
                                   f"Couldn't reach SFA: {str(e).splitlines()[0]}")
            _log(msg)
            return await body(page, cfg)
        finally:
            _ACTIVE.update(loop=None, browser=None)
            try:
                await browser.close()
            except Exception:
                pass


def _amount_differs(photo, sfa):
    a, b = BS.amount_value(photo), BS.amount_value(sfa)
    return a is not None and b is not None and abs(a - b) > 1.0


def _territory_differs(written, sfa_terr):
    if not written or not sfa_terr:
        return False
    a, b = BS.squash(written), BS.squash(sfa_terr)
    return not (a == b or a in b or b in a or IP.similarity(a, b) >= 0.82)


async def cancel_one(page, cfg, st, r, idx, dry):
    lane = r["invoice_no"]
    LIVE.lane(idx, status="running", started=time.time())
    LIVE.step(idx, "find", "active")
    try:
        d = date.fromisoformat(r["msg_date"])
    except ValueError:
        d = date.today()
    day_from = (d - timedelta(days=max(0, int(st["look_back_days"])))).isoformat()
    res = await BF.find_invoice(page, cfg, st, r["invoice_no"], day_from, d.isoformat(), lambda m, lv="info": _log(m, lv, lane))
    BS.update(r["id"], last_checked=BS._now(), checks=(r["checks"] or 0) + 1)
    LIVE.step(idx, "find", "done")
    rows = res["rows"]
    if not rows:
        span = day_from + (f" – {d.isoformat()}" if day_from != d.isoformat() else "")
        BS.update(r["id"], status="not_in_sfa", tagged=1, tag_since=r["tag_since"] or BS._now(),
                  reason=f"Not in SFA's invoice list for {span} yet — the rep is asked to sync; looked for again on every run.")
        for s in ("check", "cancel", "verify"):
            LIVE.step(idx, s, "skipped")
        LIVE.lane(idx, status="done", message="Not in SFA yet — tagged.")
        _log(f"{r['invoice_no']} isn't in SFA's invoice list yet — tagged" + (" (asking the rep to sync)." if not r["replied_at"]
             else ", looked for again on every run."), "warn", lane)
        return "not_in_sfa"
    if len(rows) > 1:
        msg = f"SFA listed {len(rows)} invoices with that number — check it in SFA."
        BS.update(r["id"], status="failed", reason=msg)
        LIVE.lane(idx, status="failed", message=msg)
        return "failed"
    row = rows[0]
    BS.update(r["id"], sfa_territory=row["territory"], sfa_amount=row["net"] or row["final_net"], sfa_customer=row["customer"],
              sfa_rep=row["rep"], tagged=0)
    LIVE.step(idx, "check", "active")
    if row["returned"]:
        BS.update(r["id"], status="already", sfa_return=row["returned"],
                  reason=f"SFA already shows “{row['returned']}” for it — reacting so nobody does it again.")
        for s in ("check", "cancel", "verify"):
            LIVE.step(idx, s, "skipped")
        LIVE.lane(idx, status="done", message=f"Already returned in SFA ({row['returned']}).")
        _log(f"{r['invoice_no']}: SFA already shows {row['returned']} — not cancelled again.", lane=lane)
        return "already"
    if st["skip_locked"] and sfa_store.is_excluded(row["territory"], sfa_store.excluded_territories()):
        msg = f"{row['territory']} is on the locked territories list (Settings › Report Rules) — left alone."
        BS.update(r["id"], status="skipped", reason=msg)
        LIVE.lane(idx, status="skipped", message=msg)
        return "skipped"
    if not r["approved"]:
        why = []
        if st["check_amount"] and _amount_differs(r["photo_amount"], row["net"] or row["final_net"]):
            why.append(f"the photo says {r['photo_amount']} but SFA has {row['net'] or row['final_net']}")
        if _territory_differs(r["territory_text"], row["territory"]):
            why.append(f"the message says {r['territory_text']} but SFA has {row['territory']}")
        if why:
            msg = "Check before cancelling: " + "; ".join(why) + "."
            BS.update(r["id"], status="approval", reason=msg)
            LIVE.step(idx, "check", "failed")
            LIVE.lane(idx, status="done", message=msg)
            _log(f"{r['invoice_no']}: {msg} Waiting for your approval.", "warn", lane)
            return "approval"
    LIVE.step(idx, "check", "done")
    LIVE.step(idx, "cancel", "active")
    say = lambda m, lv="info": _log(m, lv, lane)
    try:
        out = await BF.cancel(page, cfg, st, row, st, dry, say, _shot)
    except BF.OutletNotApproved as e:
        # a new outlet: approve the pending outlets (Outlet Activation Approval › Bulk Approve), then cancel again
        if not st.get("approve_outlets", True):
            raise BF.StepError("cancel", f"{e.message} — approve the outlet in SFA (Outlet Activation Approval), then cancel "
                                         "it again. (Approving them by itself is off in Bill Cancellation › Setup.)")
        say(f"SFA says the outlet of {r['invoice_no']} is not approved (a new outlet) — approving the pending outlets, "
            "then cancelling it again.", "warn")
        got = await BF.approve_outlets(page, cfg, st, say, _shot)
        if not got["approved"]:
            raise BF.StepError("cancel", f"{e.message} — but Outlet Activation Approval has no pending outlets from "
                                         f"{date.today().replace(day=1):%d %b} to today. Approve it in SFA, then cancel it again.")
        names = ", ".join(got["names"][:12]) + (f" and {len(got['names']) - 12} more" if len(got["names"]) > 12 else "")
        say(f"Approved {got['approved']} outlet(s) in SFA" + (f": {names}" if names else "") + ".")
        res = await BF.find_invoice(page, cfg, st, r["invoice_no"], day_from, d.isoformat(), say)
        if len(res["rows"]) != 1:
            raise BF.StepError("cancel", "The outlets were approved, but the invoice couldn't be found again — cancel it again.")
        row = res["rows"][0]
        try:
            out = await BF.cancel(page, cfg, st, row, st, dry, say, _shot)
        except BF.OutletNotApproved as e2:
            raise BF.StepError("cancel", f"{e2.message} — still, after approving {got['approved']} outlet(s). "
                                         "Check the outlet in SFA (Outlet Activation Approval).")
    if out == "dry_run":
        LIVE.step(idx, "cancel", "skipped")
        LIVE.step(idx, "verify", "skipped")
        BS.update(r["id"], status="dry_run", reason="Dry run — Return Type and Reasons filled in, SAVE not pressed.")
        LIVE.lane(idx, status="done", message="Dry run — filled in, not saved.")
        return "dry_run"
    LIVE.step(idx, "cancel", "done")
    LIVE.step(idx, "verify", "active")
    again = await BF.find_invoice(page, cfg, st, r["invoice_no"], day_from, d.isoformat(), lambda m, lv="info": _log(m, lv, lane))
    shown = (again["rows"][0]["returned"] if again["rows"] else "")
    if not shown:
        msg = "SFA said “Good job!” but View Invoices doesn't show a delivery return on it yet — check it in SFA."
        BS.update(r["id"], status="failed", reason=msg, cancelled_at=BS._now())
        LIVE.step(idx, "verify", "failed")
        LIVE.lane(idx, status="failed", message=msg)
        return "failed"
    BS.update(r["id"], status="cancelled", sfa_return=shown, cancelled_at=BS._now(), reason="")
    LIVE.step(idx, "verify", "done")
    LIVE.lane(idx, status="done", message=f"Cancelled — SFA shows {shown}.")
    _log(f"{r['invoice_no']} cancelled — View Invoices shows {shown}.", lane=lane)
    return "cancelled"


def sfa_part(reqs, st, headless, dry, lane_offset):
    totals = {}

    async def body(page, cfg):
        for k, r in enumerate(reqs):
            if await LIVE.checkpoint():
                raise Cancelled()
            idx = lane_offset + k
            try:
                out = await cancel_one(page, cfg, st, BS.get(r["id"]), idx, dry)
            except BF.StepError as e:
                out = "failed"
                BS.update(r["id"], status="failed", reason=e.message)
                LIVE.step(idx, e.step if e.step in INV_STEPS else "cancel", "failed")
                LIVE.lane(idx, status="failed", message=e.message)
                _log(f"{r['invoice_no']}: {e.message}", "error", r["invoice_no"])
            totals[out] = totals.get(out, 0) + 1
        return totals
    asyncio.run(_with_sfa(st, headless, body))
    return totals


# ---------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------
def _lane(name, steps):
    return {"name": name, "status": "queued", "message": "", "steps": {s: "pending" for s in steps}, "elapsed": 0,
            "started": None}


def run(mode="auto", trigger="manual", day=None, chats=None, ids=None, headless=None, dry_run=None):
    st = settings()
    day = day or date.today().isoformat()
    dry = st["dry_run"] if dry_run is None else bool(dry_run)
    show = headless is False
    sfa_headless = False if show else st["headless"]
    wa_headless = False if show else st["wa_headless"]
    chats = [c for c in (chats if chats is not None else st["chats"]) if c]
    if mode == "review":
        chats = chats or ["-"]
    if mode in ("auto", "scan", "browse") and not chats:
        msg = "No WhatsApp groups are set — add them in Bill Cancellation › Setup."
        LIVE.reset(kind=mode, trigger=trigger)
        LIVE.set(active=False, phase="done", result={"ok": False, "status": "failed", "message": msg})
        return {"ok": False, "status": "failed", "message": msg}
    needs_sfa = mode in ("auto", "process", "options")
    if needs_sfa and not AS.acquire_lock(lane=LOCK_LANE, owner=f"bill cancellation ({datetime.now():%H:%M})"):
        holder = AS.lock_holder(LOCK_LANE) or {}
        msg = f"Another bill cancellation run is already in progress ({holder.get('owner', 'unknown')})."
        LIVE.reset(kind=mode, trigger=trigger)
        LIVE.set(active=False, phase="done", result={"ok": False, "status": "busy", "message": msg})
        return {"ok": False, "status": "busy", "message": msg}
    LIVE.reset(kind=mode, trigger=trigger, dry_run=dry and mode != "scan", report_date=day, lanes=[])
    rid = BS.start_run(trigger, mode, dry)
    LIVE.set(run_id=rid)
    summary = {}
    try:
        if mode == "options":
            res = _options(st, sfa_headless)
            return _finish(rid, "done", res, needs_sfa)
        if mode in ("browse", "review"):
            status, msg, now_ids = _browse(st, day, chats, dry) if mode == "browse" else _review(ids, dry)
            if not now_ids:
                return _finish(rid, status, msg, needs_sfa)
            # "Cancel … in SFA now" in the box inside WhatsApp: straight on to SFA with just those, like
            # Bill Cancellation › Cancel selected invoices
            if not AS.acquire_lock(lane=LOCK_LANE, owner=f"bill cancellation ({datetime.now():%H:%M})"):
                holder = AS.lock_holder(LOCK_LANE) or {}
                return _finish(rid, "done", msg + f" They weren't cancelled yet: another bill cancellation run is going "
                                                  f"({holder.get('owner', 'unknown')}) — press Cancel selected invoices when it ends.",
                               False)
            needs_sfa, mode, ids = True, "process", now_ids
            _log(f"{len(now_ids)} invoice(s) from WhatsApp — cancelling them in SFA now.")
            if dry:
                _log("DRY RUN — invoices are filled in SFA but not saved, and nothing is reacted to or replied in WhatsApp.")
        if mode in ("auto", "scan"):
            LIVE.set(lanes=[_lane("WhatsApp · find requests", ["read", "photos"])], phase="whatsapp")
            LIVE.lane(0, status="running", started=time.time())
            LIVE.step(0, "read", "active")
            if dry and mode == "auto":
                _log("DRY RUN — invoices are filled in SFA but not saved, and nothing is reacted to or replied in WhatsApp.")
            found = scan(chats, day, st, wa_headless)
            LIVE.step(0, "read", "done")
            LIVE.step(0, "photos", "active")
            summary["photos"] = sum(v.get("new", 0) for v in found.values())
            n = read_new(st, _log)
            LIVE.step(0, "photos", "done")
            errs = [f"{c}: {v['error']}" for c, v in found.items() if v.get("error")]
            LIVE.lane(0, status="failed" if errs and len(errs) == len(found) else "done",
                      message="; ".join(errs) or f"{summary['photos']} new photo(s), {n} read.")
            if mode == "scan":
                rows = BS.for_day(day, chats)
                msg = (f"{len(rows)} invoice photo(s) on {day}" + (f" — {'; '.join(errs)}" if errs else "") + ".")
                return _finish(rid, "failed" if errs and len(errs) == len(found) else "done", msg, needs_sfa)
        _check()
        reqs = BS.to_cancel(ids=ids, include_tagged=mode == "auto", tag_days=int(st["tag_days"]))
        lanes = LIVE.snapshot()["lanes"]
        off = len(lanes)
        if reqs:
            LIVE.set(lanes=lanes + [_lane(f"{r['invoice_no']} · {r['territory_text'] or r['chat'] or 'typed'}", INV_STEPS)
                                    for r in reqs], phase="sfa")
            summary.update(sfa_part(reqs, st, sfa_headless, dry, off))
        _check()
        if not dry:
            LIVE.set(phase="whatsapp")
            done = act(st, wa_headless, ids=None if mode == "auto" else ids)
            summary.update({k: v for k, v in done.items() if v})
        if mode == "auto":
            _tag_reminders(st)
        return _finish(rid, "done" if not summary.get("failed") else "partial", _summary_text(summary, dry), needs_sfa)
    except Cancelled:
        return _finish(rid, "cancelled", "Stopped by you.", needs_sfa)
    except (BF.StepError, WS.WAError) as e:
        return _finish(rid, "failed", getattr(e, "message", None) or str(e), needs_sfa)
    except Exception as e:
        if LIVE.cancelled():
            return _finish(rid, "cancelled", "Stopped by you.", needs_sfa)
        return _finish(rid, "failed", f"Unexpected error: {type(e).__name__}: {e}", needs_sfa)


def _browse(st, day, chats, dry=False):
    """'I'll look myself': WhatsApp opens (always visible) on the first group at the day, Chimera's box collects the
    numbers you type. -> (status, message, ids to cancel now — [] unless you pressed "Cancel … in SFA now")"""
    LIVE.set(lanes=[_lane(f"WhatsApp · you look ({day})", ["open", "you"])], phase="whatsapp")
    LIVE.lane(0, status="running", started=time.time())
    LIVE.step(0, "open", "active")

    async def fn(page):
        LIVE.step(0, "open", "done")
        LIVE.step(0, "you", "active")
        return await BW.browse(page, day, chats, lambda m, lv="info": _log(m, lv, "WhatsApp"), LIVE.cancelled,
                               reader=crop_reader(st), dry=dry)
    res = _wa(fn, False)
    if res.get("stopped"):
        raise Cancelled()
    if not res.get("done"):
        LIVE.step(0, "you", "skipped")
        LIVE.lane(0, status="done", message="Closed without sending numbers.")
        return "done", ("Closed WhatsApp — no numbers were sent." if not res.get("timeout") else
                        "Nothing was sent within an hour, so WhatsApp was closed."), []
    ids, problems = BS.add_browsed(res["entries"], day)
    LIVE.step(0, "you", "done")
    LIVE.lane(0, status="done", message=f"{len(ids)} number(s) received.")
    now = bool(res.get("now")) and bool(ids)
    msg = (f"{len(ids)} invoice number(s) from WhatsApp." if now else
           f"{len(ids)} invoice number(s) from WhatsApp are ready — tick them and press Cancel selected invoices.")
    if problems:
        msg += " Not added: " + "; ".join(problems) + "."
    LIVE.set(browse_ids=ids)
    return "done", msg, (ids if now else [])


def crop_reader(st=None):
    """✂ Read from photo: -> async fn(png bytes) -> (text, who read it). Windows' own text recognition first (free,
    offline); if it can't (not installed / nothing read) and a photo reader key is set, Claude or Gemini reads it."""
    try:
        import screen_text as SCR
    except ImportError:                       # the helper file is missing: only the photo reader key can read
        SCR = None
    st = st or settings()

    async def read(png):
        ok, why = SCR.available() if SCR else (False, "screen_text.py is missing from the backend folder")
        if ok:
            try:
                text = await SCR.windows_ocr(png)
                if SCR.invoice_in(text)[0] or not IP.api_key(st["reader"]):
                    return text, "Windows"
            except Exception as e:
                why = str(e)
        if IP.api_key(st["reader"]):
            path = os.path.join(tempfile.gettempdir(), f"chimera_crop_{int(time.time() * 1000)}.png")
            with open(path, "wb") as f:
                f.write(png)
            try:
                got = await asyncio.to_thread(read_photo, path, st)
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            return str(got.get("invoice_no") or ""), IP.READERS.get(st["reader"], st["reader"]).split(" ")[0]
        raise RuntimeError(why or "Nothing can read photos on this PC.")
    return read


def _review(ids=None, dry=False):
    """'Check them in WhatsApp': WhatsApp goes to each unclear photo in turn; the numbers you type there approve them.
    ids: these requests (else every photo waiting for its number). -> (status, message)"""
    rows = [r for r in BS.query("status IN ('unreadable','approval') AND data_id<>''", order="chat, msg_date, msg_time, id")
            if ids is None or r["id"] in ids]
    if not rows:
        return "done", "No photos are waiting for you to check.", []
    items = [{"id": r["id"], "chat": r["chat"], "data_id": r["data_id"], "day": r["msg_date"], "time": r["msg_time"],
              "sender": r["sender"], "read": r["invoice_read"], "guess": r["invoice_no"] or "", "terr": r["territory_text"]}
             for r in rows]
    LIVE.set(lanes=[_lane(f"WhatsApp · you check {len(items)} photo(s)", ["open", "you"])], phase="whatsapp")
    LIVE.lane(0, status="running", started=time.time())
    LIVE.step(0, "open", "active")

    async def fn(page):
        LIVE.step(0, "open", "done")
        LIVE.step(0, "you", "active")
        return await BW.review(page, items, lambda m, lv="info": _log(m, lv, "WhatsApp"), LIVE.cancelled,
                               reader=crop_reader(), dry=dry)
    res = _wa(fn, False)
    if res.get("stopped"):
        raise Cancelled()
    if not res.get("done"):
        LIVE.step(0, "you", "skipped")
        LIVE.lane(0, status="done", message="Closed without sending numbers.")
        return "done", "Closed WhatsApp — nothing was changed.", []
    approved, skipped, problems = [], 0, []
    for k, v in (res.get("values") or {}).items():
        rid = int(k)
        if v.get("skip"):
            BS.decide(rid, "skip")
            skipped += 1
            continue
        if not (v.get("inv") or "").strip():
            continue
        ok, msg = BS.decide(rid, "approve", v["inv"], v.get("terr"))
        if ok:
            approved.append(rid)
        else:
            problems.append(f"{v['inv']}: {msg}")
    LIVE.step(0, "you", "done")
    LIVE.lane(0, status="done", message=f"{len(approved)} number(s) typed, {skipped} skipped.")
    LIVE.set(browse_ids=approved)
    msg = f"{len(approved)} photo(s) now have their number and are ready to cancel" + (f", {skipped} skipped" if skipped else "") + "."
    if problems:
        msg += " Not changed: " + "; ".join(problems) + "."
    return "done", msg, (approved if res.get("now") else [])


def _summary_text(s, dry):
    parts = [f"{s['photos']} new photo(s)" if s.get("photos") else "",
             f"{s['cancelled']} cancelled" if s.get("cancelled") else "",
             f"{s['dry_run']} filled in (dry run)" if s.get("dry_run") else "",
             f"{s['already']} already returned" if s.get("already") else "",
             f"{s['not_in_sfa']} not in SFA yet" if s.get("not_in_sfa") else "",
             f"{s['approval']} need your approval" if s.get("approval") else "",
             f"{s['reacted']} reacted" if s.get("reacted") else "",
             f"{s['replied']} asked to sync" if s.get("replied") else "",
             f"{s['failed']} failed" if s.get("failed") else ""]
    c = BS.counts()
    if c["needs_you"]:
        parts.append(f"{c['needs_you']} waiting for you")
    return (", ".join(p for p in parts if p) or "Nothing new.") + ("" if not dry else " (dry run)")


def _options(st, headless):
    async def body(page, cfg):
        return await BF.read_options(page, cfg, st, st["return_type"], _log)
    out = asyncio.run(_with_sfa(st, headless, body))
    BS.save_settings({"options": {**out, "read_at": BS._now()}})
    return (f"Read {len(out.get('return_types') or [])} return type(s) and {len(out.get('reasons') or [])} reason(s) "
            "from SFA.")


def _tag_reminders(st):
    today = date.today().isoformat()
    late = [r for r in BS.overdue_tags(int(st["tag_days"])) if r["reminded_on"] != today]
    if not late:
        return
    for r in late:
        BS.update(r["id"], reminded_on=today)
    try:
        import desktop_notify
        desktop_notify.event("approval", "billcancel", f"{len(late)} invoice(s) still not in SFA",
                             ", ".join(f"{r['invoice_no']} ({r['territory_text'] or r['chat']})" for r in late[:3])
                             + (" …" if len(late) > 3 else "") + f" — tagged over {st['tag_days']} day(s) ago.",
                             action="bill-cancel", tag=f"bc-tags-{today}")
    except Exception:
        pass


def _finish(rid, status, msg, release):
    ok = status in ("done", "nothing")
    _log(msg, "info" if ok else "error")
    BS.finish_run(rid, status, msg, log_text())
    if release:
        AS.release_lock(lane=LOCK_LANE)
    c = BS.counts()
    res = {"ok": ok, "status": status, "message": msg, "run_id": rid, "needs_you": c["needs_you"]}
    LIVE.set(active=False, phase="done", result=res)
    return res


def evening_check(trigger="scheduled"):
    """The evening job: no browser — tells you (Windows notification) to look for requests posted after the last
    automatic run, with what's already waiting for you."""
    c = BS.counts()
    body = "Time to look for cancel requests posted after the last automatic run."
    if c["needs_you"]:
        body += f" {c['needs_you']} request(s) are also waiting for you."
    if c["not_in_sfa"]:
        body += f" {c['not_in_sfa']} invoice(s) are tagged (not in SFA yet)."
    try:
        import desktop_notify
        desktop_notify.event("approval", "billcancel", "Evening bill check", body, action="bill-cancel-find",
                             tag=f"bc-evening-{date.today().isoformat()}")
    except Exception:
        pass
    rid = BS.start_run(trigger, "evening", False)
    BS.finish_run(rid, "done", "Reminded you to run the evening check. " + body, "")
    return {"ok": True, "status": "done", "message": "Reminder shown. " + body}


def start_background(**kw):
    import lanes
    if kw.get("mode", "auto") != "scan":
        busy = lanes.busy_message(LOCK_LANE)
        if busy:
            return {"ok": False, "message": busy}
    if LIVE.snapshot().get("active"):
        return {"ok": False, "message": "Bill cancellation is already running."}
    LIVE.reset(kind=kw.get("mode", "auto"), trigger=kw.get("trigger", "manual"))

    def guarded():
        try:
            res = run(**kw)
        except Exception as e:
            res = {"ok": False, "status": "failed", "message": f"Unexpected error: {type(e).__name__}: {e}"}
            holder = AS.lock_holder(LOCK_LANE) or {}
            if str(holder.get("owner", "")).startswith("bill cancellation"):
                AS.release_lock(lane=LOCK_LANE)
        if LIVE.snapshot().get("active"):
            LIVE.set(active=False, phase="done", result=res if isinstance(res, dict) else
                     {"ok": False, "status": "failed", "message": "The run ended without a result."})

    t = threading.Thread(target=guarded, daemon=True, name="chimera-bill-cancel")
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
    if WS.WA.snapshot().get("action") == "billcancel" and WS.WA.snapshot().get("active"):
        WS.force_stop(timeout)
    t = _ACTIVE.get("thread")
    if LIVE.snapshot().get("active") and (t is None or not t.is_alive()):
        LIVE.set(active=False, phase="done", result={"ok": False, "status": "cancelled", "message": "Stopped by you."})
    return was


def log_text(s=None):
    s = s or LIVE.snapshot()
    out = [f"Chimera Bill Cancellation #{s.get('run_id') or '-'} · {s.get('kind', '')} · {s.get('trigger', '')}"
           + (" · DRY RUN" if s.get("dry_run") else ""), f"Started {s.get('started_at', '')}", ""]
    for ln in s.get("lanes", []):
        steps = ", ".join(f"{k}: {v}" for k, v in (ln.get("steps") or {}).items())
        out.append(f"[{ln.get('status')}] {ln.get('name')} — {ln.get('message', '')}  ({steps})")
    out.append("")
    for x in s.get("log", []):
        out.append(f"{x['t']} {('[' + x['lane'] + '] ') if x.get('lane') else ''}{x['level'].upper()}: {x['msg']}")
    if s.get("result"):
        out.append("")
        out.append(f"Result: {s['result'].get('status')} — {s['result'].get('message')}")
    return "\n".join(out)
