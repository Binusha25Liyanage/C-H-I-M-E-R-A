"""
fake_whatsapp.py
A small stand-in for WhatsApp Web, served on 127.0.0.1, for testing Chimera's sending in a real browser:
chat list, search box, a chat with its + (Attach) menu, 'Photos & videos', paste (Ctrl+V), the send preview
and the clock icon that turns into a tick. The server remembers every message that "arrived", and can break
things on purpose:

  broken_attach   chats whose + menu never opens
  broken_paste    chats where pasting images does nothing
  break_after_first_send   chats whose + menu and paste stop working after their first message, until the
                           page is reloaded (like WhatsApp Web getting stuck)
  slow            {chat: seconds} — uploads to these chats take that long. Like the real WhatsApp Web, a message
                  only ARRIVES when its upload has finished: close the browser before that and it never arrives.
Made-up chats only.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>WhatsApp</title>
<style>body{font-family:sans-serif;margin:0;display:flex;height:100vh}#side{width:300px;border-right:1px solid #ccc}
#main{flex:1;display:flex;flex-direction:column}#main header{padding:10px;background:#eee}#msgs{flex:1;overflow:auto}
#main footer{display:flex;gap:8px;padding:8px;background:#f5f5f5}#main footer [contenteditable]{flex:1;border:1px solid #bbb;min-height:24px}
#menu{position:absolute;bottom:60px;left:320px;background:#fff;border:1px solid #999}#menu div{padding:8px}
#preview{position:fixed;inset:0;background:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center}
#preview [aria-label=Send]{width:60px;height:60px;border-radius:30px;background:#00a884;position:fixed;right:60px;bottom:60px}
.row{padding:8px;cursor:pointer}</style></head><body>
<div id="side"><div contenteditable="true" role="textbox" data-tab="3" aria-label="Search input textbox" style="border:1px solid #999;margin:6px;min-height:20px"></div>
<div id="pane-side"></div></div>
<div id="main-wrap" style="flex:1;display:flex"></div>
<script>
const CHATS = __CHATS__, RECENT = __RECENT__, SLOW = __SLOW__, QUEUED = __QUEUED__, STORE = {};
for (const [chat, secs] of Object.entries(QUEUED))   // sent earlier, WhatsApp resumes the upload when it opens
  STORE[chat] = [{files: ['earlier.png'], caption: 'earlier', posted: false, until: Date.now() + 1000 * secs}];
let current = null, files = [];
const sync = (path) => { const x = new XMLHttpRequest(); x.open('GET', path, false); x.send(); return JSON.parse(x.responseText || '{}'); };
fetch('/loaded');
function list(names) {
  document.getElementById('pane-side').innerHTML = names.map(n => `<div class="row" role="listitem"><span title="${n}">${n}</span><i class="st"></i></div>`).join('');
  listIcons();
  document.querySelectorAll('#pane-side .row').forEach(r => r.onclick = () => openChat(r.querySelector('span').title));
}
list(RECENT);
const search = document.querySelector('#side [contenteditable]');
search.addEventListener('input', () => { const q = search.innerText.trim().toLowerCase();
  list(q ? CHATS.filter(c => c.toLowerCase().includes(q)) : RECENT); });
function listIcons() {               // like the real chat list: the last message's status, as status-time / status-check
  document.querySelectorAll('#pane-side .row').forEach(r => {
    const msgs = STORE[r.querySelector('span').title] || [], last = msgs[msgs.length - 1];
    r.querySelector('.st').innerHTML = last ? `<span data-icon="${last.posted ? 'status-check' : 'status-time'}"></span>` : '';
  });
}
function renderMsgs() {
  const box = document.getElementById('msgs'); if (!box || !current) return;
  box.innerHTML = (STORE[current] || []).map(m => `<div>${m.files.join(', ')} <span data-icon="${m.posted ? 'msg-check' : 'msg-time'}"></span></div>`).join('');
}
setInterval(() => {                 // an upload finishes -> the message arrives (recorded by the server) -> tick
  for (const [chat, msgs] of Object.entries(STORE)) for (const m of msgs) {
    if (!m.posted && Date.now() >= m.until) {
      m.posted = true;
      fetch('/sent', {method: 'POST', body: JSON.stringify({chat, files: m.files, caption: m.caption})});
    }
  }
  renderMsgs(); listIcons();
}, 200);
function openChat(name) {
  current = name;
  document.getElementById('main-wrap').innerHTML = `<div id="main"><header>${name}</header><div id="msgs"></div>
    <footer><div role="button" aria-label="Attach" id="attach">+</div><div contenteditable="true" role="textbox" aria-label="Type a message"></div></footer></div>`;
  document.getElementById('attach').onclick = attachMenu;
  renderMsgs();
  document.querySelector('#main footer [contenteditable]').addEventListener('paste', (e) => {
    if (sync('/allowed?what=paste&chat=' + encodeURIComponent(current)).ok === false) return;
    const fs = [...(e.clipboardData ? e.clipboardData.files : [])]; if (!fs.length) return;
    e.preventDefault(); showPreview(fs.map(f => f.name));
  });
}
function attachMenu() {
  if (sync('/allowed?what=attach&chat=' + encodeURIComponent(current)).ok === false) return;   // + does nothing
  const m = document.createElement('div'); m.id = 'menu';
  m.innerHTML = `<div role="button" id="docs">Document</div><div role="button" id="photos">Photos &amp; videos</div>
    <input type="file" accept="image/*,video/mp4,video/3gpp,video/quicktime" multiple style="display:none" id="pin">`;
  document.body.appendChild(m);
  const pin = document.getElementById('pin');
  document.getElementById('photos').onclick = () => pin.click();
  pin.onchange = () => { const n = [...pin.files].map(f => f.name); m.remove(); showPreview(n); };
  document.addEventListener('keydown', function esc(e) { if (e.key === 'Escape') { m.remove(); document.removeEventListener('keydown', esc); } });
}
function showPreview(names) {
  files = names;
  const p = document.createElement('div'); p.id = 'preview';
  p.innerHTML = `<div>${names.length} file(s)</div><div contenteditable="true" aria-label="Add a caption" style="border:1px solid #999;min-width:300px"></div>
    <div role="button" aria-label="Send"></div>`;
  document.body.appendChild(p);
  p.querySelector('[aria-label=Send]').onclick = () => {
    const cap = p.querySelector('[aria-label="Add a caption"]').innerText; p.remove();
    (STORE[current] = STORE[current] || []).push({files: files.slice(), caption: cap, posted: false,
                                                  until: Date.now() + 1000 * (SLOW[current] || 0.4)});
    renderMsgs();
  };
}
</script></body></html>"""


class FakeWhatsApp:
    def __init__(self, chats, recent, broken_attach=(), broken_paste=(), break_after_first_send=(), slow=None, queued=None):
        self.chats, self.recent = list(chats), list(recent)
        self.broken_attach, self.broken_paste = set(broken_attach), set(broken_paste)
        self.break_after = set(break_after_first_send)
        self.stuck = set()
        self.slow = dict(slow or {})
        self.queued = dict(queued or {})     # {chat: seconds}: an earlier message still uploading
        self.sent, self.loads = [], 0
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj):
                b = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if u.path == "/loaded":
                    me.loads += 1
                    me.stuck.clear()                  # a reload un-sticks the page
                    return self._json({})
                if u.path == "/allowed":
                    chat, what = q.get("chat", ""), q.get("what")
                    bad = chat in me.stuck or (what == "attach" and chat in me.broken_attach) or \
                        (what == "paste" and chat in me.broken_paste)
                    return self._json({"ok": not bad})
                page = (PAGE.replace("__CHATS__", json.dumps(me.chats)).replace("__RECENT__", json.dumps(me.recent))
                        .replace("__SLOW__", json.dumps(me.slow))
                        .replace("__QUEUED__", json.dumps(me.queued)).encode())
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                me.sent.append(body)
                if body.get("chat") in me.break_after:
                    me.stuck.add(body["chat"])
                return self._json({})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def files_for(self, chat):
        return [f for m in self.sent if m["chat"] == chat for f in m["files"]]

    def stop(self):
        self.httpd.shutdown()
