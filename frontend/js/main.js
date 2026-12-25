// main.js — Chimera frontend logic

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

// Screen name (shown once, in the top bar) and its sidebar group.
const VIEW_META = {
  "overview": ["", "Overview"],
  "daily": ["Reports", "Daily Reports"],
  "reports": ["Reports", "Combined SKU + Invoice"],
  "automation": ["Automation", "Report Downloads"],
  "schedules": ["Automation", "Schedules"],
  "outlet-updates": ["Automation", "Outlet Updates"],
  "import-data": ["Data", "Manual Import"],
  "loadings": ["Distribution", "Distributor Loadings"],
  "rep-attendance": ["Attendance", "Rep Attendance"],
  "data-sync": ["Data", "Data Sync"],
  "itinerary-update": ["Automation", "Itinerary Update"],
  "bill-cancel": ["Distribution", "Bill Cancellation"],
  "activity": ["Monitoring", "Activity Monitor"],
  "running": ["Monitoring", "Running now"],
  "outlet-master": ["Data", "Outlets & Territories"],
  "maintenance": ["System", "Maintenance"],
  "settings": ["System", "Settings"],
  "about": ["System", "About & Support"],
  "support": ["System", "Support"],
};
// The automation screen's tabs each have their own sidebar entry.
const AUTOMATION_TAB_META = {
  profiles: ["Automation", "Report Downloads", "profiles"],
  schedule: ["Automation", "Report Downloads", "profiles"],   // Run Settings lives under Report Downloads
  whatsapp: ["Delivery", "WhatsApp", "whatsapp"],
  history: ["Automation", "Run History", "history"],
};
const VIEW_TITLES = Object.fromEntries(Object.entries(VIEW_META).map(([k, v]) => [k, v[1]]));

function setShellTitle(view, tab) {
  let [group, title] = VIEW_META[view] || ["", "Chimera"];
  let navTab = "";
  if (view === "automation") {
    const t = tab || (document.querySelector("#au-tabs .tab.active") || {}).dataset?.tab || "profiles";
    [group, title, navTab] = AUTOMATION_TAB_META[t] || AUTOMATION_TAB_META.profiles;
    if (t === "schedule") title = "Report Downloads · Run Settings";
  }
  document.getElementById("topbar-title").textContent = title;
  document.getElementById("topbar-crumb").textContent = group;
  document.querySelectorAll(".nav-btn[data-view]").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.view === view && (btn.dataset.tab || "") === navTab);
  });
  document.title = title === "Overview" ? "Chimera" : `${title} — Chimera`;
}
window.setShellTitle = setShellTitle;

function switchView(view, tab) {
  document.querySelectorAll(".view").forEach(el => el.style.display = "none");
  const target = document.getElementById("view-" + view);
  if (!target) return;
  target.style.display = "block";
  document.querySelector("main").scrollTop = 0; window.scrollTo(0, 0);
  if (view === "import-data") loadImportLog();
  if (view === "overview") loadOverviewKpis();
  if (view === "settings") { loadSfaConfig(); loadReportSettings(); loadManagerGroups(); loadDataUsage(); loadOutputFolder(); }
  if (view === "daily") { loadDailyStatus(); loadRuns(); refreshStyleDefaultLabel(); }
  if (view === "automation" && window.loadAutomation) window.loadAutomation();
  if (view === "schedules" && window.loadSchedules) window.loadSchedules();
  if (view === "loadings" && window.loadLoadings) window.loadLoadings();
  if (view === "outlet-updates" && window.loadOutletUpdates) window.loadOutletUpdates();
  if (view === "activity" && window.loadActivity) window.loadActivity();
  if (window.onDataSyncView) window.onDataSyncView(view === "data-sync");
  if (window.onItineraryUpdateView) window.onItineraryUpdateView(view === "itinerary-update");
  if (window.onBillCancelView) window.onBillCancelView(view === "bill-cancel");
  if (window.onRunningView) window.onRunningView(view === "running");
  if (view === "rep-attendance" && window.loadRepAttendance) window.loadRepAttendance();
  if (view === "automation" && tab && window.selectAutomationTab) window.selectAutomationTab(tab);
  setShellTitle(view, tab);
}

document.querySelectorAll(".nav-btn[data-view]").forEach(btn => {
  btn.addEventListener("click", () => switchView(btn.dataset.view, btn.dataset.tab));
});
document.querySelectorAll("[data-goto]").forEach(btn => {
  btn.addEventListener("click", () => switchView(btn.dataset.goto));
});

// ---------------- Overview ----------------
// The four boxes: live SFA data Chimera reads by itself (rep attendance, distributor list, report downloads).
async function loadOverviewKpis() {
  if (typeof window.pywebview?.api?.get_overview_kpis !== "function") return;
  let k; try { k = await window.pywebview.api.get_overview_kpis(); } catch (e) { return; }
  const set = (id, html, foot, stale) => {
    document.getElementById(id).innerHTML = html;
    const f = document.getElementById(id + "-foot");
    f.innerHTML = (stale ? "" : '<span class="live-dot"></span> ') + foot;
    f.className = "stat-foot" + (stale ? " stat-foot-warn" : "");
  };
  const li = k.logged_in || {}, inv = k.invoices || {}, di = k.distributors || {}, sy = k.last_sync || {};
  document.getElementById("kpi-li-label").textContent = li.day && !li.is_today ? "TERRITORIES LOGGED IN (LATEST)" : "TERRITORIES LOGGED IN TODAY";
  set("kpi-li", li.value == null ? "&mdash;" : `${li.value}${li.of ? `<span class="kpi-of"> / ${li.of}</span>` : ""}`, esc(li.foot || ""), li.value == null || !li.is_today);
  set("kpi-dist", di.value == null ? "&mdash;" : di.value.toLocaleString(), esc(di.foot || ""), di.value == null);
  document.getElementById("kpi-inv-label").textContent = inv.day && !inv.is_today ? "INVOICES (LATEST DAY)" : "INVOICES TODAY";
  set("kpi-inv", inv.value == null ? "&mdash;" : inv.value.toLocaleString(), esc(inv.foot || ""), inv.value == null || !inv.is_today);
  set("kpi-sync", sy.value == null ? "Never" : esc(sy.value), esc(sy.foot || ""), sy.value == null);
}
window.loadOverviewKpis = loadOverviewKpis;
setInterval(() => { const v = document.getElementById("view-overview"); if (v && v.style.display !== "none" && !document.hidden) loadOverviewKpis(); }, 60000);

async function loadDashboard() {
  loadOverviewKpis();
}

// ---------------- Reports (Combined SKU + Invoice) ----------------
async function loadTerritories() {
  const select = document.getElementById("cr-territory");
  try {
    const territories = await window.pywebview.api.get_all_territories();
    if (territories.length === 0) {
      select.innerHTML = `<option value="">No territories imported yet</option>`;
      return;
    }
    select.innerHTML = territories.map(t => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join("");
  } catch (err) {
    select.innerHTML = `<option value="">Error loading territories</option>`;
  }
}

function renderReportRows(rows) {
  if (rows.length === 0) return "<p class='hint'>No outlets found for this route.</p>";
  let html = `
    <table class="report-table">
      <thead><tr><th>Seq.</th><th>Outlet Code</th><th>Outlet</th><th>Invoices</th><th>Products</th><th>Units</th><th>Sales Value</th></tr></thead>
      <tbody>
  `;
  for (const r of rows) {
    if (r.lines.length === 0) {
      html += `<tr>
        <td>${r.sequence ?? ""}</td><td>${escapeHtml(r.outlet_code)}</td><td>${escapeHtml(r.outlet)}</td>
        <td class="center">${r.invoices || ""}</td><td colspan="3"></td>
      </tr>`;
      continue;
    }
    r.lines.forEach((line, i) => {
      html += `<tr>
        <td>${i === 0 ? (r.sequence ?? "") : ""}</td>
        <td>${i === 0 ? escapeHtml(r.outlet_code) : ""}</td>
        <td>${i === 0 ? escapeHtml(r.outlet) : ""}</td>
        <td class="center">${i === 0 ? (r.invoices || "") : ""}</td>
        <td>${escapeHtml(line[0])}</td>
        <td class="right">${line[1]}</td>
        <td class="right sales-value">${Number(line[2]).toLocaleString(undefined, {minimumFractionDigits: 2})}</td>
      </tr>`;
    });
    if (r.lines.length > 1) {
      html += `<tr class="outlet-total-row"><td colspan="5"></td><td class="right">${r.lines.reduce((a,l)=>a+Number(l[1]),0)}</td><td class="right sales-value">${r.subtotal.toLocaleString(undefined,{minimumFractionDigits:2})}</td></tr>`;
    }
  }
  html += "</tbody></table>";
  return html;
}

document.getElementById("cr-preview-btn").addEventListener("click", async () => {
  const territory = document.getElementById("cr-territory").value;
  const date = document.getElementById("cr-date").value;
  const resultEl = document.getElementById("cr-result");
  if (!territory || !date) {
    resultEl.innerHTML = "<p class='hint'>Pick a territory and a reference date first.</p>";
    return;
  }
  resultEl.innerHTML = "<p class='hint'>Loading preview...</p>";
  try {
    const r = await window.pywebview.api.preview_combined_report(territory, date);
    if (!r.ok) {
      resultEl.innerHTML = `<p class="error">Could not build report: ${escapeHtml(r.reason)}</p>`;
      return;
    }
    let html = `
      <p class="hint">
        Route: <b>${escapeHtml(r.route)}</b> | Sales Model: ${escapeHtml(r.sale_model)} |
        Previous Visit Date: <b>${r.previous_visit_date}</b> | Bills: ${r.bills} | Total: ${r.total.toLocaleString(undefined, {minimumFractionDigits: 2})}
      </p>
    `;
    if (r.unmatched_pre_sales_customers && r.unmatched_pre_sales_customers.length > 0) {
      html += `<p class="error">Unmatched Pre Selling customers (not counted in Invoices): ${r.unmatched_pre_sales_customers.map(escapeHtml).join(", ")}</p>`;
    }
    html += renderReportRows(r.rows);
    resultEl.innerHTML = html;
  } catch (err) {
    resultEl.innerHTML = "<p class='error'>Error: " + err + "</p>";
  }
});

document.getElementById("cr-generate-all-btn").addEventListener("click", async () => {
  const date = document.getElementById("cr-date").value;
  const resultEl = document.getElementById("cr-result");
  if (!date) {
    resultEl.innerHTML = "<p class='hint'>Pick a reference date first.</p>";
    return;
  }
  const select = document.getElementById("cr-territory");
  const allTerritories = Array.from(select.options).map(o => o.value).filter(Boolean);
  if (allTerritories.length === 0) {
    resultEl.innerHTML = "<p class='hint'>No territories to generate for.</p>";
    return;
  }
  resultEl.innerHTML = `<p class="hint">Generating for ${allTerritories.length} territories...</p>`;
  try {
    const folder = await window.pywebview.api.get_default_export_folder();
    const result = await window.pywebview.api.generate_combined_reports(allTerritories, date, folder);
    let html = `<p class="hint"><b>${result.written.length}</b> PDF(s) written to <code>${escapeHtml(folder)}</code>.</p>`;
    if (result.skipped.length > 0) {
      html += `<p class="hint">Skipped (${result.skipped.length}):</p><ul>`;
      html += result.skipped.map(s => `<li>${escapeHtml(s.territory)} — ${escapeHtml(s.reason)}</li>`).join("");
      html += `</ul>`;
    }
    resultEl.innerHTML = html;
  } catch (err) {
    resultEl.innerHTML = "<p class='error'>Error: " + err + "</p>";
  }
});

// ---------------- Import Data ----------------
const MODULES = [
  { key: "itinerary", label: "Itinerary", unit: "rows" },
  { key: "territories", label: "Territories", unit: "regions" },
  { key: "invoices", label: "Invoices", unit: "records" },
  { key: "sales_orders", label: "Sales Orders", unit: "orders" },
  { key: "outlets", label: "Outlet Master", unit: "outlets" },
  { key: "product_sales", label: "SKU Sales", unit: "items" },
];

async function loadImportLog() {
  const grid = document.getElementById("import-modules");
  let log = {};
  try {
    log = await window.pywebview.api.get_import_log();
  } catch (err) {
    grid.innerHTML = "<p class='error'>Error loading import status.</p>";
    return;
  }
  grid.innerHTML = MODULES.map(m => {
    const entry = log[m.key];
    const hasData = !!entry;
    const isSkuSales = m.key === "product_sales";
    return `
      <div class="module-card">
        <div class="module-card-header">
          <span>${m.label}</span>
          <span class="badge ${hasData ? 'badge-success' : 'badge-danger'}">${hasData ? '&#10003;' : '!'}</span>
        </div>
        <div class="module-card-count">${hasData ? entry.row_count.toLocaleString() : '—'}<span style="font-size:12px;font-weight:400;color:var(--color-ash);"> ${m.unit}</span></div>
        <div class="module-card-foot">
          <span>Last Imported:</span>
          <b>${hasData ? entry.last_imported.replace('T',' ') : 'Never'}</b>
        </div>
        ${isSkuSales
          ? `<p class="hint" style="margin-top:10px;">Use the SKU Sales Import form above (needs Sale Model + date).</p>`
          : `<button class="btn-outline module-import-btn" data-type="${m.key}" style="margin-top:10px;width:100%;">Select File & Import</button>
             <div class="module-import-result" data-type="${m.key}" style="margin-top:8px;font-size:12px;"></div>`
        }
      </div>
    `;
  }).join("");

  document.querySelectorAll(".module-import-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      const type = btn.dataset.type;
      const resultEl = document.querySelector(`.module-import-result[data-type="${type}"]`);
      resultEl.textContent = "Waiting for file selection...";
      btn.disabled = true;
      try {
        const r = await window.pywebview.api.import_module(type);
        resultEl.innerHTML = `<span class="${r.ok ? 'hint' : 'error'}">${escapeHtml(r.message)}</span>`;
        if (r.ok) loadImportLog(); // refresh counts/timestamps
      } catch (err) {
        resultEl.innerHTML = `<span class="error">Error: ${escapeHtml(String(err))}</span>`;
      } finally {
        btn.disabled = false;
      }
    });
  });
}

document.getElementById("sku-import-btn").addEventListener("click", async () => {
  const saleModel = document.getElementById("sku-sale-model").value;
  const reportDate = document.getElementById("sku-report-date").value;
  const resultEl = document.getElementById("sku-import-result");
  if (!reportDate) {
    resultEl.innerHTML = "<p class='hint'>Pick the report date first.</p>";
    return;
  }
  resultEl.innerHTML = "<p class='hint'>Waiting for file selection...</p>";
  try {
    const r = await window.pywebview.api.import_sku_sales(saleModel, reportDate);
    resultEl.innerHTML = `<p class="${r.ok ? 'hint' : 'error'}">${escapeHtml(r.message)}</p>`;
    if (r.ok) loadImportLog();
  } catch (err) {
    resultEl.innerHTML = `<p class="error">Error: ${escapeHtml(String(err))}</p>`;
  }
});

// ---------------- Last Visit Sales Summary Report ----------------
document.getElementById("lvs-generate-btn").addEventListener("click", async () => {
  const date = document.getElementById("lvs-date").value;
  const resultEl = document.getElementById("lvs-result");
  if (!date) {
    resultEl.innerHTML = "<p class='hint'>Pick a date first.</p>";
    return;
  }
  resultEl.innerHTML = "<p class='hint'>Checking every Van Selling territory...</p>";
  try {
    const folder = await window.pywebview.api.get_default_export_folder();
    const result = await window.pywebview.api.generate_last_visit_summaries([], date, folder);
    const notWorked = result.reports.filter(r => r.worked === false);
    const otherSkips = result.skipped.filter(s => !notWorked.some(nw => nw.territory === s.territory));

    let html = `<p class="hint"><b>${result.written.length}</b> report(s) generated to <code>${escapeHtml(folder)}</code>.</p>`;

    if (notWorked.length > 0) {
      html += `<p class="hint"><b>${notWorked.length}</b> territory(ies) — rep did not work the previous visit date:</p><ul>`;
      html += notWorked.map(r => `<li>${escapeHtml(r.territory)} (${escapeHtml(r.route || '')}) — ${escapeHtml(r.reason)}</li>`).join("");
      html += `</ul>`;
    }
    if (otherSkips.length > 0) {
      html += `<p class="hint">Skipped for other reasons:</p><ul>`;
      html += otherSkips.map(s => `<li>${escapeHtml(s.territory)} — ${escapeHtml(s.reason)}</li>`).join("");
      html += `</ul>`;
    }
    resultEl.innerHTML = html;
  } catch (err) {
    resultEl.innerHTML = "<p class='error'>Error: " + err + "</p>";
  }
});

window.addEventListener("pywebviewready", () => {
  loadDashboard();
  loadTerritories();
  const dateInput = document.getElementById("cr-date");
  dateInput.value = new Date().toISOString().slice(0, 10);
  const lvsDateInput = document.getElementById("lvs-date");
  const tomorrow = new Date();
  tomorrow.setDate(tomorrow.getDate() + 1);
  lvsDateInput.value = tomorrow.toISOString().slice(0, 10);
});

// ---------------- Settings (SFA connection) ----------------
async function loadSfaConfig() {
  try {
    const c = await window.pywebview.api.get_sfa_config();
    document.getElementById("sfa-login-url").value = c.login_url || "";
    document.getElementById("sfa-username").value = c.username || "";
    document.getElementById("sfa-browser").value = c.browser || "chrome";
    document.getElementById("sfa-password").placeholder = c.has_password ? "•••• saved (leave blank to keep)" : "";
  } catch (err) {
    console.error("Could not load SFA config:", err);
  }
}

document.getElementById("sfa-save-btn").addEventListener("click", async () => {
  const resultEl = document.getElementById("sfa-result");
  const login_url = document.getElementById("sfa-login-url").value.trim();
  const username = document.getElementById("sfa-username").value.trim();
  const password = document.getElementById("sfa-password").value;
  const browser = document.getElementById("sfa-browser").value;
  if (!login_url || !username) {
    resultEl.innerHTML = "<p class='hint'>Login URL and username are required.</p>";
    return;
  }
  try {
    await window.pywebview.api.save_sfa_config(login_url, username, password, browser);
    resultEl.innerHTML = "<p class='hint'>Saved.</p>";
    document.getElementById("sfa-password").value = "";
    loadSfaConfig();
  } catch (err) {
    resultEl.innerHTML = "<p class='error'>Error saving: " + err + "</p>";
  }
});

async function runSfaProbe(apiMethod, loadingText) {
  const resultEl = document.getElementById("sfa-result");
  resultEl.innerHTML = `<p class="hint">${loadingText}</p>`;
  try {
    const r = await window.pywebview.api[apiMethod]();
    let html = `<p class="${r.ok ? 'hint' : 'error'}">${escapeHtml(r.message)}</p>`;
    if (r.note) html += `<p class="hint"><b>${escapeHtml(r.note)}</b></p>`;
    if (r.screenshot_base64) {
      html += `<img src="data:image/png;base64,${r.screenshot_base64}" style="max-width:100%;border:1px solid #ddd;border-radius:8px;margin-top:10px;">`;
    }
    resultEl.innerHTML = html;
  } catch (err) {
    resultEl.innerHTML = "<p class='error'>Error: " + err + "</p>";
  }
}

document.getElementById("sfa-test-btn").addEventListener("click", () =>
  runSfaProbe("test_sfa_connection", "Launching browser and attempting login — a real browser window will open..."));

document.getElementById("sfa-test-nav-btn").addEventListener("click", () =>
  runSfaProbe("test_sfa_navigate_sales_org", "Logging in and attempting to navigate to Sales Organization..."));

document.getElementById("sfa-test-nav-itinerary-btn").addEventListener("click", () =>
  runSfaProbe("test_sfa_navigate_itinerary", "Logging in and attempting to navigate to Itinerary..."));


// ---------------- Daily SFA Reports ----------------
function localToday() {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}
function drDate() { return document.getElementById("dr-date").value; }
function fileName(p) { return String(p || "").split(/[\\/]/).pop(); }

async function loadDailyStatus() {
  const body = document.getElementById("dr-status-body");
  try {
    const st = await window.pywebview.api.get_daily_status(drDate());
    body.innerHTML = st.datasets.map(d => `
      <tr>
        <td><b>${escapeHtml(d.label)}</b>${d.source_file ? `<div class="hint">${escapeHtml(fileName(d.source_file))}</div>` : ""}</td>
        <td>${d.loaded ? '<span class="chip chip-ok">Loaded</span>' : '<span class="chip chip-missing">Missing</span>'}</td>
        <td class="right">${d.loaded ? d.rows.toLocaleString() : "—"}</td>
        <td>${escapeHtml(d.generated_at || (d.loaded ? "imported " + d.imported_at.replace("T", " ") : "—"))}</td>
        <td>${d.warnings.length ? d.warnings.map(w => `<div class="chip chip-warn" style="margin:2px 0;white-space:normal;">${escapeHtml(w)}</div>`).join("") : ""}</td>
      </tr>`).join("");
    if (st.history_bills > 0) {
      body.innerHTML += `<tr><td colspan="5" class="hint">${st.history_bills} bill(s) for this date come from imported SalesPulse history.</td></tr>`;
    }
    if (Object.keys(st.groups).length === 0) {
      body.innerHTML += `<tr><td colspan="5" class="error">No manager groups set up yet — go to Settings → Manager groups and import them from SalesPulse.</td></tr>`;
    }
  } catch (err) {
    body.innerHTML = `<tr><td colspan="5" class="error">Error: ${escapeHtml(String(err))}</td></tr>`;
  }
}

document.getElementById("dr-date").addEventListener("change", loadDailyStatus);

document.getElementById("dr-import-btn").addEventListener("click", async () => {
  const el = document.getElementById("dr-import-result");
  const btn = document.getElementById("dr-import-btn");
  el.innerHTML = "<p class='hint'>Waiting for file selection…</p>";
  btn.disabled = true;
  try {
    const r = await window.pywebview.api.import_sfa_exports();
    if (!r.results || r.results.length === 0) { el.innerHTML = `<p class="hint">${escapeHtml(r.message || "Nothing imported.")}</p>`; return; }
    el.innerHTML = "<ul class='result-list'>" + r.results.map(x => {
      if (!x.ok) return `<li><span class="chip chip-missing">Failed</span> ${escapeHtml(fileName(x.file))} — ${escapeHtml(x.message)}</li>`;
      return x.stored.map(s => `<li><span class="chip chip-ok">OK</span> ${escapeHtml(fileName(x.file))} → <b>${escapeHtml(s.label)}</b> for ${s.date}: ${s.rows} rows
        ${s.warnings.map(w => `<div class="sub">${escapeHtml(w)}</div>`).join("")}</li>`).join("");
    }).join("") + "</ul>";
    // Jump to the imported date if it differs from the one shown.
    const dates = r.results.filter(x => x.ok).flatMap(x => x.stored.map(s => s.date));
    if (dates.length && !dates.includes(drDate())) document.getElementById("dr-date").value = dates[0];
    loadDailyStatus();
  } catch (err) {
    el.innerHTML = `<p class="error">Error: ${escapeHtml(String(err))}</p>`;
  } finally {
    btn.disabled = false;
  }
});

function openPathButton(path, label) {
  return `<button class="link-btn" data-open="${escapeHtml(path)}">${escapeHtml(label)}</button>`;
}
document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-open]");
  if (!t) return;
  const r = await window.pywebview.api.open_path(t.dataset.open);
  if (!r.ok) alertInline(r.message);
});
function alertInline(msg) {
  const el = document.getElementById("dr-generate-result");
  if (el) el.insertAdjacentHTML("afterbegin", `<p class="error">${escapeHtml(msg)}</p>`);
}

document.getElementById("dr-generate-btn").addEventListener("click", async () => {
  const el = document.getElementById("dr-generate-result");
  const btn = document.getElementById("dr-generate-btn");
  const kinds = Array.from(document.querySelectorAll(".dr-kind:checked")).map(c => c.value);
  if (kinds.length === 0) { el.innerHTML = "<p class='hint'>Tick at least one report.</p>"; return; }
  if (window.reviewBeforeGenerate && !(await reviewBeforeGenerate(drDate(), kinds))) {   // Review SFA entries (optional)
    el.innerHTML = "<p class='hint'>Cancelled — nothing was built.</p>"; return;
  }
  el.innerHTML = "<p class='hint'>Generating…</p>";
  btn.disabled = true;
  try {
    const style = document.getElementById("dr-style").value || null;
    const r = await window.pywebview.api.generate_daily_reports(drDate(), kinds, document.getElementById("dr-images").checked, style);
    let html = r.warning ? `<p class="error">${escapeHtml(r.warning)}</p>` : "";
    html += r.status === "pending_review"
      ? `<p class="hint">Run #${r.run_id}: <b>waiting for your review</b> — the preview opens automatically; reports are saved only when you approve them.</p><ul class="result-list">`
      : `<p class="${r.ok ? 'hint' : 'error'}">Run #${r.run_id}: <b>${r.status.toUpperCase()}</b>${r.folder ? " — " + openPathButton(r.folder, "Open output folder") : ""}</p><ul class="result-list">`;
    for (const rep of r.reports) {
      if (rep.ok) {
        const pdfLinks = (rep.outputs || [{style: "", pdf: rep.pdf}]).map(o => openPathButton(o.pdf, o.style ? `PDF (${o.style})` : "PDF")).join(" · ");
        html += `<li><span class="chip chip-ok">OK</span> <b>${escapeHtml(rep.label)}</b> — ${pdfLinks}${rep.images.length ? ` + ${rep.images.length} WhatsApp image(s)` : ""}
          ${rep.notes.map(n => `<div class="sub">${escapeHtml(n)}</div>`).join("")}</li>`;
      } else {
        html += `<li><span class="chip chip-missing">Skipped</span> <b>${escapeHtml(rep.label)}</b> — ${escapeHtml(rep.reason)}</li>`;
      }
    }
    el.innerHTML = html + "</ul>";
    loadRuns();
  } catch (err) {
    el.innerHTML = `<p class="error">Error: ${escapeHtml(String(err))}</p>`;
  } finally {
    btn.disabled = false;
  }
});

async function loadRuns() {
  const el = document.getElementById("dr-runs");
  try {
    const runs = await window.pywebview.api.get_report_runs(15);
    if (runs.length === 0) { el.innerHTML = "<p class='hint'>No runs yet.</p>"; return; }
    el.innerHTML = `<table class="report-table"><thead><tr><th>#</th><th>Started</th><th>Report date</th><th>Trigger</th><th>Status</th><th>Reports</th><th>Output</th></tr></thead><tbody>` +
      runs.map(r => {
        const reps = (r.summary.reports || []).map(x => `${x.ok ? "✓" : "✗"} ${escapeHtml(x.label)}`).join("<br>");
        const cls = r.status === "success" ? "chip-ok" : (r.status === "partial" ? "chip-warn" : "chip-missing");
        return `<tr><td>${r.id}</td><td>${escapeHtml(r.started_at.replace("T", " "))}</td><td>${r.report_date}</td><td>${escapeHtml(r.trigger)}</td>
          <td><span class="chip ${cls}">${escapeHtml(r.status)}</span></td><td>${reps}</td><td>${r.folder ? openPathButton(r.folder, "Open") : "—"}</td></tr>`;
      }).join("") + "</tbody></table>";
  } catch (err) {
    el.innerHTML = `<p class="error">Error: ${escapeHtml(String(err))}</p>`;
  }
}
document.getElementById("dr-runs-refresh").addEventListener("click", loadRuns);

// ---------------- Settings: report rules + manager groups ----------------
const RS_KEYS = ["first_bill_time", "gap_red_minutes", "pivot_bill_count", "small_bill_lines", "focus_product",
  "hourly_start_hour", "hourly_end_hour", "separate_early_bucket",
  "van_bc_target", "van_sv_target", "pre_bc_target", "pre_sv_target", "output_style", "early_bill_time", "entry_review",
  "excluded_territories"];

async function loadReportSettings() {
  try {
    const s = await window.pywebview.api.get_report_settings();
    RS_KEYS.forEach(k => { const el = document.getElementById("rs-" + k); if (el && s[k] !== undefined) el.value = s[k]; });
    rsExRender(s.known_territories || []);
  } catch (err) { console.error(err); }
}
// "Leave out of every report": chips kept in the hidden #rs-excluded_territories (one per line), saved with Save.
function rsExList() { return (document.getElementById("rs-excluded_territories").value || "").split("\n").map(x => x.trim()).filter(Boolean); }
function rsExRender(known) {
  const list = rsExList();
  document.getElementById("rs-ex-chips").innerHTML = list.map((t, i) =>
    `<span class="ms-chip">${escapeHtml(t)}<button type="button" data-rs-ex="${i}" title="Put back in reports">×</button></span>`).join("")
    || '<span class="empty-note">None — every territory with data is in the reports.</span>';
  if (known) document.getElementById("rs-ex-list").innerHTML = known.map(t => `<option value="${escapeHtml(t)}">`).join("");
}
document.getElementById("rs-ex-add").addEventListener("click", () => {
  const inp = document.getElementById("rs-ex-input"), v = inp.value.trim(); if (!v) return;
  const list = rsExList();
  if (!list.some(x => x.toLowerCase() === v.toLowerCase())) list.push(v);
  document.getElementById("rs-excluded_territories").value = list.join("\n");
  inp.value = ""; rsExRender();
  document.getElementById("rs-result").innerHTML = '<p class="hint">Press Save to apply.</p>';
});
document.getElementById("rs-ex-input").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); document.getElementById("rs-ex-add").click(); } });
document.getElementById("rs-ex-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-rs-ex]"); if (!b) return;
  const list = rsExList(); list.splice(Number(b.dataset.rsEx), 1);
  document.getElementById("rs-excluded_territories").value = list.join("\n"); rsExRender();
  document.getElementById("rs-result").innerHTML = '<p class="hint">Press Save to apply.</p>';
});
document.getElementById("rs-save-btn").addEventListener("click", async () => {
  const values = {};
  RS_KEYS.forEach(k => { values[k] = document.getElementById("rs-" + k).value; });
  const r = await window.pywebview.api.save_report_settings(values);
  document.getElementById("rs-result").innerHTML = `<p class="${r.ok ? 'hint' : 'error'}">${escapeHtml(r.message)}</p>`;
  if (r.ok) loadReportSettings();
});

let MG = {};
async function loadManagerGroups() {
  const el = document.getElementById("mg-groups");
  try {
    const st = await window.pywebview.api.get_daily_status(localToday());
    MG = st.groups;
  } catch (err) { el.innerHTML = `<p class="error">Error: ${escapeHtml(String(err))}</p>`; return; }
  const names = Object.keys(MG).sort((a, b) => a.localeCompare(b));
  if (names.length === 0) { el.innerHTML = "<p class='hint'>No groups yet — add one, or import the Territories file / SalesPulse database.</p>"; return; }
  const moveOpts = (cur) => names.map(g => `<option value="${escapeHtml(g)}" ${g === cur ? "selected" : ""}>${escapeHtml(g)}</option>`).join("")
    + `<option value="__new__">New group…</option>`;
  el.innerHTML = names.map(g => `<div class="group-card mg-card" data-group="${escapeHtml(g)}">
      <div class="mg-head"><b>${escapeHtml(g)}</b><span class="hint">${MG[g].length}</span>
        <button class="icon-action" data-mg-rename>Rename</button></div>
      ${MG[g].map(t => `<div class="mg-row" data-terr="${escapeHtml(t.territory)}">
        <span class="mg-name">${escapeHtml(t.territory)}</span>
        <select class="mg-model" title="Van or Pre selling"><option ${t.model === "Van" ? "selected" : ""}>Van</option><option ${t.model === "Pre" ? "selected" : ""}>Pre</option></select>
        <select class="mg-move" title="Move to another manager">${moveOpts(g)}</select>
        <button class="icon-action danger" data-mg-del title="Remove from groups">✕</button></div>`).join("")}
      <div class="mg-add"><input class="mg-new-terr" placeholder="Add territory (as in SFA)"><button class="icon-action" data-mg-add>Add</button></div>
    </div>`).join("");
}
function mgSay(msg, ok = true) { document.getElementById("mg-result").innerHTML = `<div class="${ok ? "ok-box" : "problem-box"}">${escapeHtml(msg)}</div>`; }
async function mgDo(call) { const r = await call; mgSay(r.message, r.ok); if (r.ok) await loadManagerGroups(); return r; }
function mgAskName(title, value, label, onOk) {
  openModal({ title, body: `<label class="field">${label} <input id="mg-name-in" value="${escapeHtml(value || "")}"></label><div id="mg-name-err"></div>`,
    footer: `<button class="btn-outline" onclick="closeModal()">Cancel</button><button class="btn-primary" id="mg-name-ok">Save</button>` });
  const inp = document.getElementById("mg-name-in"); inp.focus(); inp.select();
  const go = async () => { const v = inp.value.trim(); if (!v) return; const msg = await onOk(v);
    if (msg) document.getElementById("mg-name-err").innerHTML = `<div class="problem-box">${escapeHtml(msg)}</div>`; else closeModal(true); };
  document.getElementById("mg-name-ok").onclick = go;
  inp.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
}
const API_ = () => window.pywebview.api;
document.getElementById("mg-groups").addEventListener("change", async (e) => {
  const row = e.target.closest(".mg-row"); if (!row) return;
  const g = row.closest(".mg-card").dataset.group, t = row.dataset.terr;
  const model = row.querySelector(".mg-model").value;
  if (e.target.classList.contains("mg-model")) return mgDo(API_().save_territory_group(t, g, model));
  if (e.target.classList.contains("mg-move")) {
    if (e.target.value === "__new__") {
      e.target.value = g;
      return mgAskName(`Move ${t} to a new group`, "", "New manager name", async (v) => {
        const r = await API_().save_territory_group(t, v, model); if (!r.ok) return r.message; mgSay(r.message); loadManagerGroups(); });
    }
    return mgDo(API_().save_territory_group(t, e.target.value, model));
  }
});
document.getElementById("mg-groups").addEventListener("click", async (e) => {
  const card = e.target.closest(".mg-card"); if (!card) return;
  const g = card.dataset.group;
  if (e.target.matches("[data-mg-rename]")) {
    mgAskName(`Rename ${g}`, g, "Manager name", async (v) => {
      const r = await API_().rename_manager_group(g, v); if (!r.ok) return r.message; mgSay(r.message); loadManagerGroups(); });
  }
  if (e.target.matches("[data-mg-del]")) {
    const t = e.target.closest(".mg-row").dataset.terr;
    confirmModal("Remove territory", `Remove <b>${escapeHtml(t)}</b> from ${escapeHtml(g)}? It won't appear in any manager's report until it's added again.`, "Remove",
      () => mgDo(API_().delete_territory_group(t)), true);
  }
  if (e.target.matches("[data-mg-add]")) {
    const inp = card.querySelector(".mg-new-terr"); const t = inp.value.trim(); if (!t) { inp.focus(); return; }
    const model = (MG[g] && MG[g][0] && MG[g][0].model) || "Van";
    mgDo(API_().save_territory_group(t, g, model));
  }
});
document.getElementById("mg-groups").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.classList.contains("mg-new-terr")) e.target.closest(".mg-add").querySelector("[data-mg-add]").click();
});
document.getElementById("mg-add-group").addEventListener("click", () => {
  mgAskName("New manager group", "", "Manager name", async (v) => {
    if (MG[v]) return `${v} already exists — add territories in its card.`;
    MG[v] = []; closeModal(true);
    mgAskName(`First territory for ${v}`, "", "Territory (as in SFA) — moves it here if it's in another group", async (t) => {
      const r = await API_().save_territory_group(t, v, "Van"); if (!r.ok) return r.message; mgSay(r.message); loadManagerGroups(); });
    return null;
  });
});
document.getElementById("mg-import-btn").addEventListener("click", async () => {
  const el = document.getElementById("mg-result");
  el.innerHTML = "<p class='hint'>Waiting for file selection…</p>";
  const r = await window.pywebview.api.import_salespulse_database(true);
  el.innerHTML = `<p class="${r.ok ? 'hint' : 'error'}">${escapeHtml(r.message)}</p>`;
  if (r.ok) { loadManagerGroups(); loadReportSettings(); }
});

window.addEventListener("pywebviewready", () => {
  document.getElementById("dr-date").value = localToday();
});


// ---------------------------------------------------------------- Settings tabs
document.getElementById("st-tabs").addEventListener("click", (e) => {
  const t = e.target.dataset.tab; if (!t) return;
  document.querySelectorAll("#st-tabs .tab").forEach(b => b.classList.toggle("active", b.dataset.tab === t));
  ["sfa", "rules", "groups", "network", "notify", "look"].forEach(x => { const p = document.getElementById("st-panel-" + x); if (p) p.style.display = x === t ? "block" : "none"; });
  if (t === "network") loadDataUsage();
  if (t === "look" && window.loadAppearanceSettings) window.loadAppearanceSettings();
  if (t === "notify") loadNotifySettings();
});

// ---------------------------------------------------------------- Windows notifications
const NT_KEYS = { "nt-desktop": "notify_desktop", "nt-started": "notify_started", "nt-approval": "notify_approval",
                  "nt-finished": "notify_finished", "nt-failed": "notify_failed" };
async function loadNotifySettings() {
  if (typeof window.pywebview.api.get_desktop_notify !== "function") {
    document.getElementById("nt-msg").innerHTML = `<span class="error">Needs the latest backend files (api.py, desktop_notify.py) — replace them and restart Chimera.</span>`;
    return;
  }
  const r = await window.pywebview.api.get_desktop_notify();
  Object.entries(NT_KEYS).forEach(([id, k]) => { document.getElementById(id).checked = r.settings[k] === "1"; });
  document.getElementById("nt-kinds").style.opacity = r.settings.notify_desktop === "1" ? "" : ".45";
  if (!r.windows) document.getElementById("nt-msg").innerHTML = `<span class="hint">Notifications are shown on Windows only.</span>`;
  else if (r.last_error) document.getElementById("nt-msg").innerHTML = `<span class="error">${esc(r.last_error)}</span>`;
  const icon = { started: "▶", approval: "⏳", finished: "✓", failed: "!" };
  document.getElementById("nt-history").innerHTML = r.history.length ? `<table class="report-table"><tbody>${r.history.map(h => `
      <tr><td style="white-space:nowrap;">${esc(h.t)}</td><td>${icon[h.kind] || ""}</td><td><b>${esc(h.title)}</b><div class="hint" style="font-size:12px;">${esc(h.body)}</div></td></tr>`).join("")}</tbody></table>`
    : `<p class="hint">None yet in this session.</p>`;
}
Object.keys(NT_KEYS).forEach(id => document.getElementById(id).addEventListener("change", async () => {
  const vals = {}; Object.entries(NT_KEYS).forEach(([i, k]) => { vals[k] = document.getElementById(i).checked ? "1" : "0"; });
  const r = await window.pywebview.api.save_desktop_notify(vals);
  document.getElementById("nt-msg").innerHTML = `<span class="${r.ok ? "hint" : "error"}">${esc(r.ok ? "Saved." : r.message)}</span>`;
  document.getElementById("nt-kinds").style.opacity = vals.notify_desktop === "1" ? "" : ".45";
}));
document.getElementById("nt-test").addEventListener("click", async (e) => {
  e.target.disabled = true; document.getElementById("nt-msg").innerHTML = `<span class="spinner"></span> Sending…`;
  const r = await window.pywebview.api.test_desktop_notify();
  e.target.disabled = false;
  document.getElementById("nt-msg").innerHTML = `<span class="${r.ok ? "hint" : "error"}">${esc(r.message)}</span>`;
});

// ---------------------------------------------------------------- Network & Data
function fmtBytes(n) {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(n < 10485760 ? 2 : 1)} MB`;
  return `${(n / 1073741824).toFixed(2)} GB`;
}
function wtExplain() {
  const f = Number(document.getElementById("wt-factor").value || 1), p = Number(document.getElementById("wt-page").value || 60);
  const r = Number(document.getElementById("wt-retries").value || 0), up = Number(document.getElementById("wt-upload").value || 300);
  const a = Number(document.getElementById("wt-attempts").value || 1);
  const click = Math.round(6 * f), ld = Math.max(p, Math.round(30 * f));
  document.getElementById("wt-explain").textContent = `With these: a button gets ${click} s to appear (normally 6), a page gets ${ld} s to load`
    + (r ? ` (if it runs out: ${r === 1 ? "one more try" : r + " more tries"}, each twice as long)` : "")
    + `. WhatsApp waits up to ${Math.floor(up / 60)} min ${String(up % 60).padStart(2, "0")} s for uploads, and a chat that fails is tried `
    + (a > 1 ? `${a - 1} more time(s) after the other chats, on a reloaded WhatsApp Web.` : "only once.");
}
async function loadWaitTimes() {
  let s; try { s = (await window.pywebview.api.get_automation_overview()).settings; } catch (e) { return; }
  if (!s) return;
  document.getElementById("wt-factor").value = String(Number(s.wait_factor || 1));
  if (!document.getElementById("wt-factor").value) document.getElementById("wt-factor").value = "1";
  document.getElementById("wt-page").value = s.page_timeout_seconds || 60;
  document.getElementById("wt-retries").value = s.timeout_retries ?? "1";
  document.getElementById("wt-upload").value = s.wa_upload_wait_s || 300;
  document.getElementById("wt-attempts").value = s.wa_attempts || "3";
  wtExplain();
}
["wt-factor", "wt-page", "wt-retries", "wt-upload", "wt-attempts"].forEach(id => {
  const el = document.getElementById(id); if (el) el.addEventListener("input", wtExplain);
});
if (document.getElementById("wt-save")) document.getElementById("wt-save").addEventListener("click", async () => {
  const r = await window.pywebview.api.save_automation_settings({
    wait_factor: document.getElementById("wt-factor").value, page_timeout_seconds: document.getElementById("wt-page").value,
    timeout_retries: document.getElementById("wt-retries").value, wa_upload_wait_s: document.getElementById("wt-upload").value,
    wa_attempts: document.getElementById("wt-attempts").value });
  document.getElementById("wt-result").innerHTML = r.ok ? `<p class="hint">Saved — used from the next browser step of every process.</p>`
    : `<p class="error">${escapeHtml(r.message)}</p>`;
});

async function loadDataUsage() {
  loadWaitTimes();
  let u; try { u = await window.pywebview.api.get_data_usage(); } catch (e) { return; }
  document.getElementById("nd-saver").checked = !!u.data_saver;
  const set = (id, v, foot) => { document.getElementById(id).textContent = v; document.getElementById(id + "-foot").textContent = foot; };
  set("nd-last", fmtBytes(u.last_bytes), u.last_at ? u.last_at.replace("T", " ").slice(0, 16) : "no measured runs yet");
  set("nd-today", fmtBytes(u.today_bytes), `${u.today_runs} run(s)`);
  set("nd-week", fmtBytes(u.week_bytes), `${u.week_runs} run(s)`);
  const parts = [];
  if (u.avg_with_saver != null) parts.push(`saver on: ${fmtBytes(Math.round(u.avg_with_saver))}`);
  if (u.avg_without_saver != null) parts.push(`saver off: ${fmtBytes(Math.round(u.avg_without_saver))}`);
  const avg = u.week_runs ? Math.round(u.week_bytes / u.week_runs) : null;
  set("nd-avg", fmtBytes(avg), parts.join(" · ") || "last 7 days");
}
document.getElementById("nd-refresh").addEventListener("click", loadDataUsage);
document.getElementById("nd-saver").addEventListener("change", async (e) => {
  const on = e.target.checked;
  const r = await window.pywebview.api.save_automation_settings({ data_saver: on ? "1" : "0" });
  document.getElementById("nd-saver-result").innerHTML = r.ok
    ? `<p class="hint">Data saver ${on ? "on — the next SFA run skips images and fonts" : "off"}.</p>`
    : `<p class="error">${escapeHtml(r.message)}</p>`;
  if (!r.ok) e.target.checked = !on;
});


// ---------------------------------------------------------------- clipboard
async function copyText(text, btn) {
  let ok = false;
  if (!String(text || "").trim()) {                       // nothing saved for this run — say so instead of "Copied"
    if (btn) { const old = btn.dataset.label || btn.textContent; btn.dataset.label = old;
      btn.textContent = "Nothing to copy"; setTimeout(() => { btn.textContent = old; }, 2000); }
    return false;
  }
  try { await navigator.clipboard.writeText(text); ok = true; } catch (e) {}
  if (!ok) {
    try {
      const ta = document.createElement("textarea"); ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select(); ok = document.execCommand("copy"); ta.remove();
    } catch (e) {}
  }
  if (!ok) { try { ok = (await window.pywebview.api.copy_text(text)).ok; } catch (e) {} }
  if (btn) {
    const old = btn.dataset.label || btn.textContent; btn.dataset.label = old;
    btn.textContent = ok ? "Copied ✓" : "Couldn't copy"; setTimeout(() => { btn.textContent = old; }, 2000);
  }
  return ok;
}
// Any button with data-copy-log copies a run's log ("live" = the current / last run, or a run id).
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-copy-log]"); if (!b) return;
  const id = b.dataset.copyLog;
  const text = await window.pywebview.api.get_run_log_text(id === "live" ? null : Number(id));
  copyText(text, b);
});


// ---------------- Output style: one setting, saved as soon as it's changed ----------------
const STYLE_NAMES = { classic: "Classic", professional: "Professional", both: "Both" };
document.getElementById("rs-output_style").addEventListener("change", async (e) => {
  const r = await window.pywebview.api.save_report_settings({ output_style: e.target.value });
  document.getElementById("rs-result").innerHTML = `<p class="${r.ok ? 'hint' : 'error'}">${r.ok
    ? `Output style saved: ${STYLE_NAMES[e.target.value]}. Used by Daily Reports, scheduled runs and WhatsApp.` : escapeHtml(r.message)}</p>`;
  refreshStyleDefaultLabel();
});
async function refreshStyleDefaultLabel() {
  try {
    const s = await window.pywebview.api.get_report_settings();
    const opt = document.querySelector('#dr-style option[value=""]');
    if (opt) opt.textContent = `Default — ${STYLE_NAMES[s.output_style] || s.output_style} (from Settings)`;
  } catch (e) {}
}
window.addEventListener("pywebviewready", refreshStyleDefaultLabel);


// ---------------- Saved reports folder ----------------
async function openReportsFolder(which, btn) {
  let r; try { r = await window.pywebview.api.open_reports_folder(which); } catch (e) { r = { ok: false, message: String(e) }; }
  if (!r.ok) {
    openModal({ title: "Saved reports", body: `<div class="problem-box">${escapeHtml(r.message || "Couldn't open the folder.")}</div>`,
                footer: `<button class="btn-primary" onclick="closeModal()">OK</button>` });
    return;
  }
  const span = btn && btn.querySelector("span");   // short confirmation; Explorer may open behind Chimera
  if (span) { const t = span.dataset.label || span.textContent; span.dataset.label = t; span.textContent = "Opened in File Explorer ✓";
              clearTimeout(btn._t); btn._t = setTimeout(() => { span.textContent = t; }, 2200); }
}
function closeFolderMenu() { const m = document.getElementById("folder-menu"); if (m) m.remove(); }
document.addEventListener("click", async (e) => {
  const item = e.target.closest("[data-folder-pick]");
  if (item) { const btn = item.closest("#folder-menu")._btn; closeFolderMenu(); openReportsFolder(item.dataset.folderPick, btn); return; }
  const caret = e.target.closest("[data-folder-menu]");
  if (caret) {
    e.stopPropagation();
    if (document.getElementById("folder-menu")) { closeFolderMenu(); return; }
    let loc = {}; try { loc = await window.pywebview.api.reports_location(); } catch (err) {}
    const m = document.createElement("div"); m.id = "folder-menu"; m.className = "folder-menu";
    m._btn = caret.parentElement.querySelector(".btn-folder");
    m.innerHTML = `<button data-folder-pick="latest" ${loc.latest ? "" : "disabled"}><b>Newest saved reports</b>
        <span>${loc.latest ? escapeHtml(loc.latest_label) : "No saved reports yet"}</span></button>
      <button data-folder-pick="root"><b>All saved reports</b><span>${escapeHtml(loc.root || "")}</span></button>`;
    const r = caret.parentElement.getBoundingClientRect();
    m.style.top = `${r.bottom + 6}px`; m.style.right = `${Math.max(8, window.innerWidth - r.right)}px`;
    document.body.appendChild(m);
    return;
  }
  if (!e.target.closest("#folder-menu")) closeFolderMenu();
  const b = e.target.closest("[data-open-reports]"); if (!b) return;
  openReportsFolder(b.dataset.openReports, b);
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeFolderMenu(); });
window.addEventListener("scroll", closeFolderMenu, true);


// ---------------- Settings: save location ----------------
async function loadOutputFolder() {
  try {
    const loc = await window.pywebview.api.reports_location();
    document.getElementById("of-path").textContent = loc.root;
  } catch (e) {}
}
document.getElementById("of-choose").addEventListener("click", async () => {
  const r = await window.pywebview.api.choose_output_folder();
  if (r.cancelled) return;
  document.getElementById("of-result").innerHTML = `<p class="${r.ok ? "hint" : "error"}">${escapeHtml(r.message)}</p>`;
  loadOutputFolder();
});
document.getElementById("of-reset").addEventListener("click", async () => {
  const r = await window.pywebview.api.reset_output_folder();
  document.getElementById("of-result").innerHTML = `<p class="hint">${escapeHtml(r.message)}</p>`;
  loadOutputFolder();
});
document.getElementById("of-open").addEventListener("click", (e) => openReportsFolder("root", e.currentTarget));
