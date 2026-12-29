"""
fake_wa_groups.py
A stand-in for WhatsApp Web's group chats, served on 127.0.0.1, for testing Bill Cancellation in a real browser.
Built like the real page where Chimera looks:
  * chat list (#pane-side span[title]) and the search box; #main header with the group's name
  * the message list scrolls, and older messages load when you reach the top (like WhatsApp)
  * date chips (TODAY / YESTERDAY) as rows; each message a [data-id="false_<group>_<id>_<member>"] row with
    .message-in / .message-out, the sender's name (~ Name) and phone on the first bubble of a run, a photo
    (img, 800 px wide), the copyable header data-pre-plain-text="[13:01, 25/12/2026] Name: ", the time
  * reactions under a bubble: a button "Reactions 👍"; clicking it lists who reacted ("You", names)
  * hovering a message shows React (the tray: 👍 ❤️ 😂 😮 😢 🙏 and More reactions › search) and the menu (Reply)
  * clicking a photo opens a viewer outside #main; Escape closes it
  * the message box: Enter sends; the clock (msg-time) turns into a tick
The server records reactions and replies. Made-up groups, people and invoices only.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>WhatsApp</title>
<style>body{font-family:sans-serif;margin:0;display:flex;height:100vh}#side{width:280px;border-right:1px solid #ccc}
#main{flex:1;display:flex;flex-direction:column;height:100vh}#main header{padding:10px;background:#eee}
#list{flex:1;overflow-y:auto;height:600px;background:#efe7dd}
[role=row]{padding:4px 10px;position:relative}.message-in,.message-out{display:inline-block;background:#fff;padding:6px;border-radius:6px;max-width:420px}
.message-out{background:#d9fdd3;float:right}.chip{text-align:center;color:#555;font-size:12px}
.tools{position:absolute;right:40%;top:4px;display:none;gap:4px}.tools span{cursor:pointer;background:#ddd;padding:2px 6px}
[role=row]:hover .tools{display:flex}
#tray,#menu,#rxlist,#picker{position:fixed;left:40%;top:30%;background:#fff;border:1px solid #888;z-index:60;padding:8px}
#tray div,#picker div{display:inline-block;padding:4px;cursor:pointer;font-size:20px}
#viewer{position:fixed;inset:0;background:rgba(0,0,0,.8);z-index:80;display:flex;align-items:center;justify-content:center}
#main footer{display:flex;gap:8px;padding:8px;background:#f5f5f5}#main footer [contenteditable]{flex:1;border:1px solid #bbb;min-height:24px;background:#fff}
.row{padding:8px;cursor:pointer}.quote{background:#eee;padding:4px;font-size:12px}</style></head><body>
<div id="side"><div contenteditable="true" role="textbox" data-tab="3" aria-label="Search input textbox" style="border:1px solid #999;margin:6px;min-height:20px"></div>
<div id="pane-side"></div></div>
<div id="main-wrap" style="flex:1;display:flex"></div>
<script>
const CHATS = __CHATS__;
const QUICK = ['👍', '❤️', '😂', '😮', '😢', '🙏'];
const MORE = {'✅': 'check mark button', '👌': 'ok hand', '✔️': 'check mark', '🔥': 'fire'};
let current = null, start = 0, quoting = null, loading = false;
const post = (path, body) => fetch(path, {method: 'POST', body: JSON.stringify(body)});
function list(names) {
  document.getElementById('pane-side').innerHTML = names.map(n => `<div class="row" role="listitem"><span title="${n}">${n}</span></div>`).join('');
  document.querySelectorAll('#pane-side .row').forEach(r => r.onclick = () => openChat(r.querySelector('span').title));
}
list(Object.keys(CHATS));
const search = document.querySelector('#side [contenteditable]');
search.addEventListener('input', () => { const q = search.innerText.trim().toLowerCase();
  list(Object.keys(CHATS).filter(c => c.toLowerCase().includes(q))); });
// like WhatsApp's photo viewer: while it's open, focus anywhere else is pulled back to it
document.addEventListener('focusin', e => { const v = document.getElementById('viewer'); if (v && !v.contains(e.target)) v.focus(); }, true);
document.addEventListener('keydown', e => { if (e.key === 'Escape') ['tray', 'menu', 'rxlist', 'picker', 'viewer'].forEach(id => { const x = document.getElementById(id); if (x) x.remove(); }); });
function closePop() { ['tray', 'menu', 'rxlist', 'picker'].forEach(id => { const x = document.getElementById(id); if (x) x.remove(); }); }
function rows() {
  const msgs = CHATS[current]; let out = '', lastDay = null, lastMember = null;
  for (let i = start; i < msgs.length; i++) {
    const m = msgs[i];
    if (m.day !== lastDay) { out += `<div role="row"><div class="chip"><span>${m.chip}</span></div></div>`; lastDay = m.day; lastMember = null; }
    const first = !m.out && m.member !== lastMember; lastMember = m.out ? null : m.member;
    const id = `${m.out ? 'true' : 'false'}_${m.group}_${m.id}${m.out ? '' : '_' + m.member}`;
    const rx = m.reactions.length ? `<button aria-label="Reactions ${[...new Set(m.reactions.map(r => r.e))].join(' ')}" data-rx="${i}">${[...new Set(m.reactions.map(r => r.e))].map(e => `<img class="emoji" alt="${e}" width="16" height="16">`).join('')} ${m.reactions.length}</button>` : '';
    out += `<div role="row"><div data-id="${id}" tabindex="-1"><div class="${m.out ? 'message-out' : 'message-in'}">
      ${first ? `<div><span>~ ${m.name}</span> <span>${m.phone}</span></div>` : ''}
      ${m.quote ? `<div class="quote">${m.quote}</div>` : ''}
      ${m.img ? `<div role="button" aria-label="Open picture"><img src="${m.img}" width="240" height="300" data-i="${i}"></div>` : ''}
      ${m.text ? `<div class="copyable-text" data-pre-plain-text="[${m.time}, ${m.date}] ${m.out ? 'You' : m.name}: "><span class="selectable-text copyable-text" dir="ltr"><span>${m.text}</span></span></div>` : ''}
      <div><span>${m.time}</span>${m.out ? `<span data-icon="${m.sent ? 'msg-check' : 'msg-time'}"></span>` : ''}</div>
      ${rx}</div></div>
      <div class="tools"><span role="button" aria-label="React" data-react="${i}">☺</span><span role="button" aria-label="Context menu" data-icon="down-context" data-menu="${i}">v</span></div></div>`;
  }
  return out;
}
function render(keep) {
  const box = document.getElementById('list'); const h = box.scrollHeight, t = box.scrollTop;
  box.innerHTML = `<div role="application">${rows()}</div>`;
  if (keep === 'top') box.scrollTop = box.scrollHeight - h + t; else if (keep === 'bottom') box.scrollTop = box.scrollHeight; else box.scrollTop = t;
  box.querySelectorAll('[data-react]').forEach(b => b.onclick = (e) => { e.stopPropagation(); tray(+b.dataset.react); });
  box.querySelectorAll('[data-menu]').forEach(b => b.onclick = (e) => { e.stopPropagation(); menu(+b.dataset.menu); });
  box.querySelectorAll('[data-rx]').forEach(b => b.onclick = (e) => { e.stopPropagation(); rxList(+b.dataset.rx); });
  box.querySelectorAll('img[data-i]').forEach(im => im.onclick = () => { const v = document.createElement('div'); v.id = 'viewer';
    v.innerHTML = `<img src="${im.src}" width="800" height="1000">`; v.tabIndex = -1; document.body.appendChild(v); v.focus(); });
}
function openChat(name) {
  current = name; const msgs = CHATS[name]; start = Math.max(0, msgs.length - 6);
  document.getElementById('main-wrap').innerHTML = `<div id="main"><header>${name}</header><div id="list"></div>
    <footer><div role="button" aria-label="Attach">+</div><div contenteditable="true" role="textbox" aria-label="Type a message"></div></footer></div>`;
  render('bottom');
  const box = document.getElementById('list');
  box.addEventListener('scroll', () => {           // older messages load at the top, a moment later
    if (box.scrollTop < 5 && start > 0 && !loading) { loading = true;
      setTimeout(() => { start = Math.max(0, start - 4); render('top'); loading = false; }, 300); }
  });
  const c = document.querySelector('#main footer [contenteditable]');
  c.addEventListener('keydown', (e) => { if (e.key !== 'Enter' || e.shiftKey) return; e.preventDefault();
    const text = c.innerText.trim(); if (!text) return; c.innerText = '';
    const m = {id: 'OUT' + Date.now(), group: CHATS[current][0].group, out: true, day: CHATS[current][CHATS[current].length - 1].day,
               chip: 'TODAY', date: '', time: '14:40', text, img: '', reactions: [], quote: quoting ? quoting.text : '', sent: false};
    CHATS[current].push(m); const q = quoting; quoting = null; render('bottom');
    setTimeout(() => { m.sent = true; post('/reply', {chat: current, to: q ? q.id : null, text}); render(); }, 400);
  });
}
function tray(i) { closePop(); const m = CHATS[current][i];
  const t = document.createElement('div'); t.id = 'tray'; t.setAttribute('role', 'dialog');
  t.innerHTML = QUICK.map(e => `<div role="button" aria-label="${e}"><img class="emoji" alt="${e}" width="20" height="20"></div>`).join('') + '<div role="button" aria-label="More reactions">+</div>';
  document.body.appendChild(t);
  t.querySelectorAll('[aria-label]').forEach(b => b.onclick = () => { const e = b.getAttribute('aria-label');
    if (e === 'More reactions') return picker(i); react(i, e); });
}
function picker(i) { closePop();
  const p = document.createElement('div'); p.id = 'picker';
  p.innerHTML = '<input placeholder="Search emoji"><span class="res"></span>'; document.body.appendChild(p);
  const inp = p.querySelector('input'), res = p.querySelector('.res');
  const draw = () => { const q = inp.value.toLowerCase();
    res.innerHTML = Object.entries(MORE).filter(([e, n]) => !q || n.includes(q)).map(([e]) => `<div role="button" aria-label="${e}"><img class="emoji" alt="${e}"></div>`).join('');
    res.querySelectorAll('[aria-label]').forEach(b => b.onclick = () => react(i, b.getAttribute('aria-label'))); };
  inp.oninput = draw; draw();
}
function react(i, e) { closePop(); const m = CHATS[current][i];
  m.reactions = m.reactions.filter(r => r.who !== 'You'); m.reactions.push({e, who: 'You'});
  post('/react', {chat: current, id: m.id, emoji: e}); render(); }
function rxList(i) { closePop(); const m = CHATS[current][i];
  const d = document.createElement('div'); d.id = 'rxlist'; d.setAttribute('role', 'dialog');
  d.innerHTML = `<div>${m.reactions.length} reaction${m.reactions.length > 1 ? 's' : ''}</div>` + m.reactions.map(r =>
    `<div><span>${r.who}</span>${r.who === 'You' ? '<span>Click to remove</span>' : ''}<img class="emoji" alt="${r.e}"></div>`).join('');
  document.body.appendChild(d); }
function menu(i) { closePop(); const m = CHATS[current][i];
  const d = document.createElement('ul'); d.id = 'menu'; d.setAttribute('role', 'application');
  d.innerHTML = '<li role="button">Reply</li><li role="button">Forward</li>'; document.body.appendChild(d);
  d.querySelector('li').onclick = () => { closePop(); quoting = m; document.querySelector('#main footer [contenteditable]').focus(); };
}
</script></body></html>"""


class FakeWAGroups:
    def __init__(self, chats):
        """chats: {name: [message dicts]} — see make_msg."""
        self.chats = chats
        self.reactions, self.replies = [], []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                page = PAGE.replace("__CHATS__", json.dumps(me.chats)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                (me.reactions if urlparse(self.path).path == "/react" else me.replies).append(body)
                for m in me.chats.get(body.get("chat"), []):          # keep it for the next page load
                    if urlparse(self.path).path == "/react" and m["id"] == body.get("id"):
                        m["reactions"] = [r for r in m["reactions"] if r["who"] != "You"] + [{"e": body["emoji"], "who": "You"}]
                self.send_response(200)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def make_msg(mid, group, day, chip, date_txt, time_txt, name="", phone="", member="", text="", img="", out=False,
             reactions=None):
    return {"id": mid, "group": group, "day": day, "chip": chip, "date": date_txt, "time": time_txt, "name": name,
            "phone": phone, "member": member, "text": text, "img": img, "out": out, "reactions": reactions or [],
            "quote": "", "sent": True}
