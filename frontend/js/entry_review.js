// entry_review.js — "Review SFA entries before building" (Settings › Report Rules).
// A tick box in front of every downloaded entry; untick system faults (test bills, zero amounts, a wrong huge
// amount…) and they're left out of that day's reports. Nothing is deleted; what you leave out is remembered for
// the rest of the day. Used by Daily Reports › Generate and by automatic runs (the Live run window).
const ER = { data: null, tab: null, req: null, onDone: null };

async function openEntryReview(day, kinds, { requestId = null, onDone = null } = {}) {
  ER.req = requestId; ER.onDone = onDone;
  openModal({ title: `Review entries — ${day}`, size: "xl", body: `<div id="er-body"><span class="spinner"></span> Loading the entries…</div>`,
    footer: `<div class="grow er-sum" id="er-sum"></div>
      <button class="btn-outline" id="er-cancel">${requestId ? "Later" : "Cancel"}</button>
      <button class="btn-outline" id="er-all">Use all entries</button>
      <button class="btn-primary" id="er-go">Build reports</button>` });
  document.getElementById("er-cancel").onclick = () => closeModal();
  document.getElementById("er-all").onclick = () => { erAll(true); erSubmit(); };
  document.getElementById("er-go").onclick = () => erSubmit();
  try { ER.data = await API().get_entry_review(day, kinds); }
  catch (e) { document.getElementById("er-body").innerHTML = `<p class="error">${esc(String(e))}</p>`; return; }
  ER.tab = (ER.data.tabs.find(t => t.rows.some(r => r.why)) || ER.data.tabs[0] || {}).dataset;
  erDraw();
}
window.openEntryReview = openEntryReview;

function erRows() { return ER.data.tabs.flatMap(t => t.rows); }
function erAll(v) { erRows().forEach(r => { r.on = v; }); }
function erCascade(row) {            // an invoice / order and its SKU lines go together
  if (row.kind !== "bill") return;
  if (row.note && !row.pair) return;  // a whole return whose return note couldn't be matched: SKU lines stay
  // a whole return: its sale lines AND its return note's lines go with it, so the value can't go negative
  erRows().forEach(r => { if (r.kind === "sku" && (r.no === row.no || (row.pair && r.no === row.pair))) r.on = row.on; });
}

function erDraw() {
  const el = document.getElementById("er-body"); if (!el || !ER.data) return;
  const tabs = ER.data.tabs;
  if (!tabs.length || !erRows().length) { el.innerHTML = `<p class="hint">No downloaded entries for ${esc(ER.data.day)} yet.</p>`; erImpact(); return; }
  const t = tabs.find(x => x.dataset === ER.tab) || tabs[0];
  const q = (ER.q || "").toLowerCase(), terr = ER.terr || "";
  const terrs = [...new Set(erRows().map(r => r.territory).filter(Boolean))].sort();
  const rows = t.rows.map((r, i) => ({ r, i })).filter(({ r }) => (!q || [r.no, r.territory, r.rep, r.outlet, r.product].join(" ").toLowerCase().includes(q))
    && (!terr || r.territory === terr) && (!ER.onlySus || r.why) && (!ER.onlyOut || !r.on));
  const sku = t.dataset.startsWith("sku"), unp = t.dataset === "unproductive";
  const money = (n) => "Rs " + Math.round(n).toLocaleString();
  el.innerHTML = `
    <div class="er-steps"><b>✓ Downloaded</b> › <b>✓ Checked</b> › <span class="now">● Review entries</span> › Build ${ER.data.kinds.map(k => ({ early: "Early Bills", sku: "SKU", pivot: "Pivot", hourly: "Hourly" })[k] || k).join(" · ")}</div>
    <div class="er-tabs">${tabs.map(x => { const s = x.rows.filter(r => r.why).length, o = x.rows.filter(r => !r.on).length;
      return `<div class="er-tab ${x.dataset === t.dataset ? "on" : ""}" data-tab="${x.dataset}">${esc(x.label)} <span class="n">${x.rows.length}</span>${s ? `<span class="flag">⚠ ${s}</span>` : ""}${o ? ` <span class="n">· ${o} out</span>` : ""}</div>`; }).join("")}</div>
    <div class="er-tools"><input id="er-q" placeholder="Search bill no, outlet, rep…" value="${esc(ER.q || "")}">
      <select id="er-terr"><option value="">All territories</option>${terrs.map(x => `<option ${x === terr ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
      <span class="chip2 ${ER.onlySus ? "on" : ""}" id="er-sus">⚠ Only unusual</span><span class="chip2 ${ER.onlyOut ? "on" : ""}" id="er-out">Only left out</span>
      <span style="flex:1"></span><span class="chip2" id="er-tickall">Tick all</span><span class="chip2" id="er-untick">Untick unusual</span></div>
    <div class="er-table"><table><thead><tr><th style="width:34px"><input type="checkbox" id="er-head" ${rows.every(({ r }) => r.on) ? "checked" : ""}></th>
      <th>${unp ? "VISIT NO" : "BILL NO"}</th><th>TERRITORY</th><th>REP</th><th>OUTLET</th>${sku ? "<th>PRODUCT</th><th class='num'>UNITS</th>" : unp ? "<th>TIME</th><th>REASON</th>" : "<th>TIME</th>"}
      ${unp ? "" : "<th class='num'>AMOUNT</th>"}<th>CHIMERA NOTICED</th></tr></thead><tbody>${rows.length ? rows.map(({ r, i }) => `
      <tr class="${r.on ? "" : "out"} ${r.why ? "sus" : ""}"><td><input type="checkbox" data-i="${i}" ${r.on ? "checked" : ""}></td><td>${esc(r.no)}</td><td>${esc(r.territory)}</td><td>${esc(r.rep)}</td><td>${esc(r.outlet)}</td>
      ${sku ? `<td>${esc(r.product)}</td><td class="num">${r.units}</td>` : unp ? `<td>${esc(r.time)}</td><td>${esc(r.reason)}</td>` : `<td>${esc(r.time)}</td>`}
      ${unp ? "" : `<td class="num">${money(r.amount)}</td>`}<td class="why">${r.why ? "⚠ " + esc(r.why) : ""}${r.earlier && !r.on ? `<span class="er-earlier">Left out earlier today</span>` : ""}${r.note ? `<div class="er-note">ℹ ${esc(r.note)}</div>` : ""}</td></tr>`).join("")
      : `<tr><td colspan="9" class="hint" style="padding:14px;">Nothing matches.</td></tr>`}</tbody></table></div>
    <p class="hint" style="margin:8px 0 0;">Leaving out an invoice or order also leaves out its SKU lines (same bill no), so all reports agree.
      Nothing is deleted — SFA and Chimera's data stay as they are; it's only kept out of this day's reports, and it stays out for the rest of the day (tick it back any time).</p>
    <div class="er-impact" id="er-impact"></div>`;
  el.querySelectorAll(".er-tab").forEach(x => x.onclick = () => { ER.tab = x.dataset.tab; erDraw(); });
  el.querySelector("#er-q").oninput = (e) => { ER.q = e.target.value; const p = e.target.selectionStart; erDraw(); const n = document.getElementById("er-q"); n.focus(); n.setSelectionRange(p, p); };
  el.querySelector("#er-terr").onchange = (e) => { ER.terr = e.target.value; erDraw(); };
  el.querySelector("#er-sus").onclick = () => { ER.onlySus = !ER.onlySus; erDraw(); };
  el.querySelector("#er-out").onclick = () => { ER.onlyOut = !ER.onlyOut; erDraw(); };
  el.querySelector("#er-tickall").onclick = () => { erAll(true); erDraw(); };
  el.querySelector("#er-untick").onclick = () => { erRows().forEach(r => { if (r.why && r.kind !== "sku") { r.on = false; erCascade(r); } else if (r.why) r.on = false; }); erDraw(); };
  el.querySelector("#er-head").onchange = (e) => { rows.forEach(({ r }) => { r.on = e.target.checked; erCascade(r); }); erDraw(); };
  el.querySelectorAll("tbody input[data-i]").forEach(c => c.onchange = () => { const r = t.rows[Number(c.dataset.i)]; r.on = c.checked; erCascade(r); erDraw(); });
  erImpact();
}

function erImpact() {
  const all = erRows(), money = (n) => "Rs " + Math.round(n).toLocaleString();
  const bills = all.filter(r => r.kind === "bill"), skus = all.filter(r => r.kind === "sku"), unps = all.filter(r => r.kind === "unp");
  const sum = (a) => a.reduce((s, r) => s + (r.amount || 0), 0);
  const bOn = bills.filter(r => r.on), sOn = skus.filter(r => r.on), uOn = unps.filter(r => r.on);
  const out = all.filter(r => !r.on).length;
  const box = document.getElementById("er-impact");
  if (box) box.innerHTML = [
    bills.length ? `<div class="er-imp"><b>BILLS (Early Bills · Pivot · Hourly)</b>${bOn.length} of ${bills.length} · ${money(sum(bOn))}${bOn.length < bills.length ? ` <span class="d">(${money(sum(bOn) - sum(bills))})</span>` : ""}</div>` : "",
    skus.length ? `<div class="er-imp"><b>SKU REPORT</b>${sOn.length} of ${skus.length} lines · ${money(sum(sOn))}${sOn.length < skus.length ? ` <span class="d">(${money(sum(sOn) - sum(skus))})</span>` : ""}</div>` : "",
    unps.length ? `<div class="er-imp"><b>UNPRODUCTIVE VISITS (Hourly)</b>${uOn.length} of ${unps.length}</div>` : ""].join("");
  const s = document.getElementById("er-sum"); if (s) s.innerHTML = out ? `<b>${out}</b> entr${out === 1 ? "y" : "ies"} left out of this day's reports.` : "All entries will be used.";
  const go = document.getElementById("er-go"); if (go) go.textContent = out ? `Build reports without ${out}` : "Build reports";
}

async function erSubmit() {
  const rows = erRows().map(r => ({ kind: r.kind, key: r.key, on: !!r.on, why: r.why || "" }));
  const go = document.getElementById("er-go"); if (go) { go.disabled = true; go.textContent = "Saving…"; }
  const r = await API().submit_entry_review(ER.data.day, rows, ER.req, ER.data.kinds);
  closeModal();
  if (ER.onDone) ER.onDone(r);
}

// Daily Reports › Generate: review first when the setting says so. -> true to go on, false if cancelled.
async function reviewBeforeGenerate(day, kinds) {
  if (typeof API().entry_review_needed !== "function") return true;
  const n = await API().entry_review_needed(day, kinds);
  if (!n.need) return true;
  return new Promise((resolve) => {
    openEntryReview(day, kinds, { onDone: () => resolve(true) });
    const cancel = document.getElementById("er-cancel");
    if (cancel) cancel.onclick = () => { closeModal(); resolve(false); };
  });
}
window.reviewBeforeGenerate = reviewBeforeGenerate;

// ---------------------------------------------------------------- territory by territory (Rebuild & preview)
// Rebuild & preview › "Choose invoices to leave out first": each territory's invoices and sales orders with tick
// boxes (ticked = in the reports). Same leave-out list as Review entries above, so both always agree; a bill left
// out also leaves out its SKU lines. opts: requestId (an automatic run waiting), goLabel(n) for the main button,
// onDone(result), onBack() (Back button), onCancel().
const TR = { data: null };
const TR_TABS = [["invoices", "Invoices"], ["sales_orders", "Sales orders"]];

async function openTerritoryReview(day, kinds, opts = {}) {
  Object.assign(TR, { day, kinds, opts, data: null, q: "", terr: null, tab: "invoices" });
  openModal({ title: `Leave out entries — ${day}`, size: "xl",
    body: `<div id="tr-body"><span class="spinner"></span> Loading the day's invoices and sales orders…</div>`,
    footer: `<div class="grow" id="tr-sum"></div>
      <button class="btn-outline" id="tr-back">${opts.onBack ? "Back" : opts.requestId ? "Later" : "Cancel"}</button>
      <button class="btn-primary" id="tr-go" disabled>Rebuild</button>` });
  document.getElementById("tr-back").onclick = () => { closeModal(); if (opts.onBack) opts.onBack(); else if (opts.onCancel) opts.onCancel(); };
  document.getElementById("tr-go").onclick = trSubmit;
  try { TR.data = await API().get_entry_review(day, [...new Set([...(kinds || []), "early"])]); }
  catch (e) { document.getElementById("tr-body").innerHTML = `<p class="error">${esc(String(e))}</p>`; return; }
  const bills = trBills();
  if (!bills.length) {
    document.getElementById("tr-body").innerHTML = `<p class="hint">No invoices or sales orders downloaded for ${esc(day)} yet —
      nothing to leave out. Use “Download fresh from SFA first”, or go on and rebuild.</p>`;
  }
  TR.tab = bills.some(r => r.dataset === "invoices") ? "invoices" : "sales_orders";
  const flagged = bills.find(r => r.dataset === TR.tab && r.why);
  TR.terr = flagged ? flagged.territory : null;
  document.getElementById("tr-go").disabled = false;
  if (bills.length) trDraw(); else trFoot();
}
window.openTerritoryReview = openTerritoryReview;

function trAll() { return TR.data ? TR.data.tabs.flatMap(t => t.rows.map(r => Object.assign(r, { dataset: t.dataset }))) : []; }
function trBills() { return trAll().filter(r => r.kind === "bill"); }
function trCascade(row) {            // its SKU lines go with it (and a whole return's return-note lines)
  if (row.note && !row.pair) return;
  trAll().forEach(r => { if (r.kind === "sku" && (r.no === row.no || (row.pair && r.no === row.pair))) r.on = row.on; });
}
const trMoney = (n) => "Rs " + Math.round(n || 0).toLocaleString();
const trSum = (a) => a.reduce((s, r) => s + (r.amount || 0), 0);

function trTerritories() {
  const m = {};
  trBills().filter(r => r.dataset === TR.tab).forEach(r => {
    const k = r.territory || "(no territory)";
    const t = m[k] = m[k] || { name: k, n: 0, out: 0, flagged: 0, amount: 0, on: 0 };
    t.n++; t.amount += r.amount || 0;
    if (!r.on) t.out++; else t.on += r.amount || 0;
    if (r.why) t.flagged++;
  });
  return Object.values(m).sort((a, b) => a.name.localeCompare(b.name));
}

function trDraw() {
  const el = document.getElementById("tr-body"); if (!el) return;
  const terrs = trTerritories();
  if (!TR.terr || !terrs.some(t => t.name === TR.terr)) TR.terr = terrs.length ? terrs[0].name : null;
  const q = TR.q.trim().toLowerCase();
  const shown = terrs.filter(t => !q || t.name.toLowerCase().includes(q));
  const rows = trBills().filter(r => r.dataset === TR.tab && (r.territory || "(no territory)") === TR.terr);
  const reps = [...new Set(rows.map(r => r.rep).filter(Boolean))];
  const tabs = TR_TABS.filter(([d]) => trBills().some(r => r.dataset === d));
  el.innerHTML = `
    <div class="tr-top"><span class="hint">Ticked = counted in the reports. Untick the invoices that shouldn't count; every total is worked out again from the rest.</span>
      <span class="seg">${tabs.map(([d, l]) => { const n = trBills().filter(r => r.dataset === d), o = n.filter(r => !r.on).length;
        return `<button data-tab="${d}" class="${TR.tab === d ? "on" : ""}">${l} ${n.length}${o ? ` · ${o} out` : ""}</button>`; }).join("")}</span></div>
    <div class="tr-grid">
      <div class="tr-side"><input id="tr-q" placeholder="Search territory" value="${esc(TR.q)}">
        <div class="tr-list">${shown.map(t => `<div class="tr-t ${t.name === TR.terr ? "on" : ""}" data-t="${esc(t.name)}" tabindex="0">
          <div class="tr-tn"><b>${esc(t.name)}</b>${t.out ? `<span class="tr-out">${t.out} out</span>` : t.flagged ? `<span class="tr-flag">⚠ ${t.flagged}</span>` : ""}</div>
          <div class="hint">${t.n - t.out}${t.out ? ` of ${t.n}` : ""} ${TR.tab === "invoices" ? "invoice" : "order"}${t.n === 1 ? "" : "s"} counted</div>
          <div class="tr-net">${t.out ? `<s>${trMoney(t.amount)}</s> → ` : ""}<b>${trMoney(t.on)}</b> <span class="hint">net</span></div></div>`).join("")
          || '<div class="hint" style="padding:8px;">No territory matches.</div>'}</div></div>
      <div class="tr-main">
        <div class="tr-head"><span><b>${esc(TR.terr || "")}</b>${reps.length ? ` <span class="hint">· ${esc(reps.join(", "))}</span>` : ""}</span>
          <span><button class="btn-outline btn-small" id="tr-tick">Tick all</button> <button class="btn-outline btn-small" id="tr-untick">Untick all</button></span></div>
        <div class="tr-table"><table class="report-table compact"><thead><tr><th style="width:34px"></th><th>${TR.tab === "invoices" ? "INVOICE" : "SALES ORDER"}</th>
          <th>TIME</th><th>CUSTOMER</th><th class="num">AMOUNT</th><th>CHIMERA NOTICED</th></tr></thead><tbody>${rows.map((r) => `
          <tr class="${r.on ? "" : "out"} ${r.why ? "sus" : ""}"><td><input type="checkbox" data-key="${esc(r.key)}" ${r.on ? "checked" : ""}></td>
            <td>${esc(r.no)}</td><td>${esc(r.time)}</td><td>${esc(r.outlet)}</td><td class="num nowrap">${trMoney(r.amount)}</td>
            <td class="why">${r.why ? "⚠ " + esc(r.why) : ""}${r.earlier && !r.on ? `<span class="er-earlier">Left out earlier today</span>` : ""}${r.note ? `<div class="er-note">ℹ ${esc(r.note)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div>
        <div class="tr-impact" id="tr-impact"></div>
      </div></div>
    <p class="hint" style="margin:8px 0 0;">Leaving out an invoice or order also leaves out its SKU lines, so every report agrees. Nothing is deleted in SFA or Chimera;
      it stays out of this day's reports for the rest of the day (tick it back any time).</p>`;
  el.querySelectorAll(".seg button[data-tab]").forEach(b => b.onclick = () => { TR.tab = b.dataset.tab; TR.terr = null; trDraw(); });
  const qi = el.querySelector("#tr-q");
  qi.oninput = (e) => { TR.q = e.target.value; const p = e.target.selectionStart; trDraw(); const n = document.getElementById("tr-q"); n.focus(); n.setSelectionRange(p, p); };
  el.querySelectorAll(".tr-t").forEach(t => { const pick = () => { TR.terr = t.dataset.t; trDraw(); };
    t.onclick = pick; t.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } }; });
  const setAll = (v) => { rows.forEach(r => { r.on = v; trCascade(r); }); trDraw(); };
  el.querySelector("#tr-tick").onclick = () => setAll(true);
  el.querySelector("#tr-untick").onclick = () => setAll(false);
  el.querySelectorAll("tbody input[data-key]").forEach(c => c.onchange = () => {
    const r = rows.find(x => x.key === c.dataset.key); if (!r) return; r.on = c.checked; trCascade(r); trDraw(); });
  trImpact(rows); trFoot();
}

function trImpact(rows) {
  const box = document.getElementById("tr-impact"); if (!box) return;
  const all = trBills(), inv = all.filter(r => r.dataset === "invoices"), so = all.filter(r => r.dataset === "sales_orders");
  const on = (a) => a.filter(r => r.on);
  const cell = (label, a, money = true) => `<div><div class="hint">${label}</div><div>${money ? trMoney(trSum(a)) : a.length}${on(a).length < a.length
    ? ` → <b>${money ? trMoney(trSum(on(a))) : on(a).length}</b>` : ""}</div></div>`;
  box.innerHTML = `<div class="tr-imp-t">What the reports will use</div><div class="tr-imp-g">
    ${cell(esc(TR.terr || ""), rows)}
    ${inv.length ? cell("All territories · invoices", inv) : ""}
    ${inv.length ? cell("Invoices", inv, false) : ""}
    ${so.length ? cell("Sales orders", so, false) : ""}</div>`;
}

function trFoot() {
  const out = trBills().filter(r => !r.on);
  const per = {}; out.forEach(r => { const k = r.territory || "(no territory)"; per[k] = (per[k] || 0) + 1; });
  const s = document.getElementById("tr-sum");
  if (s) s.innerHTML = out.length ? `<b>${out.length}</b> left out (${Object.entries(per).map(([t, n]) => `${esc(t)} ${n}`).join(", ")}) · remembered for the rest of the day`
    : "Every invoice and order will be used.";
  const go = document.getElementById("tr-go");
  const kept = trBills().filter(r => r.dataset === "invoices" && r.on).length;
  if (go) go.textContent = TR.opts.goLabel ? TR.opts.goLabel(kept, out.length) : (out.length ? `Rebuild without ${out.length}` : "Rebuild");
}

async function trSubmit() {
  const go = document.getElementById("tr-go"); if (go) { go.disabled = true; go.textContent = "Saving…"; }
  let r = { ok: true };
  if (TR.data) {
    const rows = trAll().map(x => ({ kind: x.kind, key: x.key, on: !!x.on, why: x.why || "" }));
    try { r = await API().submit_entry_review(TR.day, rows, TR.opts.requestId || null, TR.data.kinds); }
    catch (e) { r = { ok: false, message: String(e) }; }
  } else if (TR.opts.requestId) {
    try { r = await API().submit_entry_review(TR.day, [], TR.opts.requestId, TR.kinds); } catch (e) { r = { ok: false, message: String(e) }; }
  }
  closeModal();
  if (TR.opts.onDone) TR.opts.onDone(r);
}
