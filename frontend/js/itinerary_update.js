// itinerary_update.js — Itinerary Update screen: Route wise Target Planner sheets -> next month's SR itineraries in SFA.
// Add sheets (photo / scan / PDF read by the Claude API, or the Excel template), check and approve each one, then
// enter the approved ones in SFA (month template once, each rep's itinerary, approval). Dry run until switched off.
// Relies on esc / openModal / closeModal / copyText (automation.js) and dsChip-style chips (theme.css).

const IU = { data: null, timer: null, visible: false, tm: null, tmDays: null, review: null };
const IU_STATE = { review: ["chip-warn", "Check & approve"], approved: ["chip-grey", "Approved — waiting"],
                   running: ["chip-warn", "Entering in SFA…"], saved: ["chip-ok", "In SFA"], dry_run: ["chip-grey", "Dry run done"],
                   exists: ["chip-warn", "Already in SFA"], failed: ["chip-missing", "Failed"], discarded: ["chip-grey", "Discarded"] };
const IU_RUN = { done: ["chip-ok", "Done"], partial: ["chip-warn", "Partly"], failed: ["chip-missing", "Failed"],
                 cancelled: ["chip-grey", "Stopped"], running: ["chip-warn", "Running…"], nothing: ["chip-grey", "Nothing to do"],
                 busy: ["chip-warn", "Busy"], interrupted: ["chip-missing", "Interrupted"] };
const IU_TYPES = ["WD", "H", "PD"];
const iuChip = (map, st) => { const c = map[st] || ["chip-grey", st || "—"]; return `<span class="chip ${c[0]}">${esc(c[1])}</span>`; };
const IU_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

async function loadItineraryUpdate() {
  let r;
  try { r = await API().get_itinerary_update(); } catch (e) { return; }
  if (!r || !r.ok) return;
  IU.data = r;
  renderIuBanner(); renderIuPlans(); renderIuLive(); renderIuRuns();
  if (!IU.settingsDrawn) { renderIuSettings(); IU.settingsDrawn = true; }
  if (!IU.tm) { IU.tm = r.next_month; renderIuMonthPicker(); loadIuTemplate(); }
  const active = !!(r.live && r.live.active);
  document.getElementById("iu-stop").style.display = active ? "" : "none";
  document.getElementById("iu-run").disabled = active;
  const n = r.plans.filter(p => p.status === "review").length;
  const b = document.getElementById("nav-iu-badge");
  if (b) { b.style.display = n ? "" : "none"; b.textContent = n; }
  clearTimeout(IU.timer);
  if (IU.visible) IU.timer = setTimeout(loadItineraryUpdate, active ? 1500 : 10000);
}

function renderIuBanner() {
  const d = IU.data, el = document.getElementById("iu-banner"), out = [];
  const rname = d.settings.reader === "gemini" ? "Gemini" : "Claude";
  if (!d.key.set) out.push(`<div class="problem-box">Add your <b>${rname} API key</b> in Settings below — it reads handwritten and scanned
    planner sheets. (Excel planners made from Chimera's template don't need it.)</div>`);
  if (!d.routes.routes) out.push(`<div class="problem-box">Chimera has no SFA route list yet, so sheets can't be matched to routes.
    Run <b>Data Sync › Routes</b> first. <button class="link-btn" data-goto-ds="1">Open Data Sync</button></div>`);
  if (d.settings.dry_run) out.push(`<div class="banner-info" style="margin-bottom:12px;"><b>Dry run is on</b> — Chimera fills everything in SFA but
    doesn't press SAVE. Try it on the test distributor first, then switch it off in Settings below.</div>`);
  el.innerHTML = out.join("");
  document.getElementById("iu-routes").textContent = d.routes.routes
    ? `${d.routes.routes} active routes in ${d.routes.territories} territories · synced ${String(d.routes.synced_at || "").replace("T", " ").slice(0, 16)}` : "";
}

function renderIuPlans() {
  const ps = IU.data.plans, live = IU.data.live || {};
  document.getElementById("iu-plans").innerHTML = ps.map(p => {
    const s = p.summary || {}, w = (p.warnings || []).length;
    const who = [p.territory || `<span class="error">${esc(p.written_territory || "territory?")}</span>`, p.rep, p.distributor].filter(Boolean);
    return `<tr>
      <td><b>${esc(p.file_name)}</b>${p.page > 1 ? ` <span class="hint">sheet ${p.page}</span>` : ""}
        <div class="hint">${esc((p.received_at || "").replace("T", " ").slice(0, 16))} · ${p.reader === "claude" ? "read by Claude" : p.reader === "gemini" ? "read by Gemini" : "Excel"}</div></td>
      <td>${esc(p.month_name)} ${p.year || ""}</td>
      <td>${who.map(x => typeof x === "string" && !x.startsWith("<") ? esc(x) : x).join("<br>")}</td>
      <td>${s.routes || 0} routes · ${s.holidays || 0} H · ${s.poya || 0} PD${s.check ? `<div class="hint ds-err">${s.check} to check</div>` : ""}${w ? `<div class="hint ds-err">${w} note(s)</div>` : ""}</td>
      <td>${iuChip(IU_STATE, p.status)}${p.message ? `<div class="hint" style="max-width:300px;">${esc(p.message.slice(0, 220))}</div>` : ""}</td>
      <td class="ds-acts"><button class="btn-outline btn-small" data-iu-open="${p.id}">${p.status === "review" ? "Check" : "Open"}</button>
        ${p.status === "approved" ? `<button class="btn-primary btn-small" data-iu-runone="${p.id}" ${live.active ? "disabled" : ""}>Enter in SFA</button>` : ""}
        ${p.status !== "running" ? `<button class="link-btn danger" data-iu-del="${p.id}">Discard</button>` : ""}</td></tr>`;
  }).join("") || '<tr><td colspan="6" class="hint">No planner sheets yet — press “+ Add planner sheets”.</td></tr>';
}

function renderIuLive() {
  const s = IU.data.live || {}, el = document.getElementById("iu-live");
  if (!s.active && !s.result) { el.innerHTML = ""; return; }
  const lanes = s.lanes || [], labels = IU.data.step_labels || {};
  const fin = lanes.filter(l => ["done", "failed", "skipped", "cancelled"].includes(l.status)).length;
  const icon = (st) => st === "done" ? "✓" : st === "failed" ? "!" : st === "skipped" ? "–" : "";
  el.innerHTML = `<div class="card ds-live">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <div><b>${s.active ? "Entering planner sheets in SFA…" : "Last run"}</b>${s.dry_run ? ' <span class="chip chip-grey">dry run</span>' : ""}
        <span class="hint">· ${esc(s.trigger || "")} · ${esc((s.started_at || "").replace("T", " "))}</span></div>
      <div>${s.result ? iuChip(IU_RUN, s.result.status) : ""}</div></div>
    <div class="progress"><div style="width:${s.active ? Math.min(99, Math.round(100 * fin / (lanes.length || 1))) : 100}%"></div></div>
    ${s.result && s.result.message ? `<div class="${s.result.ok ? "ok-box" : "problem-box"}">${esc(s.result.message)}</div>` : ""}
    <div class="lanes">${lanes.map(l => { const st = Object.keys(l.steps || {});
      return `<div class="lane ${l.status === "failed" ? "failed" : l.status === "done" ? "done" : ""}">
        <div><div class="lane-name">${esc(l.name)}</div><div class="lane-msg">${esc(l.message || "")}</div></div>
        <div class="stepper">${st.map(x => `<div class="st ${l.steps[x]}"><span class="dot">${icon(l.steps[x])}</span>${esc(labels[x] || x)}</div>`).join("")}</div>
        <div class="lane-meta">${iuChip(IU_RUN, l.status === "queued" ? "" : l.status)}<div>${l.elapsed ? l.elapsed + "s" : ""}</div></div></div>`; }).join("")}</div>
    <details ${s.active ? "open" : ""}><summary class="hint">Log</summary>
      <div class="log-box">${(s.log || []).slice(-150).map(x => `<div class="lv-${x.level}">${esc(x.t)} ${x.lane ? `<span class="who">[${esc(x.lane)}]</span> ` : ""}${esc(x.msg)}</div>`).join("")}</div></details>
  </div>`;
}

function renderIuRuns() {
  const rs = IU.data.runs || [];
  document.getElementById("iu-runs").innerHTML = rs.map(r => `<tr>
      <td>${esc((r.started_at || "").replace("T", " ").slice(0, 16))}</td><td>${esc(r.trigger)}${r.dry_run ? ' <span class="chip chip-grey">dry run</span>' : ""}</td>
      <td>${iuChip(IU_RUN, r.status)}<div class="hint">${esc((r.message || "").slice(0, 200))}</div></td>
      <td><button class="link-btn" data-iu-log="${r.id}">Details</button></td></tr>`).join("")
    || '<tr><td colspan="4" class="hint">Nothing entered in SFA yet.</td></tr>';
}

function renderIuSettings() {
  const s = IU.data.settings, k = IU.data.key;
  document.getElementById("iu-dry").checked = !!s.dry_run;
  document.getElementById("iu-approve").checked = !!s.approve;
  document.getElementById("iu-model").value = s.model || "";
  ["template_url", "template_create_url", "create_url", "approval_url"].forEach(x => { document.getElementById("iu-" + x).value = s[x] || ""; });
  const ks = IU.data.keys || {};
  const kc = ks.claude || {}, kg = ks.gemini || {};
  document.getElementById("iu-key").value = "";
  document.getElementById("iu-key").placeholder = kc.set ? `Saved (…${kc.ends}) — paste a new key to replace it` : "sk-ant-…";
  document.getElementById("iu-gkey").value = "";
  document.getElementById("iu-gkey").placeholder = kg.set ? `Saved (…${kg.ends}) — paste a new key to replace it` : "AIza…";
  document.getElementById("iu-gmodel").value = s.gemini_model || "";
  document.querySelectorAll("input[name=iu-reader]").forEach(r => { r.checked = r.value === (s.reader || "claude"); });
  iuReaderRows();
}

function iuReaderRows() {
  const r = (document.querySelector("input[name=iu-reader]:checked") || {}).value || "claude";
  document.getElementById("iu-claude-row").style.opacity = r === "claude" ? "1" : ".55";
  document.getElementById("iu-gemini-row").style.opacity = r === "gemini" ? "1" : ".55";
}

// ---- Month template ----
function renderIuMonthPicker() {
  const sel = document.getElementById("iu-tm"), now = new Date(), opts = [];
  for (let i = -1; i < 4; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() + i, 1);
    opts.push([d.getFullYear(), d.getMonth() + 1]);
  }
  sel.innerHTML = opts.map(([y, m]) => `<option value="${y}-${m}" ${y === IU.tm.year && m === IU.tm.month ? "selected" : ""}>${IU_MONTHS[m - 1]} ${y}</option>`).join("");
}

async function loadIuTemplate() {
  const r = await API().get_month_template(IU.tm.year, IU.tm.month);
  if (!r.ok) return;
  IU.tmDays = Object.fromEntries(Object.entries(r.template.days).map(([k, v]) => [Number(k), v]));
  IU.tmInfo = r.template;
  renderIuCalendar();
}

function renderIuCalendar() {
  const { year, month } = IU.tm, first = new Date(year, month - 1, 1).getDay(), n = new Date(year, month, 0).getDate();
  const info = IU.tmInfo || {};
  const state = { exists: "Already in SFA — Chimera leaves it as it is", created: "Created in SFA by Chimera", dry_run: "Dry run — filled in, not saved" }[info.sfa_state]
    || "Not checked in SFA yet — the next run checks it and creates it if it's missing";
  let cells = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map(d => `<div class="iu-cal-h">${d}</div>`).join("");
  for (let i = 0; i < first; i++) cells += "<div></div>";
  for (let d = 1; d <= n; d++) {
    const t = IU.tmDays[d] || "WD";
    cells += `<button class="iu-cal-d t-${t}" data-iu-day="${d}"><b>${d}</b><span>${esc(IU.data.type_names[t] || t)}</span></button>`;
  }
  document.getElementById("iu-cal").innerHTML = `<p class="hint" style="margin:0 0 8px;">${esc(state)}${info.saved ? "" : " · proposed by Chimera (Sundays holiday, poya / holidays from the month's sheets) — not saved yet"}</p>
    <div class="iu-cal">${cells}</div>`;
}

// ---- Review one sheet ----
async function openIuPlan(id) {
  const r = await API().get_planner(id);
  if (!r.ok) { openModal({ title: "Planner sheet", body: `<p>${esc(r.message)}</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` }); return; }
  IU.review = r;
  drawIuReview();
}

function iuRouteOptions(routes, code) {
  return `<option value="">— no route —</option>` + routes.map(x => `<option value="${esc(x.code)}" ${x.code === code ? "selected" : ""}>${esc(x.name)} (${esc(x.code)})</option>`).join("");
}

function drawIuReview() {
  const { plan: p, routes, territories, image, problems } = IU.review;
  const locked = ["running"].includes(p.status);
  const ws = (p.warnings || []).map(w => `<li>${esc(w)}</li>`).join("");
  const days = p.days.map(d => `<tr class="${d.check_msg ? "iu-check" : ""} ${d.weekday === "Sunday" ? "iu-sun" : ""}" data-day="${d.day}">
      <td><b>${d.day}</b> <span class="hint">${esc(d.weekday.slice(0, 3))}</span></td>
      <td><select class="iu-type" ${locked ? "disabled" : ""}>${IU_TYPES.map(t => `<option value="${t}" ${t === d.day_type ? "selected" : ""}>${t}</option>`).join("")}</select></td>
      <td class="iu-written">${esc(d.written || d.note || "")}${d.code ? ` <span class="hint">${esc(d.code)}</span>` : ""}</td>
      <td><select class="iu-route" ${locked || d.day_type !== "WD" ? "disabled" : ""}>${iuRouteOptions(routes, d.route_code)}</select>
        ${d.check_msg ? `<div class="hint ds-err">${esc(d.check_msg)}</div>` : ""}</td>
      <td class="hint">${esc(d.target || "")}</td></tr>`).join("");
  openModal({ title: `Planner sheet — ${p.month_name} ${p.year} · ${p.territory || p.written_territory || "?"}`, size: "xl", body: `
    <div class="iu-review">
      <div class="iu-img">${image ? `<img src="${image}" alt="the sheet" id="iu-img">` : `<p class="hint">${p.reader === "excel" ? "Read from Excel." : "No picture (PDF)."} ${esc(p.file_name)}</p>`}</div>
      <div class="iu-form">
        ${p.status !== "review" ? `<div class="banner-info" style="margin-bottom:10px;">${iuChip(IU_STATE, p.status)} ${esc(p.message || "")}</div>` : ""}
        ${ws ? `<div class="problem-box"><b>While reading:</b><ul style="margin:4px 0 0 18px;">${ws}</ul></div>` : ""}
        <div class="form-row iu-head">
          <label>Territory (SFA)<input list="iu-terrs" id="iur-territory" value="${esc(p.territory)}" ${locked ? "disabled" : ""}>
            <datalist id="iu-terrs">${territories.map(t => `<option value="${esc(t)}">`).join("")}</datalist>
            <span class="hint">On the sheet: ${esc(p.written_territory || "—")}</span></label>
          <label>Distributor (as in SFA)<input id="iur-distributor" value="${esc(p.distributor)}" ${locked ? "disabled" : ""}>
            <span class="hint">On the sheet: ${esc(p.written_distributor || "—")}</span></label>
          <label>Sales Rep (as in SFA)<input id="iur-rep" value="${esc(p.rep)}" placeholder="blank = the only rep SFA offers" ${locked ? "disabled" : ""}>
            <span class="hint">On the sheet: ${esc(p.written_rep || "—")}</span></label>
          <label>Month<select id="iur-month" ${locked ? "disabled" : ""}>${IU_MONTHS.map((m, i) => `<option value="${i + 1}" ${i + 1 === p.month ? "selected" : ""}>${m}</option>`).join("")}</select></label>
          <label>Year<input type="number" id="iur-year" value="${p.year}" min="2024" max="2100" ${locked ? "disabled" : ""}></label>
        </div>
        <p class="hint" style="margin:4px 0 8px;">WD = working day (pick its route) · H = holiday · PD = poya day. Rows in yellow need a look —
          handwriting that sits over a line can end up one row off. ${routes.length ? `${routes.length} active SFA routes for this territory.` : "<b>No SFA routes for this territory</b> — check the territory, or run Data Sync › Routes."}</p>
        <div class="iu-days"><table class="report-table am-table"><thead><tr><th>Day</th><th>Type</th><th>On the sheet</th><th>SFA route</th><th>Target</th></tr></thead>
          <tbody id="iur-days">${days}</tbody></table></div>
        <div id="iur-msg">${problems.length ? `<div class="problem-box">${problems.map(esc).join("<br>")}</div>` : ""}</div>
      </div></div>`,
    footer: locked ? `<button class="btn-primary" onclick="closeModal()">Close</button>` :
      `<button class="btn-outline" onclick="closeModal()">Close</button><button class="btn-outline" id="iur-save">Save changes</button>
       <button class="btn-primary" id="iur-approve">Save &amp; approve</button>` });
  if (locked) return;
  const body = document.getElementById("iur-days");
  body.addEventListener("change", (e) => {
    const tr = e.target.closest("tr"); if (!tr) return;
    tr.dataset.changed = "1";
    if (e.target.classList.contains("iu-type")) tr.querySelector(".iu-route").disabled = e.target.value !== "WD";
  });
  document.getElementById("iur-territory").addEventListener("change", async (e) => {
    const r = await API().planner_routes(e.target.value);
    IU.review.routes = r.routes;
    document.querySelectorAll("#iur-days .iu-route").forEach(s => { const v = s.value; s.innerHTML = iuRouteOptions(r.routes, v); });
    if (r.people.distributor && !document.getElementById("iur-distributor").value) document.getElementById("iur-distributor").value = r.people.distributor;
    if (r.people.rep && !document.getElementById("iur-rep").value) document.getElementById("iur-rep").value = r.people.rep;
  });
  const img = document.getElementById("iu-img");
  if (img) img.onclick = () => img.classList.toggle("zoom");
  const collect = () => ({
    territory: document.getElementById("iur-territory").value.trim(), distributor: document.getElementById("iur-distributor").value.trim(),
    rep: document.getElementById("iur-rep").value.trim(), month: Number(document.getElementById("iur-month").value),
    year: Number(document.getElementById("iur-year").value),
    days: [...body.querySelectorAll("tr")].map(tr => ({ day: Number(tr.dataset.day), day_type: tr.querySelector(".iu-type").value,
      route_code: tr.querySelector(".iu-route").value, changed: tr.dataset.changed === "1" })) });
  const save = async (approve) => {
    const r = await API().save_planner(p.id, collect());
    if (!r.ok) { document.getElementById("iur-msg").innerHTML = `<div class="problem-box">${esc(r.message)}</div>`; return; }
    if (approve) {
      const a = await API().approve_planner(p.id);
      if (!a.ok) { IU.review.plan = r.plan; IU.review.problems = r.problems; drawIuReview();
        document.getElementById("iur-msg").innerHTML = `<div class="problem-box">${esc(a.message)}</div>`; return; }
      closeModal(); loadItineraryUpdate(); return;
    }
    IU.review.plan = r.plan; IU.review.problems = r.problems;
    const rr = await API().planner_routes(r.plan.territory); IU.review.routes = rr.routes;
    drawIuReview();
    document.getElementById("iur-msg").insertAdjacentHTML("afterbegin", '<div class="ok-box">Saved.</div>');
    loadItineraryUpdate();
  };
  document.getElementById("iur-save").onclick = () => save(false);
  document.getElementById("iur-approve").onclick = () => save(true);
}

// ---- Actions ----
async function iuAdd() {
  const btn = document.getElementById("iu-add");
  btn.disabled = true; const t = btn.innerHTML; btn.innerHTML = "Reading the sheets…";
  let r;
  try { r = await API().add_planner_files(); } finally { btn.disabled = false; btn.innerHTML = t; }
  if (!r.results) { if (r.message && r.message !== "No file selected.") openModal({ title: "Add planner sheets", body: `<p>${esc(r.message)}</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` }); return; }
  await loadItineraryUpdate();
  const ids = r.results.flatMap(x => x.ok ? x.plan_ids : []);
  if (r.results.length === 1 && ids.length === 1) { openIuPlan(ids[0]); return; }
  openModal({ title: "Planner sheets", body: `<ul class="iu-results">${r.results.map(x => `<li>${x.ok ? "✓" : "✗"} <b>${esc(x.file)}</b> — ${esc(x.message)}</li>`).join("")}</ul>
    <p class="hint">Check each sheet (Check in the list), then approve it.</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` });
}

async function iuStart(ids) {
  const dry = IU.data.settings.dry_run;
  const n = ids ? ids.length : IU.data.plans.filter(p => p.status === "approved").length;
  openModal({ title: dry ? "Dry run in SFA" : "Enter in SFA", body: `<p>${n} approved sheet(s) go to SFA now:
      the month template is checked (and made if it's missing), then each rep's itinerary is filled in${dry ? " — <b>dry run: nothing is saved</b>." :
      " and <b>saved</b>" + (IU.data.settings.approve ? ", then approved in Itinerary Approval." : ".")}</p>
      <p class="hint">If SFA already has a rep's itinerary for that month, Chimera doesn't add a second one — it tells you which days differ.</p>`,
    footer: `<button class="btn-outline" onclick="closeModal()">Cancel</button><button class="btn-primary" id="iu-go">${dry ? "Start the dry run" : "Enter in SFA"}</button>` });
  document.getElementById("iu-go").onclick = async () => {
    closeModal();
    const r = await API().start_itinerary_update(ids || null, document.getElementById("iu-show").checked);
    if (!r.ok) openModal({ title: "Couldn't start", body: `<p>${esc(r.message)}</p>`, footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` });
    setTimeout(loadItineraryUpdate, 400);
  };
}

(function wireItineraryUpdate() {
  const v = document.getElementById("view-itinerary-update"); if (!v) return;
  document.getElementById("iu-add").onclick = iuAdd;
  document.getElementById("iu-run").onclick = () => iuStart(null);
  document.getElementById("iu-stop").onclick = async () => { await API().stop_itinerary_update(); loadItineraryUpdate(); };
  document.getElementById("iu-tm").onchange = (e) => { const [y, m] = e.target.value.split("-").map(Number); IU.tm = { year: y, month: m }; loadIuTemplate(); };
  document.getElementById("iu-cal").addEventListener("click", (e) => {
    const b = e.target.closest("[data-iu-day]"); if (!b) return;
    const d = Number(b.dataset.iuDay), t = IU.tmDays[d] || "WD";
    IU.tmDays[d] = IU_TYPES[(IU_TYPES.indexOf(t) + 1) % IU_TYPES.length];
    renderIuCalendar();
  });
  document.getElementById("iu-tsave").onclick = async () => {
    const r = await API().save_month_template(IU.tm.year, IU.tm.month, IU.tmDays);
    document.getElementById("iu-tmsg").innerHTML = r.ok ? '<p class="hint">Saved — used when SFA has no template for this month yet.</p>' : `<p class="error">${esc(r.message)}</p>`;
    loadIuTemplate();
  };
  document.getElementById("iu-template").onclick = async () => {
    const r = await API().save_planner_template(IU.tm.year, IU.tm.month, "");
    if (r.ok) document.getElementById("iu-smsg").innerHTML = `<p class="hint">${esc(r.message)}</p>`;
  };
  document.querySelectorAll("input[name=iu-reader]").forEach(r => r.addEventListener("change", iuReaderRows));
  document.getElementById("iu-ssave").onclick = async () => {
    const vals = { dry_run: document.getElementById("iu-dry").checked, approve: document.getElementById("iu-approve").checked,
                   model: document.getElementById("iu-model").value, gemini_model: document.getElementById("iu-gmodel").value,
                   reader: (document.querySelector("input[name=iu-reader]:checked") || {}).value || "claude" };
    ["template_url", "template_create_url", "create_url", "approval_url"].forEach(x => { vals[x] = document.getElementById("iu-" + x).value; });
    const r = await API().save_itinerary_settings(vals);
    let msg = r.ok ? "Saved." : r.message;
    for (const [id, prov] of [["iu-key", "claude"], ["iu-gkey", "gemini"]]) {
      const key = document.getElementById(id).value.trim();
      if (r.ok && key) { const k = await API().save_claude_key(key, prov); msg = k.ok ? "Saved — API key stored on this PC only." : k.message; if (!k.ok) break; }
    }
    document.getElementById("iu-smsg").innerHTML = `<p class="${r.ok ? "hint" : "error"}">${esc(msg)}</p>`;
    IU.settingsDrawn = false; loadItineraryUpdate();
  };
  v.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.gotoDs) switchView("data-sync");
    if (b.dataset.iuOpen) openIuPlan(Number(b.dataset.iuOpen));
    if (b.dataset.iuRunone) iuStart([Number(b.dataset.iuRunone)]);
    if (b.dataset.iuDel) {
      const p = IU.data.plans.find(x => String(x.id) === b.dataset.iuDel);
      openModal({ title: "Discard this sheet?", body: `<p><b>${esc(p.file_name)}</b> (${esc(p.territory || p.written_territory)}, ${esc(p.month_name)} ${p.year}) is removed from the list.
          Nothing in SFA is changed.</p>`, footer: `<button class="btn-outline" onclick="closeModal()">Cancel</button><button class="btn-primary" id="iud-yes">Discard</button>` });
      document.getElementById("iud-yes").onclick = async () => { await API().discard_planner(p.id); closeModal(); loadItineraryUpdate(); };
    }
    if (b.dataset.iuLog) {
      const r = await API().get_itinerary_run_log(Number(b.dataset.iuLog));
      openModal({ title: "Itinerary Update — details", size: "lg", body: `<pre class="log-box am-detail-log">${esc(r.text)}</pre>`,
        footer: `<button class="btn-outline" id="iul-copy">Copy</button><button class="btn-primary" onclick="closeModal()">Close</button>` });
      document.getElementById("iul-copy").onclick = (ev) => copyText(r.text, ev.target);
    }
  });
})();

window.onItineraryUpdateView = (on) => {
  IU.visible = on;
  if (on) { IU.settingsDrawn = false; loadItineraryUpdate(); } else clearTimeout(IU.timer);
};
window.loadItineraryUpdate = loadItineraryUpdate;
