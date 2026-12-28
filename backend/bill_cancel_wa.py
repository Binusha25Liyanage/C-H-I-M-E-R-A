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
    if (!imgs.length) {      // photos shown as a background picture, or only as an "Open picture" button
      const bg = [...m.querySelectorAll('div, span')].filter(e => vis(e) && e.offsetWidth >= 80 && e.offsetHeight >= 80
        && /url\(/.test(getComputedStyle(e).backgroundImage || ''));
      const btn = [...m.querySelectorAll('[aria-label], [data-testid], [data-icon]')].filter(vis).find(e =>
        /open picture|view photo|image|photo|media/i.test((e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('data-testid') || '')
          + ' ' + (e.getAttribute('data-icon') || '')) && e.offsetWidth >= 60);
      if (bg.length) imgs.push(bg.sort((a, b) => (b.offsetWidth * b.offsetHeight) - (a.offsetWidth * a.offsetHeight))[0]);
      else if (btn) imgs.push(btn);
    }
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


_OUTLINE_JS = r"""
() => {
  // An outline of the open chat's page WITHOUT its words: tags, roles, ids' shape, icon names, UI labels, picture
  // sizes and how long each text is — enough to fix Chimera's reading when WhatsApp changes, nothing private.
  const UI = /(react|reaction|menu|context|open picture|picture|photo|image|video|document|message|forward|reply|status|read|delivered|sent|pending|time|search|chat|list|today|yesterday|unread|download|play)/i;
  const main = document.querySelector('#main') || document.body; const out = []; let n = 0;
  const walk = (e, d) => {
    if (n++ > 4000 || d > 40) return;
    const a = []; a.push(e.tagName.toLowerCase());
    for (const k of ['role', 'data-testid', 'data-icon', 'tabindex', 'dir']) if (e.getAttribute(k) !== null) a.push(`${k}=${e.getAttribute(k)}`);
    const id = e.getAttribute('data-id'); if (id) { const p = id.split('_'); a.push(`data-id=${p[0]}_<chat${(p[1] || '').replace(/^[^@]*/, '')}>_<msg>${p.length > 3 ? '_<member' + (p.slice(3).join('_').replace(/^[^@]*/, '')) + '>' : ''}`); }
    const al = e.getAttribute('aria-label'); if (al) a.push('aria=' + (UI.test(al) && al.length < 40 ? al : `<${al.length} chars>`));
    if (e.getAttribute('data-pre-plain-text') !== null) a.push('pre-plain-text=' + e.getAttribute('data-pre-plain-text').replace(/\] .*$/, '] <name>'));
    if (e.className && typeof e.className === 'string') a.push('class=' + e.className.split(/\s+/).filter(c => /message|copyable|selectable|emoji|focusable|_/.test(c)).slice(0, 4).join('.'));
    if (e.tagName === 'IMG') a.push(`src=${(e.getAttribute('src') || '').split(':')[0]} ${e.naturalWidth}x${e.naturalHeight} shown ${e.offsetWidth}x${e.offsetHeight}`);
    const bg = getComputedStyle(e).backgroundImage; if (bg && bg !== 'none') a.push('background-image ' + e.offsetWidth + 'x' + e.offsetHeight);
    if (!e.children.length) { const t = (e.textContent || '').trim(); if (t) a.push(/^(TODAY|YESTERDAY|[A-Z]+DAY)$/i.test(t) || /^\d{1,2}[:.]\d{2}/.test(t) || /^\d{1,2}\/\d{1,2}\/\d{2,4}$/.test(t) ? `"${t}"` : `<text ${t.length}>`); }
    out.push('  '.repeat(d) + a.join(' '));
    for (const c of e.children) walk(c, d + 1);
  };
  walk(main, 0);
  return out.join('\n');
}
"""


async def save_outline(page, why):
    """Saves the word-free outline of the WhatsApp page + a screenshot. -> path of the outline file ('' if it failed)."""
    try:
        d = os.path.join(os.path.expanduser("~"), "Chimera", "screenshots", "bill_cancel")
        os.makedirs(d, exist_ok=True)
        stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
        path = os.path.join(d, f"whatsapp_outline_{stamp}.txt")
        text = await page.evaluate(_OUTLINE_JS)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"Chimera {why} — outline of WhatsApp Web's chat page (no message text, names or numbers)\n\n{text}")
        return path
    except Exception:
        return ""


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
    # a photo without a caption has no date of its own: before any dated message / chip it takes the day of the
    # message right after it (WhatsApp's date chips aren't always rows Chimera can read)
    nxt = ""
    for m in reversed(msgs):
        if m["day"]:
            nxt = m["day"]
        elif nxt:
            m["day"] = nxt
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
    if not seen or not any(m.get("img") for m in seen.values()):
        path = await save_outline(page, f"found {len(seen)} message(s) and no photos in {chat}")
        if not seen:
            log(f"{chat}: Chimera couldn't read the messages on WhatsApp's page (it may have changed)."
                + (f" Send this file to support so it can be fixed: {path}" if path else ""), "warn")
        else:
            days = sorted({m.get('day') or '?' for m in seen.values()})
            log(f"{chat}: read {len(seen)} message(s) ({', '.join(days)}) but none with a photo."
                + (f" If there are photos, send this file to support so Chimera can be fixed: {path}" if path else ""), "warn")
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


# ---------------------------------------------------------------------------
# "I'll look myself": Chimera opens the group at the day and hands over. A floating Chimera box inside WhatsApp
# collects the invoice numbers you type (each optionally linked to its photo, so Chimera can react to it later);
# Done sends them back to Chimera's Find pop-up.
# ---------------------------------------------------------------------------
async def goto_day(page, chat, day, today=None, max_scrolls=80):
    """Opens the chat and scrolls up until the day's first message is at the top. -> True if the day has messages."""
    today = today or date.today()
    want = date.fromisoformat(day)
    await WS._reset_screen(page)
    await WS._open_chat(page, chat)
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(800)
    await _scroll(page, "bottom")
    await page.wait_for_timeout(600)
    still = 0
    for _n in range(max_scrolls):
        msgs = assign_dates((await _rows(page))["rows"], today)
        first = next((m for m in msgs if m["day"]), None)
        if first and date.fromisoformat(first["day"]) < want:
            break
        sc = await _scroll(page, -1.0)
        await page.wait_for_timeout(700)
        if not sc or not sc["moved"]:
            still += 1
            if still >= 4:
                break
            await page.wait_for_timeout(900)
        else:
            still = 0
    msgs = assign_dates((await _rows(page))["rows"], today)
    first = next((m for m in msgs if m.get("day") == day), None)
    if not first:
        return False
    await page.evaluate("(t) => { const b = document.querySelector(`[data-chimera-b='${t}']`); "
                        "if (b) b.scrollIntoView({block: 'start'}); }", first["bubble"])
    return True


PANEL_JS = r"""
([day, chats, cur, saved, note]) => {
  // Chimera's floating box inside WhatsApp Web. State lives in window.__chimera (read by Chimera every second).
  const S = window.__chimera = window.__chimera || {entries: saved && saved.length ? saved : [{inv: '', terr: ''}], done: false,
                                                   cancel: false, cmd: null, pick: null};
  let box = document.getElementById('chimera-panel');
  if (box) box.remove();
  box = document.createElement('div'); box.id = 'chimera-panel';
  box.style.cssText = 'position:fixed;top:70px;right:24px;width:360px;max-height:80vh;display:flex;flex-direction:column;z-index:99999;' +
    'background:#fff;color:#1c1c1c;border-radius:12px;box-shadow:0 12px 40px rgba(0,0,0,.35);font:14px "Segoe UI",system-ui,sans-serif;';
  document.body.appendChild(box);
  const RE = /^INV(\/\d{1,10}){3,7}$/;
  const clean = s => (s || '').replace(/\s+/g, '').toUpperCase().replace(/\\/g, '/');
  const esc = s => String(s || '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  function draw() {
    const ok = S.entries.filter(e => RE.test(clean(e.inv))).length;
    box.innerHTML = `
      <div data-drag style="background:#B5121B;color:#fff;padding:10px 14px;border-radius:12px 12px 0 0;cursor:move;display:flex;justify-content:space-between;align-items:center;">
        <b>Chimera · invoices to cancel</b><span style="font-size:12px;opacity:.9;">${esc(day)}</span></div>
      <div style="padding:10px 14px;display:flex;flex-direction:column;gap:8px;overflow-y:auto;">
        <div style="font-size:12.5px;color:#555;line-height:1.45;">Scroll the chat, click a photo to open it (Esc closes it), and type each invoice number here.
          <b>Pick photo</b> links a number to its message, so Chimera can react to it after cancelling.</div>
        ${note ? `<div style="font-size:12.5px;background:#fff6e5;color:#6b4a00;border-radius:6px;padding:6px 8px;">${esc(note)}</div>` : ''}
        ${chats.length > 1 ? `<div style="display:flex;gap:6px;align-items:center;font-size:12.5px;">Group
          <select data-chat style="flex:1;padding:5px;border:1px solid #ccc;border-radius:6px;">${chats.map(c => `<option ${c === cur ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
          <button data-go style="padding:5px 8px;border:1px solid #B5121B;color:#B5121B;background:#fff;border-radius:6px;cursor:pointer;">Go to ${esc(day)}</button></div>` : ''}
        ${S.entries.map((e, i) => { const bad = e.inv && !RE.test(clean(e.inv));
          return `<div style="border:1px solid #e3e3e6;border-radius:8px;padding:8px;display:flex;flex-direction:column;gap:6px;">
            <div style="display:flex;gap:6px;"><input data-inv="${i}" value="${esc(e.inv)}" placeholder="INV/1000/…" style="flex:1;padding:7px;border:1px solid ${bad ? '#B5121B' : '#ccc'};border-radius:6px;font-family:Consolas,monospace;">
              <button data-del="${i}" title="Remove" style="border:none;background:#eee;border-radius:6px;width:30px;cursor:pointer;">×</button></div>
            <div style="display:flex;gap:6px;"><input data-terr="${i}" value="${esc(e.terr)}" placeholder="Territory (optional)" style="flex:1;padding:6px;border:1px solid #ccc;border-radius:6px;">
              <button data-pick="${i}" style="padding:5px 8px;border:1px solid ${S.pick === i ? '#B5121B' : '#ccc'};background:${S.pick === i ? '#fdeaea' : '#fff'};border-radius:6px;cursor:pointer;white-space:nowrap;">
                ${S.pick === i ? 'Click the photo…' : e.data_id ? 'Photo ✓' : 'Pick photo'}</button></div>
            ${e.data_id ? `<div style="font-size:11.5px;color:#555;">Linked: ${esc(e.chat)} · ${esc(e.sender || '')} ${esc(e.time || '')}</div>` : ''}
            ${bad ? `<div style="font-size:11.5px;color:#B5121B;">Type the whole number, like INV/1000/496/80/495/001238</div>` : ''}</div>`; }).join('')}
        <button data-add style="padding:7px;border:1px dashed #B5121B;color:#B5121B;background:#fff;border-radius:6px;cursor:pointer;">+ Add another number</button>
      </div>
      <div style="padding:10px 14px;border-top:1px solid #eee;display:flex;gap:8px;justify-content:flex-end;">
        <button data-cancel style="padding:8px 12px;border:1px solid #ccc;background:#fff;border-radius:6px;cursor:pointer;">Cancel</button>
        <button data-done ${ok ? '' : 'disabled'} style="padding:8px 12px;border:none;background:${ok ? '#B5121B' : '#e8a3a7'};color:#fff;border-radius:6px;cursor:pointer;font-weight:600;">Done — send ${ok} to Chimera</button></div>`;
  }
  draw();
  ['keydown', 'keyup', 'keypress', 'paste'].forEach(t => box.addEventListener(t, e => e.stopPropagation()));
  box.addEventListener('input', e => {
    const t = e.target;
    if (t.dataset.inv !== undefined) { S.entries[+t.dataset.inv].inv = t.value; const pos = t.selectionStart; draw();
      const n = box.querySelector(`[data-inv="${t.dataset.inv}"]`); n.focus(); n.setSelectionRange(pos, pos); }
    if (t.dataset.terr !== undefined) S.entries[+t.dataset.terr].terr = t.value;
  });
  box.addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.add !== undefined) { S.entries.push({inv: '', terr: ''}); draw(); box.querySelector(`[data-inv="${S.entries.length - 1}"]`).focus(); }
    if (b.dataset.del !== undefined) { S.entries.splice(+b.dataset.del, 1); if (!S.entries.length) S.entries.push({inv: '', terr: ''}); S.pick = null; draw(); }
    if (b.dataset.pick !== undefined) { S.pick = S.pick === +b.dataset.pick ? null : +b.dataset.pick; draw(); }
    if (b.dataset.go !== undefined) S.cmd = {go: box.querySelector('[data-chat]').value};
    if (b.dataset.done !== undefined) S.done = true;
    if (b.dataset.cancel !== undefined) S.cancel = true;
  });
  // drag by the red bar
  box.addEventListener('mousedown', e => { if (!e.target.closest('[data-drag]')) return;
    const r = box.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    const mv = ev => { box.style.left = (ev.clientX - dx) + 'px'; box.style.top = (ev.clientY - dy) + 'px'; box.style.right = 'auto'; };
    const up = () => { document.removeEventListener('mousemove', mv); document.removeEventListener('mouseup', up); };
    document.addEventListener('mousemove', mv); document.addEventListener('mouseup', up); });
  // Pick photo: the next click on a message links it (and doesn't open it)
  if (!window.__chimeraPickHook) {
    window.__chimeraPickHook = true;
    document.addEventListener('click', e => {
      const S = window.__chimera; if (!S || S.pick === null || S.pick === undefined) return;
      if (e.target.closest('#chimera-panel')) return;
      const m = e.target.closest('[data-id]'); if (!m || !/^(true|false)_/.test(m.getAttribute('data-id'))) return;
      e.preventDefault(); e.stopPropagation();
      const h = document.querySelector('#main header');
      const chat = h ? ((h.querySelector('span[title]') || {}).title || (h.innerText || '').split('\n')[0]) : '';
      const pre = (m.querySelector('[data-pre-plain-text]') || {getAttribute: () => ''}).getAttribute('data-pre-plain-text') || '';
      const leaves = [...m.querySelectorAll('span')].filter(x => !x.children.length).map(x => (x.innerText || '').trim());
      const time = leaves.reverse().find(t => /^\d{1,2}[:.]\d{2}(\s?[ap]\.?m\.?)?$/i.test(t)) || '';
      const name = (leaves.reverse().find(t => /^~\s?\S/.test(t)) || '').replace(/^~\s?/, '');
      Object.assign(S.entries[S.pick], {data_id: m.getAttribute('data-id'), chat, time, sender: name, pre});
      m.style.outline = '3px solid #B5121B'; m.style.outlineOffset = '2px';
      S.pick = null;
      document.getElementById('chimera-panel') && window.__chimeraRedraw && window.__chimeraRedraw();
    }, true);
  }
  window.__chimeraRedraw = draw;
  return true;
}
"""


async def browse(page, day, chats, log, cancelled, timeout_s=3600):
    """Opens the first group at the day, shows Chimera's box and waits for Done / Cancel (or Stop in Chimera).
    -> {'done': bool, 'entries': [{inv, terr, data_id, chat, time, sender}]}"""
    cur = chats[0]
    found = await goto_day(page, cur, day)
    note = "" if found else f"No messages from {day} were found in {cur} — scroll yourself, or pick another group."
    log(f"WhatsApp is open on {cur} at {day}. Waiting for you (type the numbers in Chimera's box inside WhatsApp, then Done).")
    saved = []
    await page.evaluate(PANEL_JS, [day, chats, cur, saved, note])
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if cancelled():
            return {"done": False, "entries": saved, "stopped": True}
        await page.wait_for_timeout(1000)
        try:
            st = await page.evaluate("() => window.__chimera ? JSON.parse(JSON.stringify(window.__chimera)) : null")
            present = await page.evaluate("() => !!document.getElementById('chimera-panel')")
        except Exception:
            st, present = None, False             # the page was reloading
        if st:
            saved = st.get("entries") or saved
        if not present:                           # WhatsApp reloaded: put the box back with what was typed
            try:
                await page.evaluate("() => { window.__chimera = null; window.__chimeraPickHook = false; }")
                await page.evaluate(PANEL_JS, [day, chats, cur, saved, ""])
            except Exception:
                pass
            continue
        if not st:
            continue
        if st.get("cancel"):
            return {"done": False, "entries": []}
        if st.get("done"):
            return {"done": True, "entries": saved}
        cmd = st.get("cmd")
        if cmd and cmd.get("go"):
            await page.evaluate("() => { window.__chimera.cmd = null; }")
            cur = cmd["go"]
            ok = await goto_day(page, cur, day)
            await page.evaluate(PANEL_JS, [day, chats, cur, saved,
                                           "" if ok else f"No messages from {day} were found in {cur}."])
            log(f"Moved to {cur} at {day}.")
    return {"done": False, "entries": saved, "timeout": True}


# ---------------------------------------------------------------------------
# "Check them in WhatsApp": Chimera takes WhatsApp to each unclear photo in turn (its group, its message, the photo
# opened) and a box asks for that photo's number. Done sends the numbers back.
# ---------------------------------------------------------------------------
REVIEW_JS = r"""
([items, i, note]) => {
  const S = window.__chimeraR = window.__chimeraR || {values: {}, cmd: null};
  S.i = i; S.items = items;
  let box = document.getElementById('chimera-review'); if (box) box.remove();
  box = document.createElement('div'); box.id = 'chimera-review';
  box.style.cssText = 'position:fixed;top:70px;right:24px;width:360px;z-index:2147483000;background:#fff;color:#1c1c1c;border-radius:12px;' +
    'box-shadow:0 12px 40px rgba(0,0,0,.45);font:14px "Segoe UI",system-ui,sans-serif;';
  document.body.appendChild(box);
  const RE = /^INV(\/\d{1,10}){3,7}$/;
  const clean = s => (s || '').replace(/\s+/g, '').toUpperCase().replace(/\\/g, '/');
  const esc = s => String(s || '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const it = items[i], v = S.values[it.id] = S.values[it.id] || {inv: it.guess || '', terr: it.terr || '', skip: false};
  const doneN = items.filter(x => { const y = S.values[x.id]; return y && (y.skip || RE.test(clean(y.inv))); }).length;
  const bad = v.inv && !RE.test(clean(v.inv)) && !v.skip;
  box.innerHTML = `
    <div data-drag style="background:#B5121B;color:#fff;padding:10px 14px;border-radius:12px 12px 0 0;cursor:move;display:flex;justify-content:space-between;">
      <b>Chimera · photo ${i + 1} of ${items.length}</b><span style="font-size:12px;">${doneN} done</span></div>
    <div style="padding:10px 14px;display:flex;flex-direction:column;gap:8px;">
      <div style="font-size:13px;"><b>${esc(it.chat)}</b><br><span style="color:#555;">${esc(it.sender || '')} · ${esc(it.day)} ${esc(it.time || '')}</span></div>
      ${note ? `<div style="font-size:12.5px;background:#fff6e5;color:#6b4a00;border-radius:6px;padding:6px 8px;">${esc(note)}</div>` : ''}
      <div style="font-size:12.5px;color:#555;">Chimera read: <span style="font-family:Consolas,monospace;color:#B5121B;">${esc(it.read || 'nothing')}</span></div>
      <input data-inv value="${esc(v.inv)}" placeholder="INV/1000/…" ${v.skip ? 'disabled' : ''} style="padding:8px;border:1px solid ${bad ? '#B5121B' : '#ccc'};border-radius:6px;font-family:Consolas,monospace;font-size:14px;">
      ${bad ? '<div style="font-size:11.5px;color:#B5121B;">Type the whole number, like INV/1000/496/80/495/001238</div>' : ''}
      <input data-terr value="${esc(v.terr)}" placeholder="Territory (optional)" ${v.skip ? 'disabled' : ''} style="padding:7px;border:1px solid #ccc;border-radius:6px;">
      <label style="font-size:13px;display:flex;gap:6px;align-items:center;"><input type="checkbox" data-skip ${v.skip ? 'checked' : ''}> Not an invoice to cancel — skip it</label>
      <div style="display:flex;gap:6px;">
        <button data-prev ${i ? '' : 'disabled'} style="flex:1;padding:7px;border:1px solid #ccc;background:#fff;border-radius:6px;cursor:pointer;">‹ Previous</button>
        <button data-photo style="flex:1;padding:7px;border:1px solid #ccc;background:#fff;border-radius:6px;cursor:pointer;">Show the photo</button>
        <button data-next ${i < items.length - 1 ? '' : 'disabled'} style="flex:1;padding:7px;border:1px solid #B5121B;color:#B5121B;background:#fff;border-radius:6px;cursor:pointer;">Next ›</button></div>
    </div>
    <div style="padding:10px 14px;border-top:1px solid #eee;display:flex;gap:8px;justify-content:flex-end;">
      <button data-cancel style="padding:8px 12px;border:1px solid #ccc;background:#fff;border-radius:6px;cursor:pointer;">Cancel</button>
      <button data-done style="padding:8px 12px;border:none;background:#B5121B;color:#fff;border-radius:6px;cursor:pointer;font-weight:600;">Done — send ${doneN} to Chimera</button></div>`;
  ['keydown', 'keyup', 'keypress', 'paste'].forEach(t => box.addEventListener(t, e => { e.stopPropagation();
    if (t === 'keydown' && e.key === 'Enter' && e.target.dataset.inv !== undefined && i < items.length - 1) S.cmd = {go: i + 1}; }));
  box.addEventListener('input', e => { if (e.target.dataset.inv !== undefined) v.inv = e.target.value; if (e.target.dataset.terr !== undefined) v.terr = e.target.value; });
  box.addEventListener('change', e => { if (e.target.dataset.skip !== undefined) { v.skip = e.target.checked; S.cmd = {go: i, redraw: true}; } });
  box.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.prev !== undefined) S.cmd = {go: i - 1};
    if (b.dataset.next !== undefined) S.cmd = {go: i + 1};
    if (b.dataset.photo !== undefined) S.cmd = {photo: true};
    if (b.dataset.done !== undefined) S.cmd = {done: true};
    if (b.dataset.cancel !== undefined) S.cmd = {cancel: true}; });
  box.addEventListener('mousedown', e => { if (!e.target.closest('[data-drag]')) return;
    const r = box.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    const mv = ev => { box.style.left = (ev.clientX - dx) + 'px'; box.style.top = (ev.clientY - dy) + 'px'; box.style.right = 'auto'; };
    const up = () => { document.removeEventListener('mousemove', mv); document.removeEventListener('mouseup', up); };
    document.addEventListener('mousemove', mv); document.addEventListener('mouseup', up); });
  const f = box.querySelector('[data-inv]'); if (f && !v.skip) { f.focus(); f.setSelectionRange(f.value.length, f.value.length); }
  return true;
}
"""


async def _show_item(page, it, cur_chat, open_photo=True):
    """Takes WhatsApp to the item's message (its group, scrolled to it, outlined, photo opened). -> (chat, note)."""
    note = ""
    try:
        await page.keyboard.press("Escape")
        if it["chat"] != cur_chat:
            await WS._reset_screen(page)
            await WS._open_chat(page, it["chat"])
            await page.wait_for_timeout(800)
            await _scroll(page, "bottom")
            await page.wait_for_timeout(500)
        row = await fresh_handles(page, it["data_id"])
        if not row:
            return it["chat"], "Chimera couldn't find this message in the chat (it may be far up) — scroll to it yourself."
        await page.evaluate("([t]) => { document.querySelectorAll('[data-chimera-focus]').forEach(e => { e.style.outline = ''; "
                            "e.removeAttribute('data-chimera-focus'); }); const b = document.querySelector(`[data-chimera-b='${t}']`); "
                            "if (b) { b.scrollIntoView({block: 'center'}); b.style.outline = '3px solid #B5121B'; b.style.outlineOffset = '3px'; "
                            "b.setAttribute('data-chimera-focus', '1'); } }", [row["bubble"]])
        if open_photo and row.get("img"):
            try:
                await WS._click(page.locator(f"[data-chimera-img='{row['img']}']").first, "the photo", escape=False)
            except Exception:
                note = "Couldn't open the photo — click it in the chat."
        return it["chat"], note
    except WS.WAError as e:
        return cur_chat, str(e)


async def review(page, items, log, cancelled, timeout_s=3600):
    """items: [{id, chat, data_id, day, time, sender, read, guess, terr}] -> {'done', 'values': {id: {inv, terr, skip}}}"""
    i, cur = 0, None
    cur, note = await _show_item(page, items[0], cur)
    await page.evaluate(REVIEW_JS, [items, 0, note])
    log(f"WhatsApp is showing photo 1 of {len(items)} ({items[0]['chat']}). Type its number in Chimera's box.")
    t0, values = time.time(), {}
    while time.time() - t0 < timeout_s:
        if cancelled():
            return {"done": False, "values": values, "stopped": True}
        await page.wait_for_timeout(700)
        try:
            st = await page.evaluate("() => window.__chimeraR ? JSON.parse(JSON.stringify(window.__chimeraR)) : null")
            present = await page.evaluate("() => !!document.getElementById('chimera-review')")
        except Exception:
            st, present = None, False
        if st:
            values = st.get("values") or values
        if not present:
            try:
                await page.evaluate("(v) => { window.__chimeraR = {values: v, cmd: null}; }", values)
                await page.evaluate(REVIEW_JS, [items, i, ""])
            except Exception:
                pass
            continue
        cmd = (st or {}).get("cmd")
        if not cmd:
            continue
        await page.evaluate("() => { window.__chimeraR.cmd = null; }")
        if cmd.get("cancel"):
            return {"done": False, "values": {}}
        if cmd.get("done"):
            return {"done": True, "values": values}
        if cmd.get("photo"):
            cur, note = await _show_item(page, items[i], cur)
            await page.evaluate(REVIEW_JS, [items, i, note])
            continue
        if "go" in cmd:
            j = max(0, min(len(items) - 1, int(cmd["go"])))
            if cmd.get("redraw") or j == i:
                await page.evaluate(REVIEW_JS, [items, i, ""])
                continue
            i = j
            cur, note = await _show_item(page, items[i], cur)
            await page.evaluate(REVIEW_JS, [items, i, note])
            log(f"Photo {i + 1} of {len(items)} ({items[i]['chat']}).")
    return {"done": False, "values": values, "timeout": True}
