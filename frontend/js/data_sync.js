// data_sync.js — Data Sync screen: sync items (built-in + your own), live progress, "before scheduled reports"
// settings and recent syncs. Read only towards SFA. Relies on esc / openModal / closeModal / copyText (automation.js).

const DS = { data: null, timer: null, draft: null, visible: false };
const DS_CHIP = { done: ["chip-ok", "Synced"], failed: ["chip-missing", "Failed"], skipped: ["chip-grey", "Fresh — skipped"],
                  cancelled: ["chip-grey", "Stopped"], running: ["chip-warn", "Syncing…"], queued: ["chip-grey", "Waiting"],
                  partial: ["chip-warn", "Partly"], busy: ["chip-warn", "Busy"] };
const dsChip = (st) => { const c = DS_CHIP[st] || ["chip-grey", st || "—"]; return `<span class="chip ${c[0]}">${esc(c[1])}</span>`; };

function dsWhen(iso) {
  if (!iso) return '<span class="muted">never</span>';
  const d = new Date(iso), mins = Math.round((Date.now() - d.getTime()) / 60000);
  const ago = mins < 1 ? "just now" : mins < 60 ? `${mins} min ago` : mins < 1440 ? `${Math.round(mins / 60)} h ago` : `${Math.round(mins / 1440)} day(s) ago`;
  return `${esc(iso.replace("T", " ").slice(0, 16))}<div class="hint">${ago}</div>`;
}

async function loadDataSync() {
  let r;
  try { r = await API().get_data_sync(); } catch (e) { return; }
  if (!r || !r.ok) return;
  DS.data = r;
  renderDsItems(); renderDsLive(); renderDsHistory();
  if (!DS.settingsDrawn) { renderDsSettings(); DS.settingsDrawn = true; }
  const active = !!(r.live && r.live.active);
  document.getElementById("ds-stop").style.display = active ? "" : "none";
  document.getElementById("ds-all").disabled = active;
  clearTimeout(DS.timer);
  if (DS.visible) DS.timer = setTimeout(loadDataSync, active ? 1500 : 10000);
}

function renderDsItems() {
  const items = DS.data.items, live = DS.data.live || {};
  const running = live.active ? new Set((live.lanes || []).filter(l => l.status === "running").map(l => l.name)) : new Set();
  document.getElementById("ds-items").innerHTML = items.map(it => `
    <tr class="${it.enabled ? "" : "muted"}">
      <td><b>${esc(it.label)}</b>${it.builtin ? ' <span class="chip chip-grey">built in</span>' : ""}${it.enabled ? "" : ' <span class="chip chip-grey">off</span>'}</td>
      <td class="ds-what">${esc(it.what)}</td>
      <td>${dsWhen(it.last_ok)}</td>
      <td>${it.rows == null ? "—" : Number(it.rows).toLocaleString()}</td>
      <td>${running.has(it.label) ? dsChip("running") : it.last_status ? dsChip(it.last_status) : '<span class="muted">—</span>'}
        ${it.last_status === "failed" && !running.has(it.label) ? `<div class="hint ds-err">${esc(it.last_message || "")}</div>` : ""}</td>
      <td class="ds-acts"><button class="btn-outline btn-small" data-ds-sync="${esc(it.key)}" ${live.active ? "disabled" : ""}>Sync now</button>
        ${it.builtin ? "" : `<button class="link-btn" data-ds-view="${it.id}">View data</button>
          <button class="link-btn" data-ds-edit="${it.id}">Edit</button><button class="link-btn danger" data-ds-del="${it.id}">Delete</button>`}</td>
    </tr>`).join("");
}

function renderDsLive() {
  const s = DS.data.live || {}, el = document.getElementById("ds-live");
  if (!s.active && !s.result) { el.innerHTML = ""; return; }
  const lanes = s.lanes || [], labels = DS.data.step_labels || {};
  const fin = lanes.filter(l => ["done", "failed", "skipped", "cancelled"].includes(l.status)).length;
  const icon = (st) => st === "done" ? "✓" : st === "failed" ? "!" : st === "skipped" ? "–" : "";
  el.innerHTML = `<div class="card ds-live">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <div><b>${s.active ? "Syncing from SFA…" : "Last Data Sync"}</b> <span class="hint">· ${esc(s.trigger || "")} · ${esc((s.started_at || "").replace("T", " "))}</span></div>
      <div>${s.result ? dsChip(s.result.status) : ""}</div></div>
    <div class="progress"><div style="width:${s.active ? Math.min(99, Math.round(100 * fin / (lanes.length || 1))) : 100}%"></div></div>
    ${s.result && s.result.message ? `<div class="${s.result.ok ? "ok-box" : "problem-box"}">${esc(s.result.message)}</div>` : ""}
    <div class="lanes">${lanes.map(l => { const st = Object.keys(l.steps || {});
      return `<div class="lane ${l.status === "failed" ? "failed" : l.status === "done" ? "done" : ""}">
        <div><div class="lane-name">${esc(l.name)}</div><div class="lane-msg">${esc(l.message || "")}</div></div>
        <div class="stepper">${st.map(x => `<div class="st ${l.steps[x]}"><span class="dot">${icon(l.steps[x])}</span>${esc(labels[x] || x)}</div>`).join("")}</div>
        <div class="lane-meta">${dsChip(l.status)}<div>${l.elapsed ? l.elapsed + "s" : ""}</div></div></div>`; }).join("")}</div>
    <details ${s.active ? "open" : ""}><summary class="hint">Log</summary>
      <div class="log-box">${(s.log || []).slice(-150).map(x => `<div class="lv-${x.level}">${esc(x.t)} ${x.lane ? `<span class="who">[${esc(x.lane)}]</span> ` : ""}${esc(x.msg)}</div>`).join("")}</div></details>
  </div>`;
}

function renderDsHistory() {
  const h = DS.data.history || [];
  document.getElementById("ds-history").innerHTML = h.map(r => `<tr>
      <td>${esc((r.started_at || "").replace("T", " ").slice(0, 16))}</td><td>${esc(r.item_label)}</td><td>${esc(r.trigger)}</td>
      <td>${dsChip(r.status)}<div class="hint">${esc((r.message || "").slice(0, 160))}</div></td>
      <td>${r.row_count == null ? "—" : r.row_count}</td>
      <td><button class="link-btn" data-ds-log="${r.id}">Details</button></td></tr>`).join("")
    || '<tr><td colspan="6" class="hint">No syncs yet.</td></tr>';
}

function renderDsSettings() {
  const st = DS.data.settings, items = DS.data.items;
  document.getElementById("ds-before").checked = !!st.before;
  document.getElementById("ds-fresh").value = st.fresh_min;
  document.getElementById("ds-fail").value = st.fail_action;
  document.getElementById("ds-before-items").innerHTML = items.map(it => `<label><input type="checkbox" class="ds-bi" value="${esc(it.key)}"
      ${st.before_items.includes(it.key) ? "checked" : ""} ${it.enabled ? "" : "disabled"}><b>${esc(it.label)}</b>
      ${it.enabled ? "" : '<span class="muted">item is off</span>'}</label>`).join("");
  dsBeforeNote();
}
function dsBeforeNote() {
  const on = document.getElementById("ds-before").checked, n = document.querySelectorAll(".ds-bi:checked").length;
  const fresh = Number(document.getElementById("ds-fresh").value || 0), stop = document.getElementById("ds-fail").value === "stop";
  document.getElementById("ds-before-items").style.opacity = on ? 1 : 0.5;
  document.getElementById("ds-before-note").textContent = !on ? "Off — scheduled reports start straight away with the data Chimera has."
    : !n ? "Nothing ticked — scheduled reports start straight away."
    : `Before each scheduled report: ${n} item(s) synced` + (fresh ? `, unless synced in the last ${fresh} min` : ", every time")
      + `. If one fails: ${stop ? "the report isn't built and you get a notification" : "the report is built with the last synced data (noted in its log)"}.`;
}

// ------------------------------------------------------------------ add / edit your own item
const DS_TYPES = { dropdown: "Dropdown", multiselect: "Multi-select", date: "Date", text: "Text", toggle: "Toggle" };
function openDsItem(it) {
  DS.draft = it ? JSON.parse(JSON.stringify({ id: it.id, name: it.label, url: it.url, filters: it.filters || [],
                                              search_text: it.search_text, export_text: it.export_text, enabled: it.enabled }))
               : { name: "", url: "", filters: [], search_text: "SEARCH", export_text: "Excel", enabled: true };
  openModal({ title: it ? `Edit — ${it.label}` : "Add a sync item", size: "lg",
    body: `<div id="dsi-err"></div>
      <p class="hint" style="margin-top:0;margin-bottom:12px;">Any SFA page with a ${"<b>SEARCH</b>"} button and an Excel export: Chimera opens it, sets the filters, presses SEARCH,
        downloads the Excel and keeps its rows in Chimera. Read only.</p>
      <div class="grid-2">
        <label class="field">Name <input id="dsi-name" value="${esc(DS.draft.name)}" placeholder="e.g. Outlet Master"></label>
        <label class="field">SFA page address <input id="dsi-url" value="${esc(DS.draft.url)}" placeholder="https://lakmee.salespro.lk/it/…"></label>
        <label class="field">Search button text <input id="dsi-search" value="${esc(DS.draft.search_text)}" placeholder="SEARCH (empty = no search button)"></label>
        <label class="field">Export button text / tooltip <input id="dsi-export" value="${esc(DS.draft.export_text)}" placeholder="Excel"></label>
      </div>
      <div class="section-title ds-ftitle" style="margin-top:12px;">Filters <span>
        <button type="button" class="btn-outline btn-small" id="dsi-detect">&#128269; Load filters from SFA</button>
        <button type="button" class="btn-outline btn-small" id="dsi-addf">+ Add a filter</button></span></div>
      <div id="dsi-detect-area"></div>
      <table class="filter-table"><thead><tr><th style="width:34%">Label (as on the page)</th><th style="width:18%">Type</th><th>Value</th><th style="width:40px"></th></tr></thead><tbody id="dsi-filters"></tbody></table>
      <label class="ds-switch" style="margin-top:10px;"><input type="checkbox" id="dsi-on" ${DS.draft.enabled ? "checked" : ""}> Item is on (off = not synced by Sync everything / schedules)</label>`,
    footer: `<button class="btn-outline" onclick="closeModal()">Cancel</button><button class="btn-primary" id="dsi-save">Save</button>` });
  renderDsFilters();
  document.getElementById("dsi-addf").onclick = () => { dsReadBasics(); DS.draft.filters.push({ label: "", type: "dropdown", value: "", date_mode: "" }); renderDsFilters(); };
  document.getElementById("dsi-save").onclick = saveDsItem;
  document.getElementById("dsi-detect").onclick = dsDetect;
  const tb = document.getElementById("dsi-filters");
  tb.addEventListener("input", (e) => {
    const el = e.target, f = DS.draft.filters[Number(el.dataset.i)]; if (!f) return;
    if (el.dataset.k === "label") f.label = el.value;
    if (el.dataset.k === "value") f.value = f.type === "multiselect" ? el.value.split(",").map(x => x.trim()).filter(Boolean) : el.value;
  });
  tb.addEventListener("change", (e) => {
    const el = e.target, f = DS.draft.filters[Number(el.dataset.i)]; if (!f) return;
    if (el.dataset.k === "type") { f.type = el.value; f.value = f.type === "multiselect" ? [] : f.type === "toggle" ? "on" : ""; f.date_mode = f.type === "date" ? "today" : ""; renderDsFilters(); }
    if (el.dataset.k === "mode") { f.date_mode = el.value; if (f.date_mode !== "fixed") f.value = ""; renderDsFilters(); }
    if (el.dataset.k === "toggle" || el.dataset.k === "fixed" || el.dataset.k === "pick") f.value = el.value;
    if (el.dataset.k === "ms-add" && el.value) { f.value = (Array.isArray(f.value) ? f.value : []).concat([el.value]); renderDsFilters(); }
  });
  tb.addEventListener("click", (e) => {
    const rm = e.target.closest("[data-rmv]");
    if (rm) { DS.draft.filters[Number(rm.dataset.i)].value.splice(Number(rm.dataset.rmv), 1); renderDsFilters(); return; }
    const b = e.target.closest("[data-del]"); if (!b) return;
    DS.draft.filters.splice(Number(b.dataset.del), 1); renderDsFilters();
  });
}
function renderDsFilters() {
  const tb = document.getElementById("dsi-filters");
  tb.innerHTML = DS.draft.filters.map((f, i) => {
    let val;
    if (f.type === "date") val = `<select data-i="${i}" data-k="mode">${[["today", "Today"], ["yesterday", "Yesterday"], ["fixed", "A fixed date"]]
        .map(([v, l]) => `<option value="${v}" ${(f.date_mode || "today") === v ? "selected" : ""}>${l}</option>`).join("")}</select>`
        + (f.date_mode === "fixed" ? `<input type="date" data-i="${i}" data-k="fixed" value="${esc(f.value || "")}" style="margin-top:6px;">` : "");
    else if (f.type === "toggle") val = `<select data-i="${i}" data-k="toggle"><option value="on" ${f.value !== "off" ? "selected" : ""}>On</option><option value="off" ${f.value === "off" ? "selected" : ""}>Off</option></select>`;
    else if (f.type === "dropdown" && (f.options || []).length) {
      const opts = !f.value || f.options.includes(f.value) ? f.options : [f.value].concat(f.options);
      val = `<select data-i="${i}" data-k="pick"><option value="">— leave empty (Not Selected) —</option>${opts.map(o =>
        `<option ${o === f.value ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
    } else if (f.type === "multiselect" && (f.options || []).length) {
      const vals = Array.isArray(f.value) ? f.value : (f.value ? [f.value] : []);
      val = `<select data-i="${i}" data-k="ms-add"><option value="">+ add a value…</option>${f.options.filter(o => !vals.includes(o)).map(o =>
        `<option>${esc(o)}</option>`).join("")}</select><div class="ms-chips">${vals.map((v, j) =>
        `<span class="ms-chip">${esc(v)}<button type="button" data-i="${i}" data-rmv="${j}">×</button></span>`).join("")
        || '<span class="empty-note">left empty (Not Selected)</span>'}</div>`;
    }
    else val = `<input data-i="${i}" data-k="value" value="${esc(Array.isArray(f.value) ? f.value.join(", ") : f.value || "")}"
        placeholder="${f.type === "multiselect" ? "values, separated by commas" : "e.g. Active"}">`;
    return `<tr><td><input data-i="${i}" data-k="label" value="${esc(f.label)}" placeholder="e.g. Status"></td>
      <td><select data-i="${i}" data-k="type">${Object.entries(DS_TYPES).map(([v, l]) => `<option value="${v}" ${f.type === v ? "selected" : ""}>${l}</option>`).join("")}</select></td>
      <td>${val}</td><td><button type="button" class="icon-action danger" data-del="${i}">✕</button></td></tr>`;
  }).join("") || '<tr><td colspan="4" class="hint">No filters — exported with the page\'s defaults.</td></tr>';
}
function dsReadBasics() {
  DS.draft.name = document.getElementById("dsi-name").value;
  DS.draft.url = document.getElementById("dsi-url").value;
  DS.draft.search_text = document.getElementById("dsi-search").value;
  DS.draft.export_text = document.getElementById("dsi-export").value;
  DS.draft.enabled = document.getElementById("dsi-on").checked;
}
async function saveDsItem() {
  dsReadBasics();
  DS.draft.filters = DS.draft.filters.filter(f => (f.label || "").trim() || (Array.isArray(f.value) ? f.value.length : (f.value || "").trim()));
  const r = await API().save_sync_item(DS.draft);
  if (!r.ok) { document.getElementById("dsi-err").innerHTML = `<div class="problem-box">${esc(r.message)}</div>`; return; }
  closeModal(); DS.settingsDrawn = false; loadDataSync();
}

// "Load filters from SFA": the same detection as Report Downloads — logs in, opens the page, reads every filter
// (labels, types, the options in each dropdown). Read only.
async function dsDetect() {
  dsReadBasics();
  const area = document.getElementById("dsi-detect-area"), btn = document.getElementById("dsi-detect");
  if (!/^https?:\/\//.test(DS.draft.url)) { area.innerHTML = '<div class="problem-box">Paste the SFA page address first.</div>'; return; }
  area.innerHTML = `<div class="ok-box" style="background:#f6f6f7;color:#444;"><span class="spinner"></span> &nbsp;Logging in to SFA and reading the
    filters on that page… about 20–40 seconds. Nothing in SFA is changed.</div>`;
  btn.disabled = true;
  let r;
  try { r = await API().detect_profile_filters(DS.draft.url, false); } catch (err) { r = { ok: false, message: String(err) }; }
  btn.disabled = false;
  if (!r.ok) { area.innerHTML = `<div class="problem-box">${esc(r.message)}</div>`; return; }
  if (!(r.fields || []).length) { area.innerHTML = `<div class="problem-box">${esc(r.message || "No filters found on that page.")}</div>`; return; }
  const have = new Set(DS.draft.filters.map(f => (f.label || "").toLowerCase()));
  area.innerHTML = `<div class="ok-box">${esc(r.message)} Tick the filters this sync should set, then “Use these”. Their options become pick-lists.</div>
    <div class="detect-list">${r.fields.map((f, i) => `
      <label><input type="checkbox" data-di="${i}" ${have.has(f.label.toLowerCase()) ? "checked" : ""}>
        <b>${esc(f.label)}</b> <span class="chip chip-grey">${esc(f.type)}</span>
        <span class="muted">${(f.options || []).length ? esc(f.options.slice(0, 4).join(", ")) + (f.options.length > 4 ? ` … (${f.options.length})` : "")
          : (f.type === "toggle" ? (f.toggled ? "currently on" : "currently off") : "")}</span></label>`).join("")}</div>
    <div class="form-row" style="margin-top:10px;"><button type="button" class="btn-primary btn-small" id="dsi-detect-apply">Use these</button>
      <button type="button" class="btn-outline btn-small" id="dsi-detect-close">Dismiss</button>
      ${r.screenshot ? '<button type="button" class="btn-outline btn-small" id="dsi-detect-shot">View page screenshot</button>' : ""}</div>`;
  document.getElementById("dsi-detect-close").onclick = () => { area.innerHTML = ""; };
  if (r.screenshot) document.getElementById("dsi-detect-shot").onclick = () => {
    const w = document.createElement("img"); w.src = "data:image/jpeg;base64," + r.screenshot;
    w.style.cssText = "max-width:100%;border:1px solid #eee;border-radius:8px;margin-top:10px;"; area.appendChild(w); };
  document.getElementById("dsi-detect-apply").onclick = () => {
    DS.draft.filters = DS.draft.filters.filter(f => (f.label || "").trim());      // drop empty rows
    area.querySelectorAll("input[data-di]:checked").forEach(cb => {
      const f = r.fields[Number(cb.dataset.di)];
      const ex = DS.draft.filters.find(x => x.label.toLowerCase() === f.label.toLowerCase());
      if (ex) { ex.type = f.type; ex.options = f.options || []; if (f.type === "date" && !ex.date_mode) ex.date_mode = "today"; }
      else DS.draft.filters.push({ label: f.label, type: f.type, options: f.options || [],
        value: f.type === "multiselect" ? [] : (f.type === "toggle" ? (f.toggled ? "on" : "off") : ""), date_mode: f.type === "date" ? "today" : "" });
    });
    const order = r.fields.map(f => f.label.toLowerCase());
    DS.draft.filters.sort((a, b) => (order.indexOf(a.label.toLowerCase()) + 1 || 999) - (order.indexOf(b.label.toLowerCase()) + 1 || 999));
    area.innerHTML = '<div class="ok-box">Filters loaded — choose the values below, then Save.</div>';
    renderDsFilters();
  };
}

async function viewDsRows(id) {
  const r = await API().get_sync_rows(Number(id), 200);
  if (!r.ok) { openModal({ title: "Data", body: `<p>${esc(r.message)}</p>` }); return; }
  openModal({ title: `${r.name} — ${r.total} row(s)`, size: "lg",
    body: `<p class="hint">Synced ${esc((r.synced_at || "never").replace("T", " "))}${r.total > r.rows.length ? ` · first ${r.rows.length} rows shown` : ""}.</p>
      ${r.columns.length ? `<div class="ds-rows"><table class="report-table"><thead><tr>${r.columns.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead>
        <tbody>${r.rows.map(row => `<tr>${r.columns.map(c => `<td>${esc(row[c] == null ? "" : row[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
        : '<p class="hint">Nothing synced yet.</p>'}`,
    footer: `<button class="btn-primary" onclick="closeModal()">Close</button>` });
}

async function dsStart(keys) {
  const r = await API().start_data_sync(keys || null, document.getElementById("ds-show").checked);
  if (!r.ok) openModal({ title: "Couldn't start", body: `<p>${esc(r.message)}</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` });
  setTimeout(loadDataSync, 400);
}

(function wireDataSync() {
  const v = document.getElementById("view-data-sync"); if (!v) return;
  document.getElementById("ds-all").onclick = () => dsStart(null);
  document.getElementById("ds-stop").onclick = async () => { await API().stop_data_sync(); loadDataSync(); };
  document.getElementById("ds-add").onclick = () => openDsItem(null);
  ["ds-before", "ds-fresh", "ds-fail"].forEach(id => document.getElementById(id).addEventListener("input", dsBeforeNote));
  document.getElementById("ds-fail").addEventListener("change", dsBeforeNote);
  document.getElementById("ds-before-items").addEventListener("change", dsBeforeNote);
  document.getElementById("ds-save").onclick = async () => {
    const r = await API().save_sync_settings({ before: document.getElementById("ds-before").checked,
      items: [...document.querySelectorAll(".ds-bi:checked")].map(c => c.value),
      fresh_min: document.getElementById("ds-fresh").value, fail_action: document.getElementById("ds-fail").value });
    document.getElementById("ds-save-result").innerHTML = r.ok ? '<p class="hint">Saved — used from the next scheduled report.</p>'
      : `<p class="error">${esc(r.message)}</p>`;
  };
  v.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.dsSync) dsStart([b.dataset.dsSync]);
    if (b.dataset.dsView) viewDsRows(b.dataset.dsView);
    if (b.dataset.dsEdit) openDsItem(DS.data.items.find(i => String(i.id) === b.dataset.dsEdit));
    if (b.dataset.dsDel) {
      const it = DS.data.items.find(i => String(i.id) === b.dataset.dsDel);
      openModal({ title: "Delete this sync item?", body: `<p><b>${esc(it.label)}</b> and the rows it synced will be removed from Chimera. SFA isn't touched.</p>`,
        footer: `<button class="btn-outline" onclick="closeModal()">Cancel</button><button class="btn-primary" id="dsd-yes">Delete</button>` });
      document.getElementById("dsd-yes").onclick = async () => { await API().delete_sync_item(it.id); closeModal(); DS.settingsDrawn = false; loadDataSync(); };
    }
    if (b.dataset.dsLog) {
      const r = await API().get_sync_run_log(Number(b.dataset.dsLog));
      openModal({ title: "Data Sync — details", size: "lg", body: `<pre class="log-box am-detail-log">${esc(r.text)}</pre>`,
        footer: `<button class="btn-outline" id="dsl-copy">Copy</button><button class="btn-primary" onclick="closeModal()">Close</button>` });
      document.getElementById("dsl-copy").onclick = (ev) => copyText(r.text, ev.target);
    }
  });
})();

window.onDataSyncView = (on) => {
  DS.visible = on;
  if (on) { DS.settingsDrawn = false; loadDataSync(); } else clearTimeout(DS.timer);
};
window.loadDataSync = loadDataSync;
