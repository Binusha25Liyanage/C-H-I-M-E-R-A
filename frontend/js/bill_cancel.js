// bill_cancel.js — Bill Cancellation: invoices asked to be cancelled in WhatsApp groups -> SFA invoice delivery returns,
// then a reaction on the photo. Screens: Requests (today, waiting for you, tagged, runs), Setup (once), and the pop-ups
// Find requests by date, Check a request (approval) and Type the numbers Chimera couldn't read.
// Relies on esc / openModal / closeModal / copyText / API (automation.js) and the shared chip / card styles.

const BC = { data: null, timer: null, visible: false, setup: null, setupDrawn: false, find: null, unread: null, waitScan: false };
const BC_STATE = {
  unread: ["chip-grey", "Reading…"], ready: ["chip-blue", "Ready to cancel"], approval: ["chip-missing", "Needs approval"],
  unreadable: ["chip-missing", "Can't read the number"], approved: ["chip-blue", "Approved — next run"],
  not_in_sfa: ["chip-warn", "Not in SFA yet · tagged"], cancelled: ["chip-ok", "Cancelled"], already: ["chip-ok", "Already returned"],
  others: ["chip-grey", "Cancelled by others"], done_by_you: ["chip-grey", "You had reacted"], dry_run: ["chip-grey", "Dry run done"],
  skipped: ["chip-grey", "Skipped"], failed: ["chip-missing", "Failed"], not_invoice: ["chip-grey", "Not an invoice"] };
const BC_RUN = { done: ["chip-ok", "Done"], partial: ["chip-warn", "Partly"], failed: ["chip-missing", "Failed"],
  cancelled: ["chip-grey", "Stopped"], running: ["chip-warn", "Running…"], busy: ["chip-warn", "Busy"], interrupted: ["chip-missing", "Interrupted"] };
const BC_MODES = { auto: "Today's requests", scan: "Find requests", process: "Selected invoices", options: "Read SFA's options", evening: "Evening reminder" };
const bcChip = (map, st) => { const c = map[st] || ["chip-grey", st || "—"]; return `<span class="chip ${c[0]}">${esc(c[1])}</span>`; };
const bcWhen = (s) => esc(String(s || "").replace("T", " ").slice(0, 16));
const bcShow = () => document.getElementById("bc-show").checked;

const BC_DEFAULT_URLS = { invoice_url: "https://lakmee.salespro.lk/it/invoice",
                          return_index_url: "https://lakmee.salespro.lk/it/Invoice_Delivery_Return/index",
                          approval_url: "https://lakmee.salespro.lk/it/Outlet/Approval/index" };

const BC_VERSION = "2026-12-31a";            // must match bill_cancel.BC_VERSION (screen and Python from the same update)
const BC_NEEDS = ["get_bill_cancel", "save_bill_cancel_settings", "start_bill_cancel", "stop_bill_cancel", "get_bill_cancel_day",
  "get_bill_cancel_request", "decide_bill_cancel", "add_bill_cancel_invoice", "untag_bill_cancel", "get_bill_cancel_run_log",
  "get_bill_cancel_message_image", "whatsapp_load_chats", "get_whatsapp_chat_list", "get_whatsapp_live",
  "get_cancel_register", "get_cancel_record", "make_cancel_report"];

function bcMissing() {
  const api = window.pywebview && window.pywebview.api;
  if (!api) return BC_NEEDS.slice();
  return BC_NEEDS.filter(n => typeof api[n] !== "function");
}

// Any Bill Cancellation button that fails says why, instead of doing nothing
function bcFailed(err) {
  const msg = String(err && (err.message || err) || "unknown error");
  BC.lastErr = msg;
  openModal({ title: "That didn't work", body: `<p>${esc(msg)}</p>${BC.loadErr ? `<p class="hint">${esc(BC.loadErr)}</p>` : ""}
      <p class="hint">If this keeps happening, close Chimera completely, start it again and send this message to support.</p>`,
    footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` });
}
window.addEventListener("unhandledrejection", (e) => {
  const st = String(e.reason && e.reason.stack || "");
  if (BC.visible && (st.includes("bill_cancel") || !st)) { e.preventDefault(); bcFailed(e.reason); }
});
window.addEventListener("error", (e) => {
  if (BC.visible && String(e.filename || "").includes("bill_cancel")) bcFailed(e.error || e.message);
});
function bcReady() {
  if (BC.data) return true;
  bcFailed(BC.loadErr || "Bill Cancellation hasn't loaded its data yet.");
  return false;
}

function bcErrBox(msg) {
  return `<div class="problem-box"><b>Bill Cancellation couldn't load its data</b>, so its buttons can't work yet: ${esc(msg)}<br>
    Check that every file from the update is in place — in <code>backend\\</code>: <code>bill_cancel.py</code>, <code>bill_cancel_store.py</code>,
    <code>bill_cancel_wa.py</code>, <code>bill_cancel_sfa.py</code>, <code>screen_text.py</code> and <code>api.py</code>; in <code>frontend\\js\\</code>:
    <code>bill_cancel.js</code> — then close Chimera completely and start it again.</div>`;
}
function bcLoadError(msg) {
  BC.loadErr = msg;
  document.getElementById("bc-banner").innerHTML = bcErrBox(msg);
}

async function loadBillCancel() {
  let r;
  try {
    const miss = bcMissing();
    if (miss.length) { bcLoadError(`the Python side Chimera is running doesn't have ${miss.join(", ")} — an older backend\\api.py is running (or Chimera wasn't restarted after the update).`); return; }
    r = await API().get_bill_cancel();
  } catch (e) { bcLoadError(String(e && e.message || e)); return; }
  if (!r || !r.ok) { bcLoadError(r && r.message || "no answer"); return; }
  if (r.version !== BC_VERSION) { bcLoadError(`the screen files are from update ${BC_VERSION} but the Python files are from ${r.version || "an older update"}` +
      (r.folder ? ` (Chimera is running from ${r.folder})` : "") + ". Paste all the files of the latest update."); BC.data = r; }
  else BC.loadErr = "";
  BC.data = r;
  renderBcBanner(); renderBcStats(); renderBcRequests(); renderBcTags(); renderBcRuns(); renderBcLive();
  if (!BC.setupDrawn) { BC.setup = JSON.parse(JSON.stringify(r.settings)); renderBcSetup(); BC.setupDrawn = true; }
  const active = !!(r.live && r.live.active);
  document.getElementById("bc-stop").style.display = active ? "" : "none";
  document.getElementById("bc-run").disabled = active;
  document.getElementById("bc-find").disabled = active;
  bcBadge(r.counts.needs_you);
  if (BC.find && BC.waitScan && !active) { BC.waitScan = false; bcFindLoad(); }
  if (BC.find && BC.find.live) bcFindLive();
  clearTimeout(BC.timer);
  if (BC.visible || BC.find) BC.timer = setTimeout(loadBillCancel, active ? 1500 : 10000);
}

function bcBadge(n) {
  const b = document.getElementById("nav-bc-badge");
  if (b) { b.style.display = n ? "" : "none"; b.textContent = n; }
  const t = document.getElementById("bc-tc-req"); if (t) t.textContent = n ? n : "";
}

function renderBcBanner() {
  const d = BC.data, s = d.settings, c = d.counts, out = [];
  if (BC.loadErr) out.push(bcErrBox(BC.loadErr));
  if (!s.chats.length) out.push(`<div class="problem-box">No WhatsApp groups are set yet — add them in <button class="link-btn" data-bc-tab="setup">Setup</button>.</div>`);
  if (!d.wa.profile_exists) out.push(`<div class="problem-box">WhatsApp isn't linked yet — link it in <button class="link-btn" data-bc-goto="whatsapp">WhatsApp Delivery</button>.</div>`);
  if (!d.reader.key.set) out.push(`<div class="banner-info" style="margin-bottom:12px;"><b>No photo reader key yet</b> — Bill Cancellation still works, but Chimera
      can't read the invoice numbers by itself: every invoice photo waits in “Type it” for you to type its number. To have them read automatically,
      add a <b>${esc(d.reader.name)} API key</b> (or a free Gemini key) in Itinerary Update › Settings. <button class="link-btn" data-bc-goto="itinerary-update">Open</button></div>`);
  if (c.needs_you) {
    const ap = d.requests.filter(r => r.status === "approval").length, un = d.requests.filter(r => r.status === "unreadable").length;
    out.push(`<div class="bc-warn"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 3l10 18H2z"/><path d="M12 10v5M12 18v.5"/></svg>
      <span><b>${c.needs_you} request${c.needs_you > 1 ? "s" : ""} need you:</b> ${[ap ? `${ap} to approve` : "", un ? `${un} number${un > 1 ? "s" : ""} Chimera couldn't read` : ""].filter(Boolean).join(", ")}.
      ${c.not_in_sfa ? ` ${c.not_in_sfa} invoice(s) aren't in SFA yet (rep asked to sync).` : ""}</span>
      ${un ? `<button class="btn-outline" id="bc-review-wa" title="WhatsApp goes to each unclear photo in turn; type its number in Chimera's box there">Check them in WhatsApp</button>` : ""}
      <button class="btn-primary bc-amber" id="bc-review">Review now</button></div>`);
  }
  if (s.dry_run) out.push(`<div class="banner-info" style="margin-bottom:12px;"><b>Dry run is on</b> — Chimera fills the delivery return in SFA but doesn't press SAVE,
      and doesn't react or reply in WhatsApp. Test on the test distributor, then switch it off in Setup.</div>`);
  document.getElementById("bc-banner").innerHTML = out.join("");
  const rv = document.getElementById("bc-review"); if (rv) rv.onclick = bcReviewNext;
  const rw = document.getElementById("bc-review-wa"); if (rw) rw.onclick = () => bcReviewInWa(null);
  const last = (d.runs || []).find(x => x.mode === "auto");
  document.getElementById("bc-last").textContent = last ? `Last automatic run ${bcWhen(last.started_at)} · ${d.auto ? "schedule on" : "schedule switched off"}` : "";
}

function renderBcStats() {
  const c = BC.data.counts;
  const tile = (label, v, cls) => `<div class="stat-card ${cls}"><div class="stat-label">${label}</div><div class="stat-value">${v}</div></div>`;
  document.getElementById("bc-stats").innerHTML = tile("CANCELLED TODAY", c.cancelled, "am-ok") + tile("CANCELLED BY OTHERS", c.others, "") +
    tile("WAITING FOR SFA SYNC", c.not_in_sfa, "bc-tile-warn") + tile("NEED YOU", c.needs_you, c.needs_you ? "am-bad" : "");
}

function bcAction(r) {
  const b = [];
  if (r.status === "approval") b.push(`<button class="btn-primary btn-small" data-bc-approve="${r.id}">Review</button>`);
  if (r.status === "unreadable") b.push(`<button class="btn-primary btn-small" data-bc-type="${r.id}">Type it</button>`);
  if (["ready", "approved", "failed", "dry_run"].includes(r.status) && r.invoice_no) b.push(`<button class="btn-outline btn-small" data-bc-now="${r.id}">Cancel now</button>`);
  if (r.status === "not_in_sfa") b.push(`<button class="link-btn" data-bc-now="${r.id}">Check now</button>`);
  if (r.has_image) b.push(`<button class="link-btn" data-bc-photo="${r.id}">Photo</button>`);
  return b.join(" ");
}

function bcStateCell(r) {
  let extra = "";
  if (r.status === "cancelled") extra = `SFA shows ${esc(r.sfa_return || "a return")}${r.reacted_at ? ` · reacted ${esc(BC.data.settings.emoji)}` : " · reaction pending"}`;
  else if (r.status === "already") extra = `SFA already shows ${esc(r.sfa_return)}${r.reacted_at ? " · reacted" : ""}`;
  else if (r.status === "not_in_sfa") extra = r.replied_at ? `Replied “please sync” ${bcWhen(r.replied_at).slice(11)}` : "Reply pending";
  else extra = esc((r.reason || "").slice(0, 160));
  return `${bcChip(BC_STATE, r.status)}${extra ? `<div class="hint" style="margin-top:4px;max-width:280px;">${extra}</div>` : ""}`;
}

function renderBcRequests() {
  const rs = BC.data.requests, today = BC.data.today;
  document.getElementById("bc-reqs").innerHTML = rs.map(r => `<tr>
      <td>${esc(r.msg_time)}${r.msg_date !== today ? `<div class="hint">${esc(r.msg_date)}</div>` : ""}</td>
      <td>${esc(r.chat || "Typed by you")}<div class="hint">${esc(r.sender || "")}</div></td>
      <td class="bc-mono ${r.status === "unreadable" ? "error" : ""}">${esc(r.invoice_no || r.invoice_read || "—")}</td>
      <td>${esc(r.sfa_territory || r.territory_text || "—")}</td>
      <td>${esc(r.sfa_amount || r.photo_amount || "—")}</td>
      <td>${bcStateCell(r)}</td>
      <td class="ds-acts">${bcAction(r)}</td></tr>`).join("")
    || `<tr><td colspan="7" class="hint">No cancel requests today yet. Automatic runs look at today's messages; use “Find requests by date…” for another day.</td></tr>`;
}

function renderBcTags() {
  const ts = BC.data.tagged;
  document.getElementById("bc-tags").innerHTML = ts.map(r => `<tr>
      <td class="bc-mono">${esc(r.invoice_no)}</td><td>${esc(r.territory_text || r.sfa_territory || "—")}</td>
      <td>${bcWhen(r.tag_since)}</td><td>${bcWhen(r.last_checked)}</td><td>${r.replied_at ? 1 : 0}</td>
      <td class="ds-acts"><button class="link-btn" data-bc-now="${r.id}">Check now</button> · <button class="link-btn" data-bc-untag="${r.id}">Remove tag</button></td></tr>`).join("")
    || '<tr><td colspan="6" class="hint">Nothing tagged — every invoice asked for was in SFA.</td></tr>';
}

function renderBcRuns() {
  const rs = BC.data.runs || [];
  document.getElementById("bc-runs").innerHTML = rs.map(r => `<tr>
      <td>${bcWhen(r.started_at)}</td><td>${esc(r.trigger)} · ${esc(BC_MODES[r.mode] || r.mode)}${r.dry_run && ["auto", "process"].includes(r.mode) ? ' <span class="chip chip-grey">dry run</span>' : ""}</td>
      <td>${bcChip(BC_RUN, r.status)}<div class="hint">${esc((r.message || "").slice(0, 220))}</div></td>
      <td><button class="link-btn" data-bc-log="${r.id}">Log</button></td></tr>`).join("")
    || '<tr><td colspan="4" class="hint">No runs yet.</td></tr>';
}

function bcLiveHtml(s) {
  const lanes = s.lanes || [], labels = BC.data.step_labels || {};
  const fin = lanes.filter(l => ["done", "failed", "skipped", "cancelled"].includes(l.status)).length;
  const icon = (st) => st === "done" ? "✓" : st === "failed" ? "!" : st === "skipped" ? "–" : "";
  return `<div class="card ds-live">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
      <div><b>${s.active ? (BC_MODES[s.kind] || "Bill cancellation") + "…" : "Last run"}</b>${s.dry_run ? ' <span class="chip chip-grey">dry run</span>' : ""}
        <span class="hint">· ${esc(s.trigger || "")} · ${esc((s.started_at || "").replace("T", " "))}${s.pause === "paused" ? " · paused" : ""}</span></div>
      <div>${s.result ? bcChip(BC_RUN, s.result.status) : ""}</div></div>
    <div class="progress"><div style="width:${s.active ? Math.min(99, Math.round(100 * fin / (lanes.length || 1))) : 100}%"></div></div>
    ${s.result && s.result.message ? `<div class="${s.result.ok ? "ok-box" : "problem-box"}">${esc(s.result.message)}</div>` : ""}
    <div class="lanes">${lanes.map(l => { const st = Object.keys(l.steps || {});
      return `<div class="lane ${l.status === "failed" ? "failed" : l.status === "done" ? "done" : ""}">
        <div><div class="lane-name">${esc(l.name)}</div><div class="lane-msg">${esc(l.message || "")}</div></div>
        <div class="stepper">${st.map(x => `<div class="st ${l.steps[x]}"><span class="dot">${icon(l.steps[x])}</span>${esc(labels[x] || ({ read: "Read chats", photos: "Read photos" })[x] || x)}</div>`).join("")}</div>
        <div class="lane-meta">${bcChip(BC_RUN, l.status === "queued" ? "" : l.status)}</div></div>`; }).join("")}</div>
    <details ${s.active ? "open" : ""}><summary class="hint">Log</summary>
      <div class="log-box">${(s.log || []).slice(-150).map(x => `<div class="lv-${x.level}">${esc(x.t)} ${x.lane ? `<span class="who">[${esc(x.lane)}]</span> ` : ""}${esc(x.msg)}</div>`).join("")}</div></details>
  </div>`;
}

function renderBcLive() {
  const s = BC.data.live || {}, el = document.getElementById("bc-live");
  el.innerHTML = (!s.active && !s.result) || s.kind === "scan" && BC.find ? "" : bcLiveHtml(s);
}

async function bcStart(opts) {
  if (!bcReady()) return { ok: false };
  const r = await API().start_bill_cancel(opts.mode || "auto", opts.ids || null, opts.day || null, opts.chats || null, bcShow());
  if (!r.ok) openModal({ title: "Couldn't start", body: `<p>${esc(r.message)}</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` });
  setTimeout(loadBillCancel, 400);
  return r;
}

// ------------------------------------------------------------------------------------------------ Setup
function renderBcSetup() {
  const s = BC.setup, d = BC.data;
  const chip = (txt, key, i) => `<span class="bc-chip">${esc(txt)} <button class="bc-x" data-bc-del="${key}" data-i="${i}" aria-label="Remove ${esc(txt)}">×</button></span>`;
  document.getElementById("bc-chats").innerHTML = s.chats.map((c, i) => chip(c, "chats", i)).join("") || '<span class="hint">No groups yet.</span>';
  const known = (typeof SH !== "undefined" && SH.waChats) || (d.wa.chats || []);
  const hint = document.getElementById("bc-chat-hint");
  if (!hint.dataset.busy) hint.textContent = known.length ? `${known.length} chats from your WhatsApp — click the box to pick.`
    : "No chats loaded yet — press “Load my chats” once, then pick from the list.";
  document.getElementById("bc-trusted").innerHTML = s.trusted.map((t, i) => chip(t.name + (t.phone ? ` · ${t.phone}` : ""), "trusted", i)).join("") || '<span class="hint">Nobody yet.</span>';
  document.getElementById("bc-words").innerHTML = s.cancel_words.map((w, i) => chip(w, "cancel_words", i)).join("");
  const ev = document.getElementById("bc-every"); ev.checked = s.every_photo !== false;
  document.getElementById("bc-words-hint").style.opacity = ev.checked ? ".6" : "1";
  ev.onchange = () => { s.every_photo = ev.checked; document.getElementById("bc-words-hint").style.opacity = ev.checked ? ".6" : "1"; };
  const pickBox = (id, opts, val) => {
    if (!opts || !opts.length) return `<input id="${id}" value="${esc(val)}" placeholder="exactly as SFA shows it">`;
    const all = opts.includes(val) || !val ? opts : [val, ...opts];
    return `<select id="${id}">${all.map(o => `<option ${o === val ? "selected" : ""} value="${esc(o)}">${esc(o)}${opts.includes(o) ? "" : " (not in SFA's list)"}</option>`).join("")}</select>`;
  };
  document.getElementById("bc-rtype-box").innerHTML = pickBox("bc-rtype", s.options.return_types, s.return_type);
  document.getElementById("bc-reason-box").innerHTML = pickBox("bc-reason", s.options.reasons, s.reason);
  const oh = document.getElementById("bc-opts-hint");
  if (!BC.waitOpts) oh.innerHTML = s.options.read_at ? `Read from SFA ${bcWhen(s.options.read_at)} · ${(s.options.return_types || []).length} return types · ${(s.options.reasons || []).length} reasons.`
    : "Not read from SFA yet — press the button (Chimera opens a recent invoice's Delivery Return page, reads both lists and saves nothing), or type the values exactly as SFA shows them.";
  document.getElementById("bc-emojis").innerHTML = d.emojis.map(([e, n]) => `<button class="bc-emo ${e === s.emoji ? "on" : ""}" data-bc-emoji="${esc(e)}" role="radio" aria-checked="${e === s.emoji}" aria-label="${esc(n)}">${e}</button>`).join("");
  document.getElementById("bc-reply").value = s.reply_text;
  document.getElementById("bc-reply-once").checked = !!s.reply_once;
  document.getElementById("bc-tagdays").value = s.tag_days;
  document.getElementById("bc-lookback").value = s.look_back_days;
  document.getElementById("bc-dry").checked = !!s.dry_run;
  document.getElementById("bc-amount").checked = !!s.check_amount;
  document.getElementById("bc-locked").checked = !!s.skip_locked;
  document.getElementById("bc-reader").textContent = `${d.reader.name} API (same key as Itinerary Update${d.reader.key.set ? "" : " — not added yet"})`;
  document.getElementById("bc-invoice_url").value = s.invoice_url || BC_DEFAULT_URLS.invoice_url;
  document.getElementById("bc-return_index_url").value = s.return_index_url || BC_DEFAULT_URLS.return_index_url;
  document.getElementById("bc-approval_url").value = s.approval_url || BC_DEFAULT_URLS.approval_url;
  document.getElementById("bc-approve").checked = s.approve_outlets !== false;
}

async function bcSaveSetup() {
  if (!bcReady()) return;
  const s = BC.setup;
  Object.assign(s, { return_type: document.getElementById("bc-rtype").value, reason: document.getElementById("bc-reason").value,
    reply_text: document.getElementById("bc-reply").value, reply_once: document.getElementById("bc-reply-once").checked,
    tag_days: document.getElementById("bc-tagdays").value, look_back_days: document.getElementById("bc-lookback").value,
    every_photo: document.getElementById("bc-every").checked, dry_run: document.getElementById("bc-dry").checked, check_amount: document.getElementById("bc-amount").checked,
    skip_locked: document.getElementById("bc-locked").checked, invoice_url: document.getElementById("bc-invoice_url").value,
    return_index_url: document.getElementById("bc-return_index_url").value,
    approval_url: document.getElementById("bc-approval_url").value, approve_outlets: document.getElementById("bc-approve").checked });
  const vals = {}; ["chats", "trusted", "cancel_words", "return_type", "reason", "emoji", "reply_text", "reply_once", "tag_days",
    "look_back_days", "every_photo", "dry_run", "check_amount", "skip_locked", "invoice_url", "return_index_url", "approval_url", "approve_outlets"].forEach(k => vals[k] = s[k]);
  const r = await API().save_bill_cancel_settings(vals);
  document.getElementById("bc-smsg").innerHTML = `<p class="${r.ok ? "hint" : "error"}">${esc(r.ok ? "Setup saved." : r.message)}</p>`;
  if (r.ok) { BC.setup = JSON.parse(JSON.stringify(r.settings)); BC.setupDrawn = true; renderBcSetup(); loadBillCancel(); }
}

function bcTab(t) {
  document.querySelectorAll("#bc-tabs .tab").forEach(b => b.classList.toggle("active", b.dataset.tab === t));
  document.getElementById("bc-panel-requests").style.display = t === "requests" ? "" : "none";
  document.getElementById("bc-panel-setup").style.display = t === "setup" ? "" : "none";
  const rg = document.getElementById("bc-panel-register");
  if (rg) { rg.style.display = t === "register" ? "" : "none"; if (t === "register") bcRegLoad(); }
}

// ------------------------------------------------------------------------------------- Cancelled invoices
// The record of every invoice Chimera handled. Only Chimera's own cancellations have a real cancel time; the others
// show when Chimera found / handled them, in grey italics.
const BCR_GROUPS = [["cancelled", "Cancelled by Chimera"], ["already", "Already cancelled"], ["dry_run", "Dry runs"],
                    ["not_cancelled", "Not cancelled"]];
const BCR = { f: null, terrs: [], rows: [], sum: null, page: 0 };
const bcrIso = (d) => d.toISOString().slice(0, 10);
function bcrRange(k) {
  const t = new Date(); t.setHours(12); const d = (x) => new Date(t.getTime() + x * 864e5);
  if (k === "today") return [bcrIso(t), bcrIso(t)];
  if (k === "yesterday") return [bcrIso(d(-1)), bcrIso(d(-1))];
  if (k === "week") return [bcrIso(d(-((t.getDay() + 6) % 7))), bcrIso(t)];
  if (k === "month") return [bcrIso(new Date(t.getFullYear(), t.getMonth(), 1, 12)), bcrIso(t)];
  if (k === "lastmonth") return [bcrIso(new Date(t.getFullYear(), t.getMonth() - 1, 1, 12)), bcrIso(new Date(t.getFullYear(), t.getMonth(), 0, 12))];
  return ["", ""];
}
const bcrWhen = (iso) => { if (!iso) return ""; const [d, t] = iso.split("T"); const p = d.split("-"); return `${p[2]}/${p[1]}/${p[0]}${t ? " " + t.slice(0, 5) : ""}`; };
const bcrMoney = (n) => n == null ? "" : Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

async function bcRegLoad() {
  if (!BCR.f) { const [a, b] = bcrRange("month"); BCR.f = { date_from: a, date_to: b, territories: [], groups: ["cancelled", "already"], search: "", quick: "month" }; }
  const box = document.getElementById("bc-register"); if (!box) return;
  if (!box.innerHTML) box.innerHTML = '<p class="hint"><span class="spinner"></span> Loading…</p>';
  let r; try { r = await API().get_cancel_register(BCR.f); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!r.ok) { box.innerHTML = `<div class="problem-box">${esc(r.message)}</div>`; return; }
  BCR.rows = r.rows; BCR.sum = r.summary; BCR.terrs = r.territories; BCR.page = 0;
  bcRegDraw();
}

function bcRegDraw() {
  const box = document.getElementById("bc-register"); if (!box) return;
  const f = BCR.f, s = BCR.sum, top = s.territories[0];
  const quick = [["today", "Today"], ["yesterday", "Yesterday"], ["week", "This week"], ["month", "This month"], ["lastmonth", "Last month"], ["all", "All dates"]];
  const shown = BCR.rows.slice(0, (BCR.page + 1) * 200);
  box.innerHTML = `
    <div class="card">
      <div class="bcr-filters">
        <label class="field">From <input type="date" id="bcr-from" value="${esc(f.date_from)}"></label>
        <label class="field">To <input type="date" id="bcr-to" value="${esc(f.date_to)}"></label>
        <label class="field">Territory <select id="bcr-terr"><option value="">All territories (${BCR.terrs.length})</option>
          ${BCR.terrs.map(t => `<option ${f.territories.length === 1 && f.territories[0] === t ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></label>
        <label class="field bcr-search">Search <input id="bcr-q" placeholder="Invoice no, outlet, rep, territory, group…" value="${esc(f.search)}"></label>
      </div>
      <div class="bcr-row">
        <span class="seg">${quick.map(([k, l]) => `<button data-q="${k}" class="${f.quick === k ? "on" : ""}">${l}</button>`).join("")}</span>
        <span class="bcr-groups">${BCR_GROUPS.map(([g, l]) => `<label class="bcr-g bcr-g-${g}"><input type="checkbox" data-g="${g}" ${f.groups.includes(g) ? "checked" : ""}> ${l}</label>`).join("")}</span>
      </div>
      <div class="stat-cards bcr-stats">
        <div class="stat-card"><div class="stat-label">Invoices</div><div class="stat-value">${s.n}</div>
          <div class="stat-sub">${[[s.cancelled, "by Chimera"], [s.already, "already cancelled"], [s.dry_run, "dry runs"], [s.not_cancelled, "not cancelled"]].filter(x => x[0]).map(x => x.join(" ")).join(" · ") || "—"}</div></div>
        <div class="stat-card"><div class="stat-label">Total amount</div><div class="stat-value">Rs ${Math.round(s.amount).toLocaleString()}</div><div class="stat-sub">SFA's net amount</div></div>
        <div class="stat-card"><div class="stat-label">Territories</div><div class="stat-value">${s.territories.length}</div><div class="stat-sub">${top ? `most: ${esc(top.territory)} · ${top.n}` : ""}</div></div>
      </div>
      <div class="bc-scroll"><table class="report-table am-table bcr-table"><thead><tr><th>Invoice no</th><th>Territory</th><th>Outlet</th>
        <th class="num">Amount</th><th>Cancelled on</th><th>Status</th><th>WhatsApp</th></tr></thead><tbody>
        ${shown.map(r => `<tr data-id="${r.id}" tabindex="0">
          <td class="mono">${esc(r.invoice_no || "—")}</td><td>${esc(r.territory)}</td><td>${esc(r.outlet)}</td>
          <td class="num">${bcrMoney(r.amount)}</td>
          <td class="${r.when_exact ? "" : "bcr-found"}" title="${r.when_exact ? "When Chimera cancelled it in SFA" : "When Chimera found / handled it — not the real cancel time"}">${esc(bcrWhen(r.when))}${r.when_exact ? "" : " *"}</td>
          <td><span class="bcr-st bcr-st-${r.group}">${esc(r.status_text)}</span></td>
          <td class="hint">${esc(r.chat)}${r.sender ? " · " + esc(r.sender) : ""}</td></tr>`).join("")
          || `<tr><td colspan="7" class="hint" style="padding:18px;">Nothing matches these filters.</td></tr>`}
      </tbody></table></div>
      ${BCR.rows.length > shown.length ? `<p><button class="btn-outline btn-small" id="bcr-more">Show more (${BCR.rows.length - shown.length})</button></p>` : ""}
      <div class="bcr-foot"><span class="hint">${shown.length} of ${BCR.rows.length} · <span class="bcr-found">grey times *</span> = when Chimera found or handled it
        (already cancelled in SFA or by someone else), not the real cancel time · click a row for the photo and its steps</span>
        <button class="btn-primary" id="bcr-report">Download report…</button></div>
    </div>`;
  let tq;
  const reload = () => { clearTimeout(tq); tq = setTimeout(bcRegLoad, 250); };
  document.getElementById("bcr-from").onchange = (e) => { f.date_from = e.target.value; f.quick = ""; reload(); };
  document.getElementById("bcr-to").onchange = (e) => { f.date_to = e.target.value; f.quick = ""; reload(); };
  document.getElementById("bcr-terr").onchange = (e) => { f.territories = e.target.value ? [e.target.value] : []; reload(); };
  document.getElementById("bcr-q").oninput = (e) => { f.search = e.target.value; clearTimeout(tq); tq = setTimeout(async () => {
    const pos = e.target.selectionStart; await bcRegLoad(); const n = document.getElementById("bcr-q"); if (n) { n.focus(); n.setSelectionRange(pos, pos); } }, 350); };
  box.querySelectorAll(".seg button[data-q]").forEach(b => b.onclick = () => { [f.date_from, f.date_to] = bcrRange(b.dataset.q); f.quick = b.dataset.q; reload(); });
  box.querySelectorAll("input[data-g]").forEach(c => c.onchange = () => {
    f.groups = [...box.querySelectorAll("input[data-g]:checked")].map(x => x.dataset.g); reload(); });
  box.querySelectorAll("tr[data-id]").forEach(tr => { const go = () => bcRecord(+tr.dataset.id);
    tr.onclick = go; tr.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } }; });
  const more = document.getElementById("bcr-more"); if (more) more.onclick = () => { BCR.page++; bcRegDraw(); };
  document.getElementById("bcr-report").onclick = bcReportDialog;
}

async function bcRecord(id) {
  let r; try { r = await API().get_cancel_record(id); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!r.ok) { openModal({ title: "Record", body: `<div class="problem-box">${esc(r.message)}</div>` }); return; }
  const x = r.record;
  openModal({ title: x.invoice_no || "Invoice", size: "lg", body: `
    <div class="bcr-detail">
      <div>${r.image ? `<img src="${r.image}" alt="Invoice photo" class="bcr-photo">` : '<div class="hint">No photo kept (typed by hand).</div>'}</div>
      <div><table class="bcr-kv">
        <tr><th>Status</th><td><span class="bcr-st bcr-st-${x.group}">${esc(x.status_text)}</span></td></tr>
        <tr><th>Territory</th><td>${esc(x.territory)}</td></tr><tr><th>Outlet</th><td>${esc(x.outlet)}</td></tr>
        <tr><th>Rep</th><td>${esc(x.rep)}</td></tr><tr><th>Amount</th><td>${x.amount == null ? "" : "Rs " + bcrMoney(x.amount)}</td></tr>
        <tr><th>${x.when_exact ? "Cancelled on" : "Found / handled"}</th><td class="${x.when_exact ? "" : "bcr-found"}">${esc(bcrWhen(x.when))}${x.when_exact ? "" : " (not the real cancel time)"}</td></tr>
        <tr><th>WhatsApp</th><td>${esc(x.chat)}${x.sender ? " · " + esc(x.sender) : ""} · ${esc(bcrWhen(x.msg_date + (x.msg_time ? "T" + x.msg_time : "")))}</td></tr>
        ${x.return_text ? `<tr><th>SFA shows</th><td>${esc(x.return_text)}</td></tr>` : ""}
        ${x.reason ? `<tr><th>Note</th><td>${esc(x.reason)}</td></tr>` : ""}</table>
        <h4 style="margin:14px 0 6px;">Steps</h4>
        <ol class="bcr-steps">${r.history.map(h => `<li><b>${esc(h.status_text)}</b> <span class="hint">${esc(bcrWhen(h.at))}</span>${h.reason ? `<div class="hint">${esc(h.reason)}</div>` : ""}</li>`).join("") || '<li class="hint">—</li>'}</ol>
      </div></div>` });
}

function bcReportDialog() {
  const f = BCR.f, D = { date_from: f.date_from, date_to: f.date_to, territories: [...f.territories], groups: [...f.groups],
    layout: "territory", format: "pdf", columns: ["invoice_no", "territory", "outlet", "when", "amount", "status"], quick: f.quick };
  const COLS = [["invoice_no", "Invoice no", true], ["territory", "Territory"], ["outlet", "Outlet"], ["amount", "Amount"], ["when", "Date & time cancelled"],
    ["status", "Status"], ["rep", "Rep"], ["whatsapp", "WhatsApp group & sender"], ["return", "Return type & reason"]];
  const draw = () => {
    const t = BCR.terrs.filter(x => !D.territories.includes(x));
    document.getElementById("modal-body").innerHTML = `
      <div class="bcr-dlg">
        <div class="bcr-sec"><div class="bcr-lb">1 · Dates</div>
          <div class="grid-2"><label class="field">From <input type="date" id="rd-from" value="${esc(D.date_from)}"></label>
          <label class="field">To <input type="date" id="rd-to" value="${esc(D.date_to)}"></label></div>
          <span class="seg">${[["today", "Today"], ["yesterday", "Yesterday"], ["week", "This week"], ["month", "This month"], ["lastmonth", "Last month"]]
            .map(([k, l]) => `<button data-q="${k}" class="${D.quick === k ? "on" : ""}">${l}</button>`).join("")}</span></div>
        <div class="bcr-sec"><div class="bcr-lb">2 · Territories</div>
          <label><input type="radio" name="rd-ta" value="all" ${D.territories.length ? "" : "checked"}> All territories</label>
          <label style="margin-left:14px;"><input type="radio" name="rd-ta" value="pick" ${D.territories.length ? "checked" : ""}> Choose</label>
          <div class="bcr-chips">${D.territories.map(x => `<span class="bcr-chip" data-x="${esc(x)}">${esc(x)} ×</span>`).join("")}
            <select id="rd-add"><option value="">+ add a territory</option>${t.map(x => `<option>${esc(x)}</option>`).join("")}</select></div></div>
        <div class="bcr-sec"><div class="bcr-lb">3 · Records to include</div>
          ${BCR_GROUPS.map(([g, l]) => `<label class="bcr-opt"><input type="checkbox" data-rg="${g}" ${D.groups.includes(g) ? "checked" : ""}>
            <span class="bcr-st bcr-st-${g}">${l}</span>${g === "already" ? ' <span class="hint">— its time is when Chimera found it</span>' : ""}</label>`).join("")}</div>
        <div class="bcr-sec grid-2">
          <div><div class="bcr-lb">4 · Layout</div><label class="bcr-line"><input type="radio" name="rd-l" value="territory" ${D.layout === "territory" ? "checked" : ""}> By territory, each with its total</label>
            <label class="bcr-line"><input type="radio" name="rd-l" value="date" ${D.layout === "date" ? "checked" : ""}> One list by date and time</label></div>
          <div><div class="bcr-lb">5 · Format</div><label class="bcr-line"><input type="radio" name="rd-f" value="pdf" ${D.format === "pdf" ? "checked" : ""}> PDF (with Chimera logo)</label>
            <label class="bcr-line"><input type="radio" name="rd-f" value="xlsx" ${D.format === "xlsx" ? "checked" : ""}> Excel</label></div></div>
        <div class="bcr-sec"><div class="bcr-lb">6 · Columns</div><div class="bcr-cols">${COLS.map(([k, l, fixed]) =>
          `<label><input type="checkbox" data-c="${k}" ${D.columns.includes(k) ? "checked" : ""} ${fixed ? "disabled" : ""}> ${l}</label>`).join("")}</div></div>
        <div class="bcr-sec bcr-sum" id="rd-sum" aria-live="polite"><span class="spinner"></span></div>
      </div>`;
    const m = document.getElementById("modal-body");
    m.querySelector("#rd-from").onchange = (e) => { D.date_from = e.target.value; D.quick = ""; draw(); };
    m.querySelector("#rd-to").onchange = (e) => { D.date_to = e.target.value; D.quick = ""; draw(); };
    m.querySelectorAll(".seg button[data-q]").forEach(b => b.onclick = () => { [D.date_from, D.date_to] = bcrRange(b.dataset.q); D.quick = b.dataset.q; draw(); });
    m.querySelectorAll("input[name=rd-ta]").forEach(x => x.onchange = () => { if (x.value === "all") D.territories = []; draw(); });
    m.querySelector("#rd-add").onchange = (e) => { if (e.target.value) D.territories.push(e.target.value); draw(); };
    m.querySelectorAll(".bcr-chip").forEach(c => c.onclick = () => { D.territories = D.territories.filter(x => x !== c.dataset.x); draw(); });
    m.querySelectorAll("input[data-rg]").forEach(c => c.onchange = () => { D.groups = [...m.querySelectorAll("input[data-rg]:checked")].map(x => x.dataset.rg); draw(); });
    m.querySelectorAll("input[name=rd-l]").forEach(x => x.onchange = () => { D.layout = x.value; });
    m.querySelectorAll("input[name=rd-f]").forEach(x => x.onchange = () => { D.format = x.value; });
    m.querySelectorAll("input[data-c]").forEach(c => c.onchange = () => { D.columns = ["invoice_no", ...[...m.querySelectorAll("input[data-c]:checked")].map(x => x.dataset.c).filter(k => k !== "invoice_no")]; });
    bcrSum();
  };
  const bcrSum = async () => {
    let r; try { r = await API().get_cancel_register({ ...D, search: "" }); } catch (e) { r = { ok: false }; }
    const el = document.getElementById("rd-sum"); if (!el) return;
    if (!r.ok) { el.innerHTML = ""; return; }
    const s = r.summary;
    el.innerHTML = `<div class="stat-cards bcr-stats"><div class="stat-card"><div class="stat-label">Invoices in the report</div><div class="stat-value">${s.n}</div></div>
      <div class="stat-card"><div class="stat-label">Total amount</div><div class="stat-value">Rs ${Math.round(s.amount).toLocaleString()}</div></div>
      <div class="stat-card"><div class="stat-label">Territories</div><div class="stat-value">${s.territories.length}</div></div></div>`;
    const go = document.getElementById("rd-go"); if (go) go.disabled = !s.n;
  };
  const run = async (preview) => {
    const msg = document.getElementById("rd-msg");
    if (!D.groups.length) { msg.innerHTML = '<span class="error">Tick at least one kind of record.</span>'; return; }
    if (D.date_from && D.date_to && D.date_from > D.date_to) { msg.innerHTML = '<span class="error">“From” is after “To”.</span>'; return; }
    msg.innerHTML = '<span class="spinner"></span> Making the report…';
    let r; try { r = await API().make_cancel_report({ ...D, preview: !!preview }, true); } catch (e) { r = { ok: false, message: String(e) }; }
    msg.innerHTML = r.ok ? `<span class="hint">${esc(r.message)} <button class="link-btn" id="rd-folder">Open the folder</button></span>` : `<span class="error">${esc(r.message)}</span>`;
    const fo = document.getElementById("rd-folder"); if (fo) fo.onclick = () => API().open_path(r.folder);
  };
  openModal({ title: "Cancelled invoices details report", size: "lg", body: "",
    footer: `<span class="grow" id="rd-msg"><span class="hint">Saved to Chimera\\reports\\cancelled_invoices</span></span>
      <button class="btn-outline" onclick="closeModal()">Cancel</button><button class="btn-outline" id="rd-prev">Preview</button>
      <button class="btn-primary" id="rd-go">Download report</button>` });
  document.getElementById("rd-go").onclick = () => run(false);
  document.getElementById("rd-prev").onclick = () => run(true);
  draw();
}

// ------------------------------------------------------------------------------------------------ Photo / log
async function bcPhoto(id) {
  const r = await API().get_bill_cancel_request(id);
  if (!r.ok) return;
  const q = r.request;
  openModal({ title: `${q.invoice_no || q.invoice_read || "Invoice photo"} — ${q.sender || q.chat}`, size: "lg",
    body: `<div class="bc-photo-wrap">${r.image ? `<img src="${r.image}" alt="Invoice photo">` : '<p class="hint">No photo saved.</p>'}
      <div><p><b>${esc(q.chat)}</b> · ${esc(q.msg_date)} ${esc(q.msg_time)}</p><p class="hint" style="white-space:pre-line;">${esc(q.caption || "(no caption)")}</p>
      <p>${bcChip(BC_STATE, q.status)}</p><p class="hint">${esc(q.reason || "")}</p></div></div>`,
    footer: `<button class="btn-primary" onclick="closeModal()">Close</button>` });
}

async function bcLog(id) {
  const r = await API().get_bill_cancel_run_log(id);
  openModal({ title: "Bill cancellation — log", size: "lg", body: `<pre class="log-box am-detail-log">${esc(r.text || "(no log)")}</pre>`,
    footer: `<button class="btn-outline" id="bcl-copy">Copy</button><button class="btn-primary" onclick="closeModal()">Close</button>` });
  document.getElementById("bcl-copy").onclick = (ev) => copyText(r.text, ev.target);
}

// ------------------------------------------------------------------------------------------------ Approval pop-up
async function bcReviewInWa(ids) {
  if (!bcReady()) return;
  const r = await API().start_bill_cancel("review", ids && ids.length ? ids : null, null, null, true);
  if (!r.ok) { openModal({ title: "Couldn't start", body: `<p>${esc(r.message)}</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` }); return; }
  openModal({ title: "Check the photos in WhatsApp", body: `<p>WhatsApp is opening. It goes to each unclear photo in turn — the right group, the message
      outlined in red and the photo opened.</p><p>Type the number in <b>Chimera's box</b> (top right of WhatsApp), press <b>Next ›</b> (or Enter) for the next photo,
      and <b>Done</b> when you've finished. The numbers then appear here, ready to cancel.</p>`,
    footer: `<button class="btn-outline" onclick="API().stop_bill_cancel();closeModal();">Close WhatsApp</button><button class="btn-primary" onclick="closeModal()">OK</button>` });
  setTimeout(loadBillCancel, 500);
}

function bcReviewNext() {
  const rs = BC.data.requests;
  const a = rs.find(r => r.status === "approval");
  if (a) return bcApproval(a.id);
  const u = rs.filter(r => r.status === "unreadable");
  if (u.length) return bcUnreadable(u.map(r => r.id), u[0].id);
  closeModal();
}

async function bcApproval(id) {
  const r = await API().get_bill_cancel_request(id);
  if (!r.ok) return;
  const q = r.request, s = BC.data.settings;
  const pending = BC.data.requests.filter(x => x.status === "approval");
  const pos = pending.findIndex(x => x.id === id) + 1;
  const sfa = q.sfa_territory || q.sfa_amount;
  const match = (a, b) => a && b ? (a.replace(/\W/g, "").toLowerCase() === b.replace(/\W/g, "").toLowerCase() ? '<span class="ok">✓ matches</span>' : '<span class="error">≠ different</span>') : "";
  openModal({ title: "Check this request before cancelling", size: "xl", body: `
    <p class="hint" style="margin-top:-6px;">Request ${pos || 1} of ${pending.length || 1} · ${esc(q.chat)} · ${esc(q.msg_date)} ${esc(q.msg_time)}</p>
    <div class="bc-approve">
      <figure class="bc-shot">${r.shot ? `<img src="${r.shot}" alt="Screenshot of the WhatsApp chat">` : r.image ? `<img src="${r.image}" alt="Invoice photo">` : '<p class="hint">No screenshot.</p>'}
        <figcaption class="hint">Screenshot of the chat · ${esc(q.sender || "")} ${esc(q.msg_time)}${r.image && r.shot ? ` · <button class="link-btn" data-bc-photo="${q.id}">Open the photo</button>` : ""}</figcaption></figure>
      <div class="bc-approve-side">
        <div class="bc-warn"><span><b>Why you're asked:</b> ${esc(q.reason || "Please check it.")}</span></div>
        <div class="form-row"><label>Invoice number (read from the photo)<input id="bca-inv" class="bc-mono" value="${esc(q.invoice_no || q.invoice_read)}"></label></div>
        <div class="form-row"><label>Territory (from the message)<input id="bca-terr" value="${esc(q.territory_text)}"></label></div>
        <div><b>Message:</b> <span class="hint" style="white-space:pre-line;">${esc(q.caption || "(no caption)")}</span></div>
        ${sfa ? `<dl class="bc-kv"><dt>SFA territory</dt><dd>${esc(q.sfa_territory)} ${match(q.territory_text, q.sfa_territory)}</dd>
            <dt>Customer</dt><dd>${esc(q.sfa_customer || "—")}</dd><dt>Sales rep</dt><dd>${esc(q.sfa_rep || "—")}</dd>
            <dt>Net amount</dt><dd>${esc(q.sfa_amount || "—")} <span class="hint">(photo: ${esc(q.photo_amount || "—")})</span></dd></dl>`
          : `<p class="hint">Not looked up in SFA yet — when you approve, Chimera finds it in View Invoices for ${esc(q.msg_date)} and cancels it
              (photo amount ${esc(q.photo_amount || "—")}).</p>`}
        <p class="hint">Will use: Return Type <b>${esc(s.return_type)}</b> · Reason <b>${esc(s.reason)}</b> · react <b>${esc(s.emoji)}</b>${s.dry_run ? " · <b>dry run</b>" : ""}</p>
        ${r.odd && r.odd.length ? `<label class="ds-switch"><input type="checkbox" id="bca-word" value="${esc(r.odd[0].toLowerCase())}"> Add “${esc(r.odd[0].toLowerCase())}” to my cancel words</label>` : ""}
        <div id="bca-msg"></div>
      </div></div>`,
    footer: `<span class="hint" style="margin-right:auto;">“Not a cancel request” leaves the photo unreacted and stops asking about it.</span>
      <button class="btn-outline" id="bca-skip">Not a cancel request</button><button class="btn-outline" id="bca-later">Decide later</button>
      <button class="btn-primary" id="bca-yes">Approve and cancel</button>` });
  const next = () => { setTimeout(async () => { await loadBillCancel(); const more = BC.data.requests.find(x => x.status === "approval" && x.id !== id);
    if (more) bcApproval(more.id); else { const u = BC.data.requests.filter(x => x.status === "unreadable"); if (u.length) bcUnreadable(u.map(x => x.id), u[0].id); else closeModal(); } }, 200); };
  document.getElementById("bca-skip").onclick = async () => { await API().decide_bill_cancel(id, "skip"); next(); };
  document.getElementById("bca-later").onclick = () => { closeModal(); };
  document.getElementById("bca-yes").onclick = async () => {
    const w = document.getElementById("bca-word");
    const res = await API().decide_bill_cancel(id, "approve", document.getElementById("bca-inv").value, document.getElementById("bca-terr").value, w && w.checked ? w.value : null);
    if (!res.ok) { document.getElementById("bca-msg").innerHTML = `<p class="error">${esc(res.message)}</p>`; return; }
    if (!(BC.data.live || {}).active) await API().start_bill_cancel("process", [id], null, null, bcShow());
    next();
  };
}

// ------------------------------------------------------------------------------------------------ Unreadable numbers pop-up
async function bcUnreadable(ids, current) {
  BC.unread = { ids, cur: current, typed: BC.unread && BC.unread.typed || {}, skip: BC.unread && BC.unread.skip || {}, cache: {}, rot: 0, zoom: 1 };
  await bcUnreadDraw();
}

async function bcUnreadDraw() {
  const U = BC.unread;
  for (const id of U.ids) if (!U.cache[id]) { const r = await API().get_bill_cancel_request(id); if (r.ok) U.cache[id] = r; }
  const cur = U.cache[U.cur]; if (!cur) return;
  const q = cur.request, typedN = U.ids.filter(i => (U.typed[i] || "").trim() || U.skip[i]).length;
  openModal({ title: `Chimera couldn't read ${U.ids.length} invoice number${U.ids.length > 1 ? "s" : ""}`, size: "xl", body: `
    <p class="hint" style="margin-top:-6px;">Pick one, look at the photo and type the number. “?” marks what Chimera wasn't sure of.</p>
    <div class="bc-unread">
      <div class="bc-unread-list">${U.ids.map(i => { const x = (U.cache[i] || {}).request || {}; const done = (U.typed[i] || "").trim() || U.skip[i];
        return `<button class="bc-item ${i === U.cur ? "on" : ""}" data-bcu-pick="${i}" aria-pressed="${i === U.cur}">
          <span class="bc-item-top"><b>${esc(x.sender || x.chat || "?")}</b><span class="hint">${esc(x.msg_time || "")}</span></span>
          <span class="bc-mono error">${esc(x.invoice_read || "nothing read")}</span>
          <span class="hint">${U.skip[i] ? "Skipped" : done ? "Typed ✓" : "Needs typing"}</span></button>`; }).join("")}</div>
      <div class="bc-unread-img">${cur.image ? `<img id="bcu-img" src="${cur.image}" alt="Invoice photo" style="transform:rotate(${U.rot}deg) scale(${U.zoom});">` : '<p class="hint" style="color:#ccc;">No photo saved — open it in WhatsApp.</p>'}
        <div class="bc-img-tools"><button class="btn-dark" id="bcu-zoom" aria-label="Zoom in">＋ Zoom</button><button class="btn-dark" id="bcu-unzoom" aria-label="Zoom out">－</button><button class="btn-dark" id="bcu-rot">⟳ Rotate</button>
          ${cur.shot ? `<button class="btn-dark" id="bcu-chat">Show the chat</button>` : ""}</div></div>
      <div class="bc-unread-side">
        <div><b>${esc(q.sender || "?")}</b> · ${esc(q.chat)}<div class="hint">${esc(q.msg_date)} ${esc(q.msg_time)} · “${esc((q.caption || "").slice(0, 120))}”</div></div>
        <div class="hint">Chimera read</div><div class="bc-mono bc-guess">${esc(q.invoice_read || "nothing")}</div>
        <div class="form-row"><label>Actual invoice number<input id="bcu-inv" class="bc-mono" value="${esc(U.typed[U.cur] ?? (q.invoice_no || q.invoice_read || ""))}" placeholder="INV/1000/…"></label></div>
        <div class="form-row"><label>Territory<input id="bcu-terr" value="${esc(q.territory_text)}"></label></div>
        <p class="hint">Chimera checks it in SFA (territory and amount must match) before cancelling, then reacts to <b>this</b> photo.</p>
        <label class="ds-switch"><input type="checkbox" id="bcu-skip" ${U.skip[U.cur] ? "checked" : ""}> Not a cancel request — skip it</label>
        <div class="form-row"><button class="btn-outline" id="bcu-prev">‹ Previous</button><button class="btn-outline" id="bcu-next">Next ›</button></div>
        <div id="bcu-msg"></div>
      </div></div>`,
    footer: `<span class="hint" style="margin-right:auto;">${typedN} of ${U.ids.length} done</span><button class="btn-outline" onclick="closeModal()">Later</button>
      <button class="btn-outline" id="bcu-wa" title="WhatsApp goes to each of these photos in turn">Check them in WhatsApp</button>
      <button class="btn-primary" id="bcu-save">Save and cancel the typed invoices</button>` });
  const keep = () => { U.typed[U.cur] = document.getElementById("bcu-inv").value; U.skip[U.cur] = document.getElementById("bcu-skip").checked;
    (U.cache[U.cur].request).territory_text = document.getElementById("bcu-terr").value; };
  const go = (d) => { keep(); const i = U.ids.indexOf(U.cur); U.cur = U.ids[(i + d + U.ids.length) % U.ids.length]; U.rot = 0; U.zoom = 1; bcUnreadDraw(); };
  document.querySelectorAll("[data-bcu-pick]").forEach(b => b.onclick = () => { keep(); U.cur = Number(b.dataset.bcuPick); U.rot = 0; U.zoom = 1; bcUnreadDraw(); });
  document.getElementById("bcu-prev").onclick = () => go(-1);
  document.getElementById("bcu-wa").onclick = () => { const ids = U.ids.filter((x, i) => !U.skip[x]); closeModal(); bcReviewInWa(ids); };
  document.getElementById("bcu-next").onclick = () => go(1);
  const img = () => document.getElementById("bcu-img");
  const tf = () => { if (img()) img().style.transform = `rotate(${U.rot}deg) scale(${U.zoom})`; };
  document.getElementById("bcu-zoom").onclick = () => { U.zoom = Math.min(4, U.zoom + 0.5); tf(); };
  document.getElementById("bcu-unzoom").onclick = () => { U.zoom = Math.max(1, U.zoom - 0.5); tf(); };
  document.getElementById("bcu-rot").onclick = () => { U.rot = (U.rot + 90) % 360; tf(); };
  const ch = document.getElementById("bcu-chat");
  if (ch) ch.onclick = () => { const i = img(); if (i) { const showing = i.dataset.chat === "1"; i.src = showing ? cur.image : cur.shot; i.dataset.chat = showing ? "" : "1"; ch.textContent = showing ? "Show the chat" : "Show the photo"; } };
  document.getElementById("bcu-save").onclick = async () => {
    keep();
    const go2 = [], errs = [];
    for (const id of U.ids) {
      if (U.skip[id]) { await API().decide_bill_cancel(id, "skip"); continue; }
      const v = (U.typed[id] || "").trim(); if (!v) continue;
      const res = await API().decide_bill_cancel(id, "approve", v, (U.cache[id].request || {}).territory_text || "");
      if (res.ok) go2.push(id); else errs.push(`${v}: ${res.message}`);
    }
    if (errs.length) { document.getElementById("bcu-msg").innerHTML = `<p class="error">${errs.map(esc).join("<br>")}</p>`; return; }
    BC.unread = null; closeModal();
    if (go2.length && !(BC.data.live || {}).active) await bcStart({ mode: "process", ids: go2 });
    else loadBillCancel();
  };
}

// ------------------------------------------------------------------------------------------------ Find requests pop-up
function bcFind(day) {
  if (!bcReady()) return;
  const s = BC.data.settings;
  BC.find = { day: day || BC.data.today, scope: "selected", chosen: new Set(s.chats.slice(0, 1)), q: "", data: null, sel: new Set(), view: null, live: false,
              how: "auto", show: bcShow() };
  bcFindDraw();
  loadBillCancel();
}

function bcFindGroups() {
  const F = BC.find, s = BC.data.settings;
  // every chat in your WhatsApp, watched groups (and what you ticked) first; typing filters the list
  // the chat list holds names or {name, group, …} entries; groups before one-to-one chats
  const raw = (typeof SH !== "undefined" && SH.waChats) || BC.data.wa.chats || [];
  const wa = raw.map(c => typeof c === "string" ? { name: c, group: true } : c).filter(c => c && c.name)
    .sort((a, b) => (b.group ? 1 : 0) - (a.group ? 1 : 0)).map(c => String(c.name));
  const all = [...new Set([...F.chosen, ...s.chats, ...wa].map(String))];
  const q = F.q.trim().toLowerCase();
  return q ? all.filter(c => c.toLowerCase().includes(q)) : all;
}

function bcFindDraw() {
  const F = BC.find, s = BC.data.settings;
  const groups = bcFindGroups();
  openModal({ title: "Find cancel requests", size: "xl", onClose: () => { BC.find = null; }, body: `
    <p class="hint" style="margin-top:-6px;">Pick a day and one or more groups. Chimera opens WhatsApp and lists the invoice photos nobody has dealt with.</p>
    <div class="bc-find-head">
      <label>Date<input type="date" id="bcf-day" value="${esc(F.day)}" max="${esc(BC.data.today)}"></label>
      <fieldset class="bc-scope"><legend>WhatsApp groups to scan</legend>
        <div class="bc-seg"><label class="${F.scope === "selected" ? "on" : ""}"><input type="radio" name="bcf-scope" value="selected" ${F.scope === "selected" ? "checked" : ""}> Selected groups</label>
          <label class="${F.scope === "all" ? "on" : ""}"><input type="radio" name="bcf-scope" value="all" ${F.scope === "all" ? "checked" : ""}> All watched groups (${s.chats.length})</label></div>
        ${F.scope === "selected" ? `<div class="bc-gl-top"><input id="bcf-q" placeholder="Search your WhatsApp chats…" value="${esc(F.q)}">
            <span class="hint" id="bcf-gcount">${F.chosen.size} ticked</span>
            <button class="btn-outline btn-small" id="bcf-gnone" type="button">Untick all</button>
            <button class="btn-outline btn-small" id="bcf-gload" type="button">&#8635; Load my chats</button></div>
          <div class="bc-glist" id="bcf-groups">${groups.map(c => bcFindRow(c)).join("")
            || '<span class="hint">No chat matches — press “Load my chats”, or type the exact name and press Enter.</span>'}</div>
          <span class="hint">All your WhatsApp chats — your watched groups are at the top. Tick one or several.</span>` : `<div class="hint">${s.chats.map(esc).join(", ") || "No watched groups yet — add them in Setup."}</div>`}
      </fieldset>
      <div class="bc-how">
        <div class="bc-seg"><label class="${F.how === "auto" ? "on" : ""}"><input type="radio" name="bcf-how" value="auto" ${F.how === "auto" ? "checked" : ""}> Chimera reads the chat</label>
          <label class="${F.how === "self" ? "on" : ""}"><input type="radio" name="bcf-how" value="self" ${F.how === "self" ? "checked" : ""}> I'll look myself in WhatsApp</label></div>
        <span class="hint">${F.how === "auto" ? "Chimera scrolls the day, saves the invoice photos and lists them below."
          : "Chimera opens the first group at this day in a WhatsApp window and stops there. Scroll, open photos and type the numbers in Chimera's box inside WhatsApp — or press ✂ Read and drag a box around the number on the photo; press Done there and they appear below."}
          ${F.how === "self" ? bcCropHint() : ""}</span>
        <div style="display:flex;gap:10px;align-items:center;justify-content:flex-end;flex-wrap:wrap;">
          ${F.how === "auto" ? `<label class="ds-show"><input type="checkbox" id="bcf-show" ${F.show ? "checked" : ""}> Show the browser</label>` : ""}
          <button class="btn-primary" id="bcf-search">${F.how === "auto" ? "Search WhatsApp" : "Open WhatsApp at this day"}</button></div>
      </div>
    </div>
    <div id="bcf-live"></div>
    <div class="bc-find-body"><div class="bc-find-main" id="bcf-main"><p class="hint">Press <b>Search WhatsApp</b> to read the day's messages.</p></div>
      <aside class="bc-chat" id="bcf-chat" aria-label="WhatsApp chat"></aside></div>`,
    footer: `<span class="hint" id="bcf-foot" style="margin-right:auto;"></span><button class="btn-outline" onclick="closeModal()">Close</button>
      <button class="btn-primary" id="bcf-go" disabled>Cancel selected invoices</button>` });
  document.getElementById("bcf-day").onchange = (e) => { F.day = e.target.value; F.data = null; bcFindLoad(); };
  document.querySelectorAll("input[name=bcf-scope]").forEach(r => r.onchange = () => { F.scope = r.value; bcFindDraw(); });
  const q = document.getElementById("bcf-q");
  if (q) {
    q.oninput = () => { F.q = q.value; const pos = q.selectionStart; bcFindRedrawGroups(); };
    q.onkeydown = (e) => { if (e.key === "Enter" && q.value.trim()) { F.chosen.add(q.value.trim()); F.q = ""; bcFindDraw(); } };
  }
  bcFindWireGroups();
  document.getElementById("bcf-search").onclick = bcFindSearch;
  document.querySelectorAll("input[name=bcf-how]").forEach(r => r.onchange = () => { F.how = r.value; bcFindDraw(); });
  const sh = document.getElementById("bcf-show"); if (sh) sh.onchange = () => { F.show = sh.checked; };
  document.getElementById("bcf-go").onclick = bcFindGo;
  if (F.data) bcFindRender(); else bcFindLoad();
}

function bcCropHint() {
  const c = BC.data.crop || {}, k = BC.data.reader && BC.data.reader.key && BC.data.reader.key.set;
  if (c.ok) return '<br><b>✂ Read:</b> Windows text recognition is ready.';
  if (k) return `<br><b>✂ Read:</b> your ${esc(BC.data.reader.name)} key reads the area you mark` + (c.why ? ` (Windows text recognition: ${esc(c.why)})` : "") + ".";
  return `<br><b>✂ Read:</b> <span class="error">${esc(c.why || "not available")}</span>`;
}

function bcFindRedrawGroups() {
  const F = BC.find, el = document.getElementById("bcf-groups"); if (!el) return;
  el.innerHTML = bcFindGroups().map(c => bcFindRow(c)).join("")
    || '<span class="hint">No chat matches — press “Load my chats”, or type the exact name and press Enter.</span>';
  bcFindWireGroups();
}

function bcFindRow(c) {
  const F = BC.find, w = BC.data.settings.chats.includes(c);
  return `<label class="bc-grow ${F.chosen.has(c) ? "on" : ""}"><input type="checkbox" data-bcf-g="${esc(c)}" ${F.chosen.has(c) ? "checked" : ""}>
    <span>${esc(c)}</span>${w ? '<span class="bc-gtag">watched</span>' : ""}</label>`;
}

function bcFindWireGroups() {
  const F = BC.find;
  document.querySelectorAll("[data-bcf-g]").forEach(cb => cb.onchange = () => {
    if (cb.checked) F.chosen.add(cb.dataset.bcfG); else F.chosen.delete(cb.dataset.bcfG);
    cb.parentElement.classList.toggle("on", cb.checked);
    const n = document.getElementById("bcf-gcount"); if (n) n.textContent = `${F.chosen.size} ticked`;
  });
  const none = document.getElementById("bcf-gnone");
  if (none) none.onclick = () => { F.chosen.clear(); bcFindRedrawGroups(); const n = document.getElementById("bcf-gcount"); if (n) n.textContent = "0 ticked"; };
  const ld = document.getElementById("bcf-gload");
  if (ld && !ld.dataset.wired) { ld.dataset.wired = "1"; ld.onclick = async () => {
    let r; try { r = await API().whatsapp_load_chats(); } catch (x) { r = { ok: false, message: String(x) }; }
    const n = document.getElementById("bcf-gcount");
    if (!r.ok) { if (n) n.innerHTML = `<span class="error">${esc(r.message)}</span>`; return; }
    ld.disabled = true; if (n) n.innerHTML = '<span class="spinner"></span> Reading your chats…';
    const wait = setInterval(async () => {
      let st; try { st = await API().get_whatsapp_live(); } catch (x) { return; }
      if (st.active) return;
      clearInterval(wait); ld.disabled = false;
      try { const c = await API().get_whatsapp_chat_list(); if (c && c.chats && c.chats.length) { SH.waChats = c.chats; BC.data.wa.chats = c.chats; } } catch (x) { /* keep */ }
      if (!BC.find) return;
      bcFindRedrawGroups(); const m = document.getElementById("bcf-gcount"); if (m) m.textContent = `${BC.find.chosen.size} ticked`;
    }, 1200); }; }
}

function bcFindChats() {
  const F = BC.find;
  return F.scope === "all" ? BC.data.settings.chats.slice() : [...F.chosen];
}

async function bcFindSearch() {
  const F = BC.find, chats = bcFindChats();
  if (!chats.length) { document.getElementById("bcf-main").innerHTML = '<p class="error">Pick at least one group.</p>'; return; }
  const self = F.how === "self";
  const r = await API().start_bill_cancel(self ? "browse" : "scan", null, F.day, chats, self ? true : !!F.show);
  if (!r.ok) { document.getElementById("bcf-main").innerHTML = `<p class="error">${esc(r.message)}</p>`; return; }
  F.live = true; BC.waitScan = true; F.data = null; F.selectNew = self;
  document.getElementById("bcf-main").innerHTML = self
    ? `<div class="banner-info"><span class="spinner"></span> Opening WhatsApp at ${esc(F.day)}… When it's open, type the invoice numbers in <b>Chimera's box</b>
        inside the WhatsApp window (top right — drag it by its red bar). <b>Pick photo</b> links a number to its message so Chimera can react to it.
        Press <b>Done</b> there and the numbers appear here.</div>`
    : '<p class="hint"><span class="spinner"></span> Reading WhatsApp…</p>';
  setTimeout(loadBillCancel, 600);
}

function bcFindLive() {
  const F = BC.find, s = BC.data.live || {}, el = document.getElementById("bcf-live"); if (!el) return;
  if (s.kind !== "scan" && s.kind !== "browse") { el.innerHTML = ""; return; }
  const last = (s.log || []).slice(-1)[0];
  el.innerHTML = s.active ? `<div class="banner-info"><span class="spinner"></span> ${esc(last ? last.msg : "Opening WhatsApp…")}
      <button class="link-btn" id="bcf-stop">${s.kind === "browse" ? "Close WhatsApp" : "Stop"}</button></div>`
    : (s.result ? `<div class="${s.result.ok ? "ok-box" : "problem-box"}">${esc(s.result.message)}</div>` : "");
  const st = document.getElementById("bcf-stop"); if (st) st.onclick = () => API().stop_bill_cancel();
  if (!s.active) F.live = false;
}

async function bcFindLoad() {
  const F = BC.find; if (!F) return;
  const chats = bcFindChats();
  const r = await API().get_bill_cancel_day(F.day, chats);
  if (!r.ok || !BC.find) return;
  F.data = r;
  F.sel = new Set(r.requests.filter(x => ["ready", "approved", "failed", "dry_run", "not_in_sfa"].includes(x.status) && x.invoice_no).map(x => x.id));
  if (F.selectNew) { const got = (BC.data.live || {}).browse_ids || []; if (got.length) F.sel = new Set(got); F.selectNew = false; }
  if (!F.view || !r.chats.includes(F.view)) F.view = r.chats[0] || null;
  bcFindRender();
}

function bcFindRender() {
  const F = BC.find, d = F.data; if (!d) return;
  const done = ["cancelled", "already", "others", "done_by_you", "skipped"];
  const rows = d.requests;
  const main = document.getElementById("bcf-main"); if (!main) return;
  const scanned = d.chats.length;
  const unclear = rows.filter(x => x.data_id && (x.status === "unreadable" || (x.status === "approval" && !x.invoice_no)));
  main.innerHTML = (!scanned ? `<p class="hint">No group has been read for ${esc(F.day)} yet — press <b>Search WhatsApp</b>.</p>` : "")
    + (unclear.length ? `<div class="bc-warn" style="margin-bottom:10px;"><span><b>${unclear.length} photo${unclear.length > 1 ? "s" : ""} Chimera couldn't read clearly.</b>
        Type the number in the row, or let WhatsApp take you to each photo.</span><button class="btn-primary bc-amber" id="bcf-wa">Check them in WhatsApp</button></div>` : "") + `
    <div class="bc-scroll"><table class="report-table am-table bc-table"><thead><tr><th><input type="checkbox" id="bcf-all" aria-label="Select all"></th><th>Photo</th>
      <th>Invoice no.</th><th>Territory</th><th>Sender · time</th><th>Note</th></tr></thead><tbody>
      ${rows.map(x => { const can = !done.includes(x.status); const sel = F.sel.has(x.id);
        return `<tr class="${sel ? "bc-sel" : ""}"><td>${can ? `<input type="checkbox" data-bcf-sel="${x.id}" ${sel ? "checked" : ""} aria-label="Select">` : ""}</td>
          <td>${x.thumb ? `<button class="bc-thumb" data-bcf-open="${x.id}" aria-label="Open the photo"><img src="${x.thumb}" alt=""></button>` : '<span class="bc-thumb bc-typed">typed</span>'}</td>
          <td>${x.status === "unreadable" || (x.status === "approval" && !x.invoice_no) ? `<input class="bc-mono bc-inline" data-bcf-inv="${x.id}" value="${esc(x.invoice_no || x.invoice_read || "")}" placeholder="type the number" aria-label="Invoice number">`
              : `<span class="bc-mono">${esc(x.invoice_no || "—")}</span>`}</td>
          <td>${esc(x.sfa_territory || x.territory_text || "—")}</td>
          <td>${esc(x.sender || "Added by you")}<div class="hint">${esc(x.chat)} · ${esc(x.msg_time)}</div></td>
          <td>${bcChip(BC_STATE, x.status)}<div class="hint" style="max-width:220px;">${esc((x.reason || x.caption || "").slice(0, 90))}</div>
            ${x.data_id ? `<button class="link-btn" data-bcf-show="${esc(x.chat)}|${esc(x.data_id)}">Show in chat →</button>` : ""}</td></tr>`; }).join("")
        || `<tr><td colspan="6" class="hint">${scanned ? "No invoice photos found for this day." : "—"}</td></tr>`}</tbody></table></div>
    <div class="bc-add-box"><b>Add an invoice number Chimera missed</b>
      <div class="form-row"><input id="bcf-new" class="bc-mono" placeholder="INV/1000/…" aria-label="Invoice number"><input id="bcf-newterr" placeholder="Territory" aria-label="Territory">
        <select id="bcf-link" aria-label="React to which message"><option value="">React to: no photo</option>
          ${[...rows.filter(x => x.data_id), ...d.photos].map(x => `<option value="${x.id}">${esc(x.msg_time)} · ${esc(x.sender || "?")} · ${esc(x.invoice_no || (x.status === "not_invoice" ? "photo" : x.invoice_read || "photo"))}</option>`).join("")}</select>
        <button class="btn-outline bc-red" id="bcf-add">Add</button></div><div id="bcf-addmsg"></div></div>`;
  document.getElementById("bcf-all").onchange = (e) => { document.querySelectorAll("[data-bcf-sel]").forEach(cb => { cb.checked = e.target.checked;
    const id = Number(cb.dataset.bcfSel); if (cb.checked) F.sel.add(id); else F.sel.delete(id); }); bcFindFoot(); };
  document.querySelectorAll("[data-bcf-sel]").forEach(cb => cb.onchange = () => { const id = Number(cb.dataset.bcfSel);
    if (cb.checked) F.sel.add(id); else F.sel.delete(id); cb.closest("tr").classList.toggle("bc-sel", cb.checked); bcFindFoot(); });
  document.querySelectorAll("[data-bcf-inv]").forEach(i => i.oninput = () => { const id = Number(i.dataset.bcfInv);
    if (i.value.trim()) F.sel.add(id); const cb = document.querySelector(`[data-bcf-sel="${id}"]`); if (cb && i.value.trim()) cb.checked = true; bcFindFoot(); });
  document.querySelectorAll("[data-bcf-open]").forEach(b => b.onclick = () => bcLightbox(Number(b.dataset.bcfOpen)));
  document.querySelectorAll("[data-bcf-show]").forEach(b => b.onclick = () => { const [c, id] = b.dataset.bcfShow.split("|"); F.view = c; F.focus = id; bcFindChat(); });
  document.getElementById("bcf-add").onclick = async () => {
    const res = await API().add_bill_cancel_invoice(document.getElementById("bcf-new").value, F.day, document.getElementById("bcf-newterr").value,
                                                    document.getElementById("bcf-link").value || null, F.view || "");
    document.getElementById("bcf-addmsg").innerHTML = `<p class="${res.ok ? "hint" : "error"}">${esc(res.message)}</p>`;
    if (res.ok) { await bcFindLoad(); if (res.id) { F.sel.add(res.id); bcFindRender(); } }
  };
  const fw = document.getElementById("bcf-wa"); if (fw) fw.onclick = () => bcReviewInWa(unclear.map(x => x.id));
  bcFindChat(); bcFindFoot();
}

function bcFindFoot() {
  const F = BC.find, n = F.sel.size, s = BC.data.settings;
  const from = new Date(F.day); from.setDate(from.getDate() - (Number(s.look_back_days) || 0));
  const f = (dt) => `${String(dt.getDate()).padStart(2, "0")}/${String(dt.getMonth() + 1).padStart(2, "0")}/${dt.getFullYear()}`;
  document.getElementById("bcf-foot").innerHTML = `SFA dates: <b>From ${f(from)} · To ${f(new Date(F.day))}</b> · Return Type <b>${esc(s.return_type)}</b> · Reason <b>${esc(s.reason)}</b> · Dry run <b>${s.dry_run ? "on" : "off"}</b>`;
  const b = document.getElementById("bcf-go"); b.disabled = !n; b.textContent = n ? `Cancel ${n} selected invoice${n > 1 ? "s" : ""}` : "Cancel selected invoices";
}

function bcFindChat() {
  const F = BC.find, d = F.data, el = document.getElementById("bcf-chat"); if (!el || !d) return;
  const msgs = (d.messages || {})[F.view] || [];
  el.innerHTML = `<div class="bc-chat-head"><div><b>${esc(F.view || "No chat read yet")}</b><div class="bc-chat-sub">${esc(F.day)} · scroll to see the whole day</div></div>
      ${d.chats.length > 1 ? `<select id="bcf-view" aria-label="Chat">${d.chats.map(c => `<option ${c === F.view ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>` : ""}</div>
    <div class="bc-chat-body">${msgs.length ? msgs.map(m => `<div class="bc-bub ${m.outgoing ? "out" : ""} ${F.focus === m.data_id ? "focus" : ""}" data-bcm="${esc(m.data_id)}">
        ${m.outgoing ? "" : `<div class="bc-who">~ ${esc(m.sender || "?")}</div>`}
        ${m.has_image ? `<button class="bc-chat-img" data-bcm-img="${esc(m.data_id)}">Photo — open image</button>` : (m.text === "" && !m.has_image ? '<span class="bc-dim">(photo)</span>' : "")}
        ${m.text ? `<div class="bc-txt">${esc(m.text)}</div>` : ""}
        <div class="bc-meta">${m.reactions ? `<span class="bc-rx">${esc(m.reactions.replace(/reactions?|view|\d+/gi, "").trim().slice(0, 12))}</span>` : ""}${esc(m.time)}</div></div>`).join("")
      : '<p class="bc-dim" style="padding:14px;">The chat appears here after a search.</p>'}</div>`;
  const v = document.getElementById("bcf-view"); if (v) v.onchange = () => { F.view = v.value; F.focus = null; bcFindChat(); };
  el.querySelectorAll("[data-bcm-img]").forEach(b => b.onclick = async () => {
    const r = await API().get_bill_cancel_message_image(F.view, F.day, b.dataset.bcmImg);
    if (r.ok) bcLightboxSrc(r.image); else b.textContent = r.message;
  });
  const f = F.focus && el.querySelector(`[data-bcm="${CSS.escape(F.focus)}"]`); if (f) f.scrollIntoView({ block: "center" });
}

async function bcLightbox(id) {
  const r = await API().get_bill_cancel_request(id);
  if (r.ok && r.image) bcLightboxSrc(r.image);
}

function bcLightboxSrc(src) {
  let lb = document.getElementById("bc-lightbox");
  if (!lb) { lb = document.createElement("div"); lb.id = "bc-lightbox"; document.body.appendChild(lb); }
  lb.innerHTML = `<div class="bc-lb-inner"><img src="${src}" alt="Photo"><button class="btn-primary" id="bc-lb-close">Close</button></div>`;
  lb.style.display = "flex";
  const close = () => { lb.style.display = "none"; };
  lb.onclick = (e) => { if (e.target === lb) close(); };
  document.getElementById("bc-lb-close").onclick = close;
}

async function bcFindGo() {
  const F = BC.find, ids = [...F.sel], errs = [];
  for (const id of ids) {
    const x = F.data.requests.find(r => r.id === id); if (!x) continue;
    const inp = document.querySelector(`[data-bcf-inv="${id}"]`);
    if (inp || ["approval", "unreadable"].includes(x.status)) {
      const res = await API().decide_bill_cancel(id, "approve", inp ? inp.value : x.invoice_no, null);
      if (!res.ok) errs.push(`${(inp && inp.value) || x.invoice_read || "?"}: ${res.message}`);
    }
  }
  if (errs.length) { document.getElementById("bcf-addmsg").innerHTML = `<p class="error">${errs.map(esc).join("<br>")}</p>`; return; }
  const r = await API().start_bill_cancel("process", ids, F.day, null, bcShow());
  if (!r.ok) { document.getElementById("bcf-addmsg").innerHTML = `<p class="error">${esc(r.message)}</p>`; return; }
  BC.find = null; closeModal(); bcTab("requests"); setTimeout(loadBillCancel, 400);
}

// ------------------------------------------------------------------------------------------------ wiring
(function wireBillCancel() {
  const v = document.getElementById("view-bill-cancel"); if (!v) return;
  document.getElementById("bc-run").onclick = () => bcStart({ mode: "auto" });
  document.getElementById("bc-find").onclick = () => bcFind();
  document.getElementById("bc-stop").onclick = async () => { await API().stop_bill_cancel(); loadBillCancel(); };
  document.querySelectorAll("#bc-tabs .tab").forEach(b => b.onclick = () => bcTab(b.dataset.tab));
  document.getElementById("bc-save").onclick = bcSaveSetup;
  const add = (key, val) => { if (!val || !bcReady()) return; if (BC.setup[key].includes(val)) return; BC.setup[key].push(val); renderBcSetup(); };
  document.getElementById("bc-chat-add").onclick = () => { const i = document.getElementById("bc-chat-in"); add("chats", i.value.trim()); i.value = ""; };
  document.getElementById("bc-chat-in").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && document.getElementById("bc-chat-list").style.display === "none") document.getElementById("bc-chat-add").click(); });
  document.getElementById("bc-word-add").onclick = () => { const i = document.getElementById("bc-word-in"); add("cancel_words", i.value.trim().toLowerCase()); i.value = ""; };
  document.getElementById("bc-tr-add").onclick = () => { if (!bcReady()) return; const n = document.getElementById("bc-tr-name"), p = document.getElementById("bc-tr-phone");
    if (n.value.trim() || p.value.trim()) BC.setup.trusted.push({ name: n.value.trim(), phone: p.value.trim() }); n.value = ""; p.value = ""; renderBcSetup(); };
  document.getElementById("bc-read-opts").onclick = async (e) => {
    if (!bcReady()) return;
    const btn = e.currentTarget, hint = document.getElementById("bc-opts-hint");
    const vals = { return_type: document.getElementById("bc-rtype").value || "Whole Invoice Based",
                   invoice_url: document.getElementById("bc-invoice_url").value || BC_DEFAULT_URLS.invoice_url };
    let r;
    try {
      const sv = await API().save_bill_cancel_settings(vals);
      if (!sv.ok) { hint.innerHTML = `<span class="error">${esc(sv.message)}</span>`; return; }
      r = await API().start_bill_cancel("options", null, null, null, bcShow());
    } catch (x) { hint.innerHTML = `<span class="error">${esc(String(x && x.message || x))}</span>`; return; }
    if (!r.ok) { hint.innerHTML = `<span class="error">${esc(r.message)}</span>`; return; }
    btn.disabled = true; BC.waitOpts = true;
    hint.innerHTML = '<span class="spinner"></span> Logging in to SFA…';
    const wait = setInterval(async () => {
      let d; try { d = await API().get_bill_cancel(); } catch (x) { return; }
      const lv = (d && d.live) || {};
      if (lv.active) { const last = (lv.log || []).slice(-1)[0]; if (last) hint.innerHTML = `<span class="spinner"></span> ${esc(last.msg.slice(0, 110))}`; return; }
      clearInterval(wait); btn.disabled = false; BC.waitOpts = false;
      if (d && d.ok) { BC.setup.options = d.settings.options; if (lv.result && lv.result.ok) { BC.setup.return_type = d.settings.return_type; } renderBcSetup(); }
      hint.innerHTML = lv.result && !lv.result.ok ? `<span class="error">Couldn't read them: ${esc(lv.result.message)}</span>`
        : `${esc((lv.result || {}).message || "Done.")} Pick the values above, then Save setup.`;
      loadBillCancel();
    }, 1500);
  };
  document.getElementById("bc-url-reset").onclick = () => {
    document.getElementById("bc-invoice_url").value = BC_DEFAULT_URLS.invoice_url;
    document.getElementById("bc-return_index_url").value = BC_DEFAULT_URLS.return_index_url;
    document.getElementById("bc-approval_url").value = BC_DEFAULT_URLS.approval_url;
  };
  // WhatsApp pickers (the same list as Rep Attendance / WhatsApp Delivery) and "Load my chats"
  window.addEventListener("DOMContentLoaded", () => {
    if (typeof waChatPicker !== "function") return;
    waChatPicker(document.getElementById("bc-chat-in"), document.getElementById("bc-chat-list"));
    waChatPicker(document.getElementById("bc-tr-name"), document.getElementById("bc-tr-list"));
  });
  document.querySelectorAll(".bc-load-chats").forEach(b => b.onclick = async () => {
    const msg = document.getElementById("bc-chat-hint");
    let r; try { r = await API().whatsapp_load_chats(); } catch (x) { r = { ok: false, message: String(x) }; }
    if (!r.ok) { msg.innerHTML = `<span class="error">${esc(r.message)}</span>`; return; }
    b.disabled = true; msg.dataset.busy = "1"; msg.innerHTML = '<span class="spinner"></span> Opening WhatsApp and reading your chats…';
    const wait = setInterval(async () => {
      let st; try { st = await API().get_whatsapp_live(); } catch (x) { return; }
      if (st.active) { const last = (st.log || []).slice(-1)[0]; if (last) msg.innerHTML = `<span class="spinner"></span> ${esc(last.msg.slice(0, 80))}`; return; }
      clearInterval(wait); b.disabled = false; msg.dataset.busy = "";
      try { const c = await API().get_whatsapp_chat_list(); if (c && c.chats && c.chats.length) SH.waChats = c.chats; } catch (x) { /* keep */ }
      const n = (typeof SH !== "undefined" && SH.waChats || []).length;
      msg.innerHTML = st.result && !st.result.ok ? `<span class="error">${esc(st.result.message)}</span>` : `${n} chats loaded — click the box above to pick.`;
    }, 1200);
  });
  v.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.bcDel) { BC.setup[b.dataset.bcDel].splice(Number(b.dataset.i), 1); renderBcSetup(); }
    if (b.dataset.bcEmoji) { BC.setup.emoji = b.dataset.bcEmoji; renderBcSetup(); }
    if (b.dataset.bcTab) bcTab(b.dataset.bcTab);
    if (b.dataset.bcGoto) { if (b.dataset.bcGoto === "whatsapp") openAction("whatsapp"); else switchView(b.dataset.bcGoto); }
    if (b.dataset.bcApprove) bcApproval(Number(b.dataset.bcApprove));
    if (b.dataset.bcType) { const u = BC.data.requests.filter(r => r.status === "unreadable").map(r => r.id); bcUnreadable(u, Number(b.dataset.bcType)); }
    if (b.dataset.bcNow) bcStart({ mode: "process", ids: [Number(b.dataset.bcNow)] });
    if (b.dataset.bcPhoto) bcPhoto(Number(b.dataset.bcPhoto));
    if (b.dataset.bcLog) bcLog(Number(b.dataset.bcLog));
    if (b.dataset.bcUntag) { await API().untag_bill_cancel(Number(b.dataset.bcUntag)); loadBillCancel(); }
  });
  document.getElementById("modal-body").addEventListener("click", (e) => {
    const b = e.target.closest("[data-bc-photo]"); if (b && document.querySelector(".bc-approve")) bcLightbox(Number(b.dataset.bcPhoto));
  });
})();

window.onBillCancelView = (on) => {
  BC.visible = on;
  if (on) {
    BC.setupDrawn = false; loadBillCancel();
    if (typeof SH !== "undefined" && !SH.waChats) API().get_whatsapp_chat_list().then(c => { if (c && c.chats && c.chats.length) SH.waChats = c.chats; }).catch(() => {});
  } else if (!BC.find) clearTimeout(BC.timer);
};
window.openBillCancel = async (what) => {
  switchView("bill-cancel");
  await loadBillCancel();
  if (what === "find") bcFind(BC.data.today);
  else if (what === "review") bcReviewNext();
  else if (what === "setup") bcTab("setup");
};
window.loadBillCancel = loadBillCancel;
