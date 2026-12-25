"""
bill_cancel_wa.py
Bill Cancellation's WhatsApp side, inside a whatsapp_sender session (same browser profile, lock and "don't close while
a message is still uploading" rules as the report sending):

  read_day(page, chat, day)   opens the group, scrolls back to the start of the day and reads every message of that
                              day: who sent it, when, its text, whether it has a photo (saved to disk) and its
                              reactions (and who reacted, from WhatsApp's own "N reaction" list)
  react(page, chat, data_id, emoji)   hovers the photo, opens the reaction tray and picks the emoji (WhatsApp's quick
                              reactions with one click; others through "More reactions" › search)
  reply(page, chat, data_id, text)    hovers the photo › menu › Reply, types the text and sends it
  chat_shot(page, data_id)    a screenshot of the chat around a message (for the approval pop-up)

WhatsApp Web changes its page now and then, so every reader here tries more than one way to find a thing, and when
a chat shows messages but none could be read, the page is saved (screenshot + outline) for a fix.
"""

import base64
import os
import re
import time
from datetime import date, datetime, timedelta

import whatsapp_sender as WS

IMG_ROOT = os.path.join(os.path.expanduser("~"), "Chimera", "data", "bill_cancel", "images")
SHOT_ROOT = os.path.join(os.path.expanduser("~"), "Chimera", "data", "bill_cancel", "chat_shots")
WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
MONTH_WORDS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                                "NOV", "DEC"])}

_ROWS_JS = r"""
(token) => {
  // Every message (and date chip) of the open chat, in order. A message: WhatsApp's id (data-id = true_/false_…),
  // in or out, the group member's id, the copyable header "[13:01, 25/12/2026] Name: ", its text, its photo, its
  // time, the name / phone shown on top of a group bubble, and its reactions.
  const main = document.querySelector('#main'); if (!main) return {ok: false, rows: []};
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const isMsgId = v => /^(true|false)_/.test(v || '');
  const msgs = [...main.querySelectorAll('[data-id]')].filter(e => isMsgId(e.getAttribute('data-id')));
  const tops = msgs.filter(m => !msgs.some(o => o !== m && o.contains(m)));
  // rows in order: the message list's rows (date chips are rows without a message id)
  let rowEls = [...main.querySelectorAll('[role=row]')];
  if (!rowEls.length) rowEls = tops;
  const out = [];
  let k = 0;
  for (const row of rowEls) {
    const m = isMsgId(row.getAttribute('data-id')) ? row : row.querySelector('[data-id]');
    if (!m || !isMsgId(m.getAttribute('data-id'))) {
      const t = norm(row.innerText);
      if (t && t.length <= 40 && !/\d{1,2}:\d{2}/.test(t)) out.push({kind: 'chip', text: t});
      continue;
    }
    k++;
    const id = m.getAttribute('data-id');
    const bubble = m.querySelector('.message-in, .message-out') || m;
    const outgoing = id.startsWith('true_') || !!m.querySelector('.message-out');
    const pre = (m.querySelector('[data-pre-plain-text]') || {getAttribute: () => ''}).getAttribute('data-pre-plain-text') || '';
    const texts = [...m.querySelectorAll('span.selectable-text, .copyable-text span[dir]')].filter(vis)
      .filter(s => !s.parentElement.closest('span.selectable-text')).map(s => norm(s.innerText)).filter(Boolean);
    const imgs = [...m.querySelectorAll('img')].filter(i => vis(i) && !i.classList.contains('emoji')
      && (i.naturalWidth >= 60 || i.offsetWidth >= 60) && /^(blob:|data:image|https?:)/.test(i.getAttribute('src') || ''));
    let img = '';
    if (imgs.length) {
      const big = imgs.sort((a, b) => (b.offsetWidth * b.offsetHeight) - (a.offsetWidth * a.offsetHeight))[0];
      img = `${token}-i${k}`; big.setAttribute('data-chimera-img', img);
    }
    const leaves = [...bubble.querySelectorAll('span, div')].filter(e => vis(e) && !e.children.length).map(e => norm(e.innerText)).filter(Boolean);
    const time = [...leaves].reverse().find(t => /^\d{1,2}[:.]\d{2}(\s?[ap]\.?m\.?)?$/i.test(t)) || '';
    let name = '', phone = '';
    for (const t of leaves.slice(0, 4)) {
      if (!name && /^~\s?\S/.test(t)) name = t.replace(/^~\s?/, '');
      else if (!phone && /^\+?\d[\d\s-]{7,}$/.test(t)) phone = t;
    }
    const auth = bubble.querySelector('[data-testid=author], span[aria-label^="Maybe "]');
    if (!name && auth) name = norm(auth.innerText).replace(/^~\s?/, '');
    // reactions: a button under the bubble whose label mentions reactions, or emoji-only chips
    let rx = row.querySelector('[aria-label*="reaction" i]:not([aria-label="React"])');
    if (rx && /^react$/i.test(norm(rx.getAttribute('aria-label')))) rx = null;
    let rxText = '';
    if (rx) {
      rxText = norm([...rx.querySelectorAll('img[alt]')].map(i => i.getAttribute('alt')).join('') + ' ' + norm(rx.innerText) + ' '
                    + (rx.getAttribute('aria-label') || ''));
      rx.setAttribute('data-chimera-rx', `${token}-r${k}`);
    }
    bubble.setAttribute('data-chimera-b', `${token}-b${k}`);
    out.push({kind: 'msg', id, outgoing, member: id.split('_').slice(3).join('_'), pre, text: texts.join('\n'),
              img, time, name, phone, rx: rx ? `${token}-r${k}` : '', rxText, bubble: `${token}-b${k}`});
  }
  return {ok: true, rows: out, msgs: tops.length};
}
"""

_SCROLLER_JS = r"""
(dy) => {
  // the scrolling message list of the open chat; dy < 0 scrolls up. -> {top, height, moved}
  const main = document.querySelector('#main'); if (!main) return null;
  const els = [...main.querySelectorAll('*')].filter(e => {
    const cs = getComputedStyle(e); return /(auto|scroll)/.test(cs.overflowY) && e.scrollHeight > e.clientHeight + 20; });
  const box = els.sort((a, b) => b.clientHeight - a.clientHeight)[0]; if (!box) return null;
  const before = box.scrollTop;
  if (dy === 'bottom') box.scrollTop = box.scrollHeight; else box.scrollTop = Math.max(0, box.scrollTop + dy * box.clientHeight);
  return {top: box.scrollTop, height: box.scrollHeight, moved: box.scrollTop !== before};
}
"""

_POPUP_NAMES_JS = r"""
() => {
  // WhatsApp's "N reaction(s)" list (opened by clicking the reaction under a message): the names in it
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const boxes = [...document.querySelectorAll('[role=dialog], [role=application], div[tabindex="-1"], [data-animate-modal-popup]')]
    .filter(b => vis(b) && /\breactions?\b/i.test(b.innerText || '') && (b.innerText || '').length < 4000);
  const box = boxes.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
  if (!box) return null;
  const skip = /^(\d+\s+reactions?|reactions?|all(\s+\d+)?|click to remove|tap to remove|\d+)$/i;
  const names = [];
  for (const e of [...box.querySelectorAll('span, div')].filter(e => vis(e) && !e.children.length)) {
    const t = norm(e.innerText);
    if (!t || skip.test(t) || !/[A-Za-z0-9\u0D80-\u0DFF+]/.test(t)) continue;
    if (!names.includes(t)) names.push(t);
  }
  return {names};
}
"""

_IMG_B64_JS = r"""
async (sel) => {
  const el = document.querySelector(sel); if (!el) return null;
  const src = el.getAttribute('src') || '';
  try {
    const r = await fetch(src); const b = await r.blob();
    const buf = new Uint8Array(await b.arrayBuffer()); let s = '';
    for (let i = 0; i < buf.length; i += 8192) s += String.fromCharCode.apply(null, buf.subarray(i, i + 8192));
    return {data: btoa(s), type: b.type || 'image/jpeg', w: el.naturalWidth || 0, h: el.naturalHeight || 0};
  } catch (e) { return {error: String(e), w: el.naturalWidth || 0}; }
}
"""

_VIEWER_IMG_JS = r"""
(token) => {
  // the big picture of WhatsApp's photo viewer (opened by clicking a photo)
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const imgs = [...document.querySelectorAll('img')].filter(i => vis(i) && /^(blob:|data:image)/.test(i.getAttribute('src') || '')
      && !i.closest('#main') && !i.closest('#pane-side') && i.offsetWidth >= 200);
  const big = imgs.sort((a, b) => (b.offsetWidth * b.offsetHeight) - (a.offsetWidth * a.offsetHeight))[0];
  if (!big) return false;
  big.setAttribute('data-chimera-view', token); return true;
}
"""

_FIND_BTN_JS = r"""
([scope, words, token]) => {
  // a button near the hovered message: by its label, title, icon name or text
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  let root = document;
  if (scope) { const m = [...document.querySelectorAll('[data-id]')].find(e => e.getAttribute('data-id') === scope);
               root = m ? (m.closest('[role=row]') || m) : null; }
  if (!root) return '';
  const re = new RegExp(words, 'i');
  const cands = [...root.querySelectorAll('[aria-label], [title], [data-icon], [role=button], button, li, span')].filter(vis);
  for (const c of cands) {
    const label = [c.getAttribute('aria-label'), c.getAttribute('title'), c.getAttribute('data-icon'),
                   c.children.length ? '' : (c.innerText || '')].filter(Boolean).join(' | ');
    if (label && re.test(label)) {
      const btn = c.closest('button, [role=button], li, [tabindex]') || c;
      btn.setAttribute('data-chimera-btn', token); return label;
    }
  }
  return '';
}
"""

_TRAY_EMOJI_JS = r"""
([emoji, token]) => {
  // the reaction tray (or the emoji picker after a search): the button for this emoji
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const strip = s => (s || '').replace(/\uFE0F/g, '').trim();
  const want = strip(emoji);
  const cands = [...document.querySelectorAll('[aria-label], img[alt], [data-emoji], span, div[role=button], button')].filter(vis)
    .filter(e => !e.closest('#main [data-id]'));
  for (const c of cands) {
    const vals = [c.getAttribute('aria-label'), c.getAttribute('alt'), c.getAttribute('data-emoji'),
                  c.children.length ? '' : c.textContent].map(strip);
    if (vals.includes(want)) {
      const btn = c.closest('button, [role=button], [role=option], [role=gridcell], li, [tabindex]') || c;
      btn.setAttribute('data-chimera-emoji', token); return true;
    }
  }
  return false;
}
"""


class ReadIssue(Exception):
    pass


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
def parse_pre(pre, today=None):
    """'[13:01, 25/12/2026] Mr.Pathirana: ' -> ('13:01', date, 'Mr.Pathirana'). Missing parts are ''/None."""
    m = re.match(r"^\s*\[([^,\]]+),\s*([^\]]+)\]\s*(.*?):\s*$", pre or "")
    if not m:
        return "", None, ""
    return _time24(m[1]), parse_date_text(m[2], today), m[3].strip()


def _time24(t):
    m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*([ap])?\.?m?\.?\s*$", t or "", re.I)
    if not m:
        return ""
    h, mi = int(m[1]), int(m[2])
    if m[3]:
        ap = m[3].lower()
        h = (h % 12) + (12 if ap == "p" else 0)
    return f"{h:02d}:{mi:02d}"


def parse_date_text(t, today=None):
    """A date as WhatsApp writes it in your PC's language settings: 25/12/2026, 12/25/2026, 2026-12-25, 25.12.26,
    'December 25, 2026', '25 Dec 2026'. Day and month are told apart by which reading isn't in the future."""
    today = today or date.today()
    s = (t or "").strip().upper().replace(",", " ")
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        return _safe(int(m[1]), int(m[2]), int(m[3]))
    m = re.match(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})$", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y = y + 2000 if y < 100 else y
        dm, md = _safe(y, b, a), _safe(y, a, b)
        opts = [d for d in (dm, md) if d and d <= today + timedelta(days=1)]
        if not opts:
            return dm or md
        return max(opts) if len(opts) == 2 and dm != md and a <= 12 and b <= 12 else opts[0]
    words = s.split()
    mon = next((MONTH_WORDS[w[:3]] for w in words if w[:3] in MONTH_WORDS), None)
    nums = [int(w) for w in words if w.isdigit()]
    if mon and nums:
        y = next((n for n in nums if n > 1900), today.year)
        d = next((n for n in nums if n <= 31), None)
        if d:
            return _safe(y, mon, d)
    return None


def _safe(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def chip_date(text, today=None):
    """A date chip in the chat: TODAY, YESTERDAY, a weekday (this week) or a date."""
    today = today or date.today()
    t = (text or "").strip().upper()
    if t == "TODAY":
        return today
    if t == "YESTERDAY":
        return today - timedelta(days=1)
    if t in WEEKDAYS:
        back = (today.weekday() - WEEKDAYS.index(t)) % 7 or 7
        return today - timedelta(days=back)
    return parse_date_text(t, today)


def assign_dates(rows, today=None):
    """Gives each message its day (and the time / sender from its copy header). Group bubbles after the first of a
    run don't repeat the sender's name: they take it from the member id / the bubble before."""
    cur, last_member, last_name, last_phone = None, None, "", ""
    msgs = []
    for r in rows:
        if r["kind"] == "chip":
            d = chip_date(r["text"], today)
            if d:
                cur = d
            continue
        t, d, who = parse_pre(r.get("pre"), today)
        if d:
            cur = d
        name, phone = r.get("name") or who, r.get("phone") or ""
        if not name and not phone and r.get("member") and r["member"] == last_member:
            name, phone = last_name, last_phone
        if r.get("member") and not phone:
            m = re.match(r"^(\d{9,15})@c\.us$", r["member"])
            if m:
                phone = "+" + m[1]
        if not name:
            name = phone
        if r.get("member"):
            last_member, last_name, last_phone = r["member"], name, phone
        msgs.append({**r, "day": cur.isoformat() if cur else "", "time": t or _time24(r.get("time")),
                     "sender": "" if r.get("outgoing") else name, "phone": "" if r.get("outgoing") else phone})
    return msgs


# ---------------------------------------------------------------------------
# Reading a chat's day
# ---------------------------------------------------------------------------
async def _rows(page):
    token = f"bc{int(time.time() * 1000) % 10_000_000}"
    res = await page.evaluate(_ROWS_JS, token)
    return res or {"ok": False, "rows": []}


async def _scroll(page, dy):
    try:
        return await page.evaluate(_SCROLLER_JS, dy)
    except Exception:
        return None


async def read_day(page, chat, day, log, today=None, max_scrolls=80, opened=False):
    """-> list of the day's messages (dicts as assign_dates makes them), oldest first. Scrolls up until a message
    older than the day is loaded (or the chat's start), then reads everything on the way down."""
    today = today or date.today()
    want = date.fromisoformat(day)
    if not opened:
        await WS._reset_screen(page)
        await WS._open_chat(page, chat)
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(800)
    await _scroll(page, "bottom")
    await page.wait_for_timeout(600)
    still = 0
    for _n in range(max_scrolls):
        res = await _rows(page)
        msgs = assign_dates(res["rows"], today)
        first = next((m for m in msgs if m["day"]), None)
        if first and date.fromisoformat(first["day"]) < want:
            break
        sc = await _scroll(page, -1.0)
        await page.wait_for_timeout(700)
        if not sc or not sc["moved"]:
            still += 1
            if still >= 4:                      # the very start of the chat (or nothing more loads)
                break
            await page.wait_for_timeout(900)
        else:
            still = 0
    # down again, reading as we go (in case WhatsApp drops rows that are far off screen)
    seen, order = {}, []
    for _n in range(max_scrolls):
        res = await _rows(page)
        for m in assign_dates(res["rows"], today):
            if m["id"] not in seen:
                order.append(m["id"])
            seen[m["id"]] = {**seen.get(m["id"], {}), **{k: v for k, v in m.items() if v not in ("", None)}}
        sc = await _scroll(page, 0.9)
        await page.wait_for_timeout(350)
        if not sc or not sc["moved"]:
            break
    out = [seen[i] for i in order if seen[i].get("day") == day]
    if not seen:
        res = await _rows(page)
        if not res.get("ok") or not res.get("msgs"):
            shot = await WS._dump_page(page, "bill_cancel_no_messages")
            log(f"{chat}: Chimera couldn't read the messages on WhatsApp's page (it may have changed)."
                + (f" Saved for a fix: {shot}" if shot else ""), "warn")
    return out


async def fresh_handles(page, data_id):
    """The current tokens (bubble / photo / reaction) of one message, scrolling up to find it if needed."""
    for _n in range(40):
        res = await _rows(page)
        for r in res["rows"]:
            if r["kind"] == "msg" and r["id"] == data_id:
                return r
        sc = await _scroll(page, -0.8)
        await page.wait_for_timeout(500)
        if not sc or not sc["moved"]:
            break
    await _scroll(page, "bottom")
    await page.wait_for_timeout(500)
    for _n in range(40):
        res = await _rows(page)
        for r in res["rows"]:
            if r["kind"] == "msg" and r["id"] == data_id:
                return r
        sc = await _scroll(page, -0.8)
        await page.wait_for_timeout(500)
        if not sc or not sc["moved"]:
            break
    return None


async def reacted_by(page, row, log):
    """Who reacted to this message: names from WhatsApp's reaction list ('You' = this WhatsApp)."""
    if not row.get("rx"):
        return []
    loc = page.locator(f"[data-chimera-rx='{row['rx']}']").first
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
        await WS._click(loc, "the reactions under a message", escape=False)
    except Exception:
        return ["(someone)"]
    names = None
    for _ in range(12):
        await page.wait_for_timeout(250)
        res = await page.evaluate(_POPUP_NAMES_JS)
        if res and res.get("names"):
            names = res["names"]
            break
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(250)
    return names or ["(someone)"]


async def save_photo(page, row, path):
    """Saves the message's photo (the full picture from WhatsApp's viewer when the one in the chat is small)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sel = f"[data-chimera-img='{row['img']}']"
    got = await page.evaluate(_IMG_B64_JS, sel)
    if got and got.get("data") and got.get("w", 0) >= 700:
        _write(path, got["data"])
        return path
    best = got if got and got.get("data") else None
    try:                                         # open the viewer for the full picture
        loc = page.locator(sel).first
        await loc.scroll_into_view_if_needed(timeout=3000)
        await WS._click(loc, "the photo", escape=False)
        token = f"v{int(time.time() * 1000) % 1_000_000}"
        for _ in range(20):
            await page.wait_for_timeout(300)
            if await page.evaluate(_VIEWER_IMG_JS, token):
                big = await page.evaluate(_IMG_B64_JS, f"[data-chimera-view='{token}']")
                if big and big.get("data") and big.get("w", 0) >= (best or {}).get("w", 0):
                    best = big
                break
    except Exception:
        pass
    finally:
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(300)
    if best:
        _write(path, best["data"])
        return path
    try:                                         # last resort: a picture of it as shown
        await page.locator(sel).first.screenshot(path=path, timeout=5000)
        return path
    except Exception:
        return ""


def _write(path, b64):
    with open(path, "wb") as f:
        f.write(base64.b64decode(b64))


def photo_path(chat, day, data_id):
    safe = re.sub(r"[^A-Za-z0-9]+", "_", f"{chat}_{data_id}")[-90:]
    return os.path.join(IMG_ROOT, day, safe + ".jpg")


async def chat_shot(page, row, name):
    """A picture of the chat around the message (the approval pop-up shows it)."""
    try:
        os.makedirs(SHOT_ROOT, exist_ok=True)
        b = page.locator(f"[data-chimera-b='{row['bubble']}']").first
        await b.scroll_into_view_if_needed(timeout=3000)
        await page.wait_for_timeout(300)
        main = await page.locator("#main").first.bounding_box()
        box = await b.bounding_box()
        if not main or not box:
            return ""
        top = max(main["y"], box["y"] - 140)
        bottom = min(main["y"] + main["height"], box["y"] + box["height"] + 220)
        path = os.path.join(SHOT_ROOT, f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9]+', '_', name)[-60:]}.png")
        await page.screenshot(path=path, clip={"x": main["x"], "y": top, "width": main["width"], "height": bottom - top})
        return path
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Acting on a message
# ---------------------------------------------------------------------------
async def _hover(page, row):
    b = page.locator(f"[data-chimera-b='{row['bubble']}']").first
    await b.scroll_into_view_if_needed(timeout=4000)
    box = await b.bounding_box()
    if box:
        await page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        await page.wait_for_timeout(400)
    else:
        await b.hover(timeout=4000)
    return b


async def _btn(page, words, scope=None, timeout_ms=4000):
    token = f"k{int(time.time() * 1000) % 1_000_000}"
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        if await page.evaluate(_FIND_BTN_JS, [scope, words, token]):
            return page.locator(f"[data-chimera-btn='{token}']").first
        await page.wait_for_timeout(200)
    return None


async def react(page, row, emoji, search_name=""):
    """Reacts to the message with the emoji. Raises WS.WAError if it can't."""
    await _hover(page, row)
    btn = await _btn(page, r"^react$|\breact\b(?!ion)|emoji-?react|ic-mood|smiley|reaction-?add",
                     scope=row["id"], timeout_ms=1500) or \
        await _btn(page, r"^react$|\breact\b(?!ion)|emoji-?react|ic-mood|reaction-?add", timeout_ms=2500)
    if btn is None:
        raise WS.WAError("Couldn't find WhatsApp's React button on the message.")
    await WS._click(btn, "React", escape=False)
    await page.wait_for_timeout(500)
    token = f"e{int(time.time() * 1000) % 1_000_000}"
    if not await page.evaluate(_TRAY_EMOJI_JS, [emoji, token]):
        more = await _btn(page, r"more reactions|more emoji|^plus$|ic-plus|add reaction", timeout_ms=2000)
        if more is None:
            await page.keyboard.press("Escape")
            raise WS.WAError(f"{emoji} isn't in WhatsApp's reaction tray and 'More reactions' wasn't found.")
        await WS._click(more, "More reactions", escape=False)
        await page.wait_for_timeout(500)
        box = await WS._first(page, "input[placeholder*='Search' i], [contenteditable='true'][aria-label*='Search' i]", 3000)
        if box is not None and search_name:
            await box.click()
            await page.keyboard.insert_text(search_name)
            await page.wait_for_timeout(700)
        if not await page.evaluate(_TRAY_EMOJI_JS, [emoji, token]):
            await page.keyboard.press("Escape")
            raise WS.WAError(f"Couldn't find {emoji} in WhatsApp's emoji list.")
    await WS._click(page.locator(f"[data-chimera-emoji='{token}']").first, emoji, escape=False)
    await page.wait_for_timeout(900)
    fresh = await fresh_handles(page, row["id"])
    strip = lambda s: (s or "").replace("\ufe0f", "")
    if not fresh or strip(emoji) not in strip(fresh.get("rxText", "")):
        raise WS.WAError(f"Picked {emoji} but WhatsApp doesn't show the reaction on the message.")
    return True


async def reply(page, row, text):
    """Replies to the message (quoted) with the text and waits until it's sent."""
    await _hover(page, row)
    menu = await _btn(page, r"context menu|down-context|ic-chevron-down|message options|menu",
                      scope=row["id"], timeout_ms=2500)
    if menu is None:
        raise WS.WAError("Couldn't open the message's menu to reply.")
    await WS._click(menu, "the message menu", escape=False)
    await page.wait_for_timeout(400)
    item = await _btn(page, r"^\s*reply\s*$", timeout_ms=3000)
    if item is None:
        await page.keyboard.press("Escape")
        raise WS.WAError("WhatsApp's message menu has no Reply.")
    await WS._click(item, "Reply", escape=False)
    await page.wait_for_timeout(400)
    await WS._send_text(page, text, what="The reply")
    return True
