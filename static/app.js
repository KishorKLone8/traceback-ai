const state = {
  orgs: [],
  orgId: localStorage.getItem("tb_org_id") || "org_metro",
  user: JSON.parse(localStorage.getItem("tb_user") || "null") || {
    email: "judge@hackathon.dev",
    name: "Hackathon Evaluator",
    role: "admin",
  },
  geminiKey: sessionStorage.getItem("tb_gemini_key") || "",
  dashboard: null,
  invFilter: "all",
  activeTab: "overview",
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 4200);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function headersWithKey(extra = {}) {
  const h = { ...extra };
  if (state.geminiKey) h["X-Gemini-Key"] = state.geminiKey;
  return h;
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, {
    ...options,
    headers: headersWithKey(options.headers || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function currentOrg() {
  return state.orgs.find((o) => o.id === state.orgId) || state.orgs[0];
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
}

function updateAuthUI() {
  $("authLabel").textContent = `${state.user.email} (${state.user.role})`;
  localStorage.setItem("tb_user", JSON.stringify(state.user));
}

async function refreshEngineStatus() {
  try {
    const st = await apiFetch("/api/config/status");
    $("engineBadgeText").textContent = st.engine_mode;
  } catch {
    $("engineBadgeText").textContent = "Hybrid 4D Forensic Engine";
  }
}

async function loadOrgs() {
  state.orgs = await apiFetch("/api/orgs");
  const sel = $("orgSelect");
  sel.innerHTML = state.orgs
    .map((o) => `<option value="${o.id}">${escapeHtml(o.name)} — ${escapeHtml(o.sector)}</option>`)
    .join("");
  if (!state.orgs.some((o) => o.id === state.orgId) && state.orgs.length) {
    state.orgId = state.orgs[0].id;
  }
  sel.value = state.orgId;
  renderZoneMap();
}

async function loadDashboard() {
  const q = new URLSearchParams({
    org_id: state.orgId,
    viewer_email: state.user.role === "admin" ? "" : state.user.email,
  });
  // Still pass viewer_email for Blind-Vault unlock logic; for admin, also show org feed
  const url = `/api/dashboard?org_id=${encodeURIComponent(state.orgId)}&viewer_email=${encodeURIComponent(state.user.email)}`;
  state.dashboard = await apiFetch(url);
  renderDashboard();
}

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;

  $("tabMatchCount").textContent = String(d.matches.length);

  // KPIs
  const m = d.metrics;
  $("kpiGrid").innerHTML = [
    { label: "Total Reported Items", val: m.total_items, sub: `${m.lost_count} Lost • ${m.found_count} Found` },
    { label: "Autonomous 4D Matches", val: m.active_matches, sub: "Visual + Semantic + Geo + Time" },
    { label: "Verified / Recovered", val: m.verified_or_recovered, sub: "Blind-Vault Unlocked" },
    { label: "Impostors / Fraud Blocked", val: m.fraud_blocked, sub: "Zero-Leakage Guard" },
  ]
    .map(
      (k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-val">${k.val}</div>
        <div class="muted" style="font-size:0.78rem;margin-top:4px">${k.sub}</div>
      </div>`
    )
    .join("");

  // Agent Feed
  $("agentFeed").innerHTML = d.events.length
    ? d.events
        .map(
          (ev) => `
      <div class="event-row">
        <div class="event-top">
          <span class="event-agent">${escapeHtml(ev.agent_name)}</span>
          <span class="event-time">${new Date(ev.created_at).toLocaleString()}</span>
        </div>
        <div class="event-summary">${escapeHtml(ev.summary)}</div>
      </div>`
        )
        .join("")
    : `<p class="muted">No agent events yet in this workspace.</p>`;

  renderInventory();
  renderMatches();
  renderCustody();
  renderNotifications();
}

function renderInventory() {
  const items = (state.dashboard?.items || []).filter(
    (it) => state.invFilter === "all" || it.kind === state.invFilter
  );
  $("inventoryGrid").innerHTML = items.length
    ? items
        .map(
          (it) => `
      <div class="inv-card">
        ${
          it.image_url
            ? `<img class="inv-thumb" src="${it.image_url}" alt="${escapeHtml(it.title)}" />`
            : `<div class="inv-thumb" style="display:grid;place-items:center;font-size:0.7rem;color:var(--muted)">No Photo</div>`
        }
        <div>
          <div class="inv-meta">
            <span class="tag tag-${it.kind}">${it.kind}</span>
            ${it.blind_vault_locked ? '<span class="tag tag-found">Blind-Vault Sealed</span>' : ""}
            <span class="tag tag-verified">${escapeHtml(it.status)}</span>
          </div>
          <div style="font-weight:700;font-size:0.92rem">${escapeHtml(it.title)}</div>
          <div class="muted" style="font-size:0.8rem">${escapeHtml(it.location_name)} • ${new Date(it.event_time).toLocaleString()}</div>
        </div>
      </div>`
        )
        .join("")
    : `<p class="muted">No items matching filter.</p>`;
}

function renderMatches() {
  const matches = state.dashboard?.matches || [];
  if (!matches.length) {
    $("matchesList").innerHTML = `<div class="panel"><p class="muted">No autonomous matches in this workspace yet. Submit a Lost or Found report (or click <strong>Try Instant MacBook Match Demo</strong> on the Command Center) to trigger 4D matching!</p></div>`;
    return;
  }

  $("matchesList").innerHTML = matches
    .map((m) => {
      const r = m.reasoning || {};
      const ver = m.verification;
      const isPassed = ver && ver.status === "passed";
      const isLocked = ver && ver.status === "locked";

      let actionHtml = "";
      if (m.status === "recovered") {
        actionHtml = `<span class="tag tag-verified">RECOVERED &amp; CLOSED</span>`;
      } else if (isPassed) {
        actionHtml = `<button class="btn btn-emerald btn-sm" data-goto-custody="${m.id}">Verified! Custody Code: ${escapeHtml(ver.custody_code)}</button>`;
      } else if (isLocked) {
        actionHtml = `<span class="tag tag-blocked">Locked (Max Failed Attempts)</span>`;
      } else {
        actionHtml = `<button class="btn btn-primary btn-sm" onclick="openChallengeModal('${m.id}')">${ver ? "Resume" : "Verify Ownership"} (Blind-Vault)</button>`;
      }

      const tokens = (r.shared_semantic_tokens || [])
        .map((t) => `<span class="token-chip">${escapeHtml(t)}</span>`)
        .join("");

      return `
      <div class="match-card">
        <div class="match-top">
          <div>
            <span class="tag tag-${m.status === "verified" || m.status === "recovered" ? "verified" : "found"}">${escapeHtml(m.status)}</span>
            <strong style="margin-left:8px;font-size:1.02rem">${escapeHtml(r.verdict || "Match Candidate")}</strong>
          </div>
          <div style="display:flex;align-items:center;gap:10px">
            <span class="score-pill">${m.total_score}% Match</span>
            ${actionHtml}
          </div>
        </div>

        <div class="match-compare">
          <div class="item-side">
            ${m.lost_item.image_url ? `<img src="${m.lost_item.image_url}" alt="Lost item" />` : `<div class="upload-preview-box">No photo</div>`}
            <div>
              <div class="tag tag-lost" style="margin-bottom:4px">LOST REPORT</div>
              <div style="font-weight:700">${escapeHtml(m.lost_item.title)}</div>
              <div class="muted" style="font-size:0.82rem">${escapeHtml(m.lost_item.description)}</div>
              <div class="muted" style="font-size:0.78rem;margin-top:4px">📍 ${escapeHtml(m.lost_item.location_name)} • By ${escapeHtml(m.lost_item.reporter_email)}</div>
            </div>
          </div>

          <div class="item-side">
            ${m.found_item.image_url ? `<img src="${m.found_item.image_url}" alt="Found item" />` : `<div class="upload-preview-box">No photo</div>`}
            <div>
              <div class="tag tag-found" style="margin-bottom:4px">${m.found_item.blind_vault_locked ? "FOUND • BLIND-VAULT BLURRED" : "FOUND • UNLOCKED"}</div>
              <div style="font-weight:700">${escapeHtml(m.found_item.title)}</div>
              <div class="muted" style="font-size:0.82rem">${escapeHtml(m.found_item.description)}</div>
              <div class="muted" style="font-size:0.78rem;margin-top:4px">📍 ${escapeHtml(m.found_item.location_name)} • Marks: ${escapeHtml(m.found_item.distinguishing_marks)}</div>
            </div>
          </div>
        </div>

        <div class="dims-grid">
          ${[
            ["Visual Forensics", m.visual_score],
            ["Semantic NLP", m.semantic_score],
            ["Spatial Corridor", m.spatial_score],
            ["Temporal Causality", m.temporal_score],
          ]
            .map(
              ([lbl, val]) => `
            <div class="dim-box">
              <div class="dim-head"><span>${lbl}</span><strong>${val}%</strong></div>
              <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, val)}%"></div></div>
            </div>`
            )
            .join("")}
        </div>

        <div class="reason-row">
          <div>
            <span class="muted" style="font-size:0.8rem">Shared Signals:</span> ${tokens || '<span class="muted">Category &amp; visual alignment</span>'}
          </div>
          <div class="mono muted">
            Dist: ${r.distance_km ?? "?"} km • ΔTime: ${r.delta_hours ?? "?"}h ${r.temporal_inversion ? "• ⚠️ CAUSALITY INVERSION" : ""}
          </div>
        </div>
      </div>`;
    })
    .join("");

  document.querySelectorAll("[data-goto-custody]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab("custody"));
  });
}

function renderCustody() {
  const verified = (state.dashboard?.matches || []).filter(
    (m) => m.status === "verified" || m.status === "recovered"
  );
  if (!verified.length) {
    $("custodyList").innerHTML = `<div class="panel"><p class="muted">No ownership-verified items awaiting handoff yet. Pass an ownership challenge in the <strong>Matches &amp; Blind-Vault</strong> tab to issue a Custody Release Token.</p></div>`;
    return;
  }

  $("custodyList").innerHTML = verified
    .map((m) => {
      const ver = m.verification || {};
      const zone = ver.safe_zone || {};
      const isClosed = m.status === "recovered";
      return `
      <div class="custody-card">
        <div class="match-top">
          <div>
            <span class="tag tag-verified">${isClosed ? "RECOVERY COMPLETED" : "READY FOR SAFE HANDOFF"}</span>
            <strong style="margin-left:8px">${escapeHtml(m.found_item.title)}</strong>
          </div>
          <div class="code-box">${escapeHtml(ver.custody_code || "VERIFIED")}</div>
        </div>
        <div class="muted">
          <strong>Recommended Safe Exchange Hub:</strong> ${escapeHtml(zone.name || "Central Custody Desk")}
          (${escapeHtml(zone.hours || "Staffed")}) — ${escapeHtml(zone.instructions || "")}
        </div>
        <div class="muted">
          <strong>Claimant:</strong> ${escapeHtml(ver.claimant_email || m.lost_item.reporter_email)} •
          <strong>Finder:</strong> ${escapeHtml(m.found_item.reporter_email)} •
          <strong>AI Confidence:</strong> ${ver.confidence_score ?? 0}%
        </div>
        ${
          isClosed
            ? `<div class="tag tag-verified" style="width:fit-content">Chain-of-Custody Closed Successfully</div>`
            : `<div class="confirm-row">
                 <input type="text" id="codeInput_${m.id}" placeholder="Enter 6-digit token (e.g. ${escapeHtml(ver.custody_code)})" style="max-width:260px" />
                 <button class="btn btn-emerald btn-sm" onclick="confirmCustody('${m.id}')">Confirm Physical Handoff</button>
               </div>`
        }
      </div>`;
    })
    .join("");
}

function renderNotifications() {
  const notifs = state.dashboard?.notifications || [];
  const unread = notifs.filter((n) => !n.is_read).length;
  const badge = $("notifBadge");
  badge.textContent = String(unread);
  badge.classList.toggle("hidden", unread === 0);

  $("notifList").innerHTML = notifs.length
    ? notifs
        .map(
          (n) => `
      <div class="notif-item ${n.is_read ? "" : "unread"}">
        <div style="font-weight:700;font-size:0.88rem;margin-bottom:4px">${escapeHtml(n.title)}</div>
        <div class="muted" style="font-size:0.82rem">${escapeHtml(n.body)}</div>
        <div class="muted" style="font-size:0.72rem;margin-top:6px">${escapeHtml(n.user_email)} • ${new Date(n.created_at).toLocaleString()}</div>
      </div>`
        )
        .join("")
    : `<p class="muted">No notifications yet.</p>`;
}

// Interactive SVG Workspace Pin Map
function renderZoneMap() {
  const org = currentOrg();
  if (!org) return;
  const zones = org.safe_zones || [];
  const chips = $("zonePresetChips");
  chips.innerHTML = zones
    .map(
      (z, idx) =>
        `<button type="button" class="zone-chip ${idx === 0 ? "active" : ""}" data-zid="${z.id}" data-lat="${z.lat}" data-lng="${z.lng}" data-name="${escapeHtml(z.name)}">${escapeHtml(z.name)}</button>`
    )
    .join("");

  const selectZone = (z) => {
    $("itemZoneId").value = z.id;
    $("itemLat").value = z.lat;
    $("itemLng").value = z.lng;
    if (!$("itemLocation").value) $("itemLocation").value = z.name;
    $("coordReadout").textContent = `${Number(z.lat).toFixed(4)}, ${Number(z.lng).toFixed(4)}`;
    drawSvgMap(org, Number(z.lat), Number(z.lng));
  };

  chips.querySelectorAll(".zone-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      chips.querySelectorAll(".zone-chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("itemLocation").value = btn.dataset.name;
      selectZone({
        id: btn.dataset.zid,
        lat: Number(btn.dataset.lat),
        lng: Number(btn.dataset.lng),
        name: btn.dataset.name,
      });
    });
  });

  if (zones[0]) selectZone(zones[0]);

  $("zoneSvgMap").onclick = (e) => {
    const rect = $("zoneSvgMap").getBoundingClientRect();
    const nx = (e.clientX - rect.left) / rect.width;
    const ny = (e.clientY - rect.top) / rect.height;
    const lat = org.center_lat + (0.5 - ny) * 0.04;
    const lng = org.center_lng + (nx - 0.5) * 0.05;
    $("itemZoneId").value = "";
    $("itemLat").value = lat.toFixed(6);
    $("itemLng").value = lng.toFixed(6);
    $("coordReadout").textContent = `${lat.toFixed(4)}, ${lng.toFixed(4)}`;
    drawSvgMap(org, lat, lng);
  };
}

function drawSvgMap(org, selLat, selLng) {
  const svg = $("zoneSvgMap");
  const toXY = (lat, lng) => {
    const x = 250 + ((lng - org.center_lng) / 0.05) * 500;
    const y = 90 - ((lat - org.center_lat) / 0.04) * 180;
    return [Math.max(20, Math.min(480, x)), Math.max(20, Math.min(160, y))];
  };
  const zones = org.safe_zones || [];
  let lines = "";
  for (let i = 0; i < zones.length - 1; i++) {
    const [x1, y1] = toXY(zones[i].lat, zones[i].lng);
    const [x2, y2] = toXY(zones[i + 1].lat, zones[i + 1].lng);
    lines += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="rgba(56,189,248,0.28)" stroke-width="3" stroke-dasharray="6 4"/>`;
  }
  const zoneNodes = zones
    .map((z) => {
      const [x, y] = toXY(z.lat, z.lng);
      return `<g><circle cx="${x}" cy="${y}" r="7" fill="#0ea5e9" opacity="0.85"/><text x="${x + 10}" y="${y + 4}" fill="#94a3b8" font-size="10">${escapeHtml(z.name.split(" ")[0])}</text></g>`;
    })
    .join("");
  const [px, py] = toXY(selLat, selLng);
  svg.innerHTML = `
    <rect width="500" height="180" fill="#080f1e"/>
    ${lines}
    ${zoneNodes}
    <circle cx="${px}" cy="${py}" r="12" fill="rgba(245,158,11,0.25)"/>
    <circle cx="${px}" cy="${py}" r="6" fill="#f59e0b" stroke="#fff" stroke-width="2"/>
  `;
}

// Ownership Challenge Modal
window.openChallengeModal = async (matchId) => {
  const modal = $("challengeModal");
  const body = $("challengeModalBody");
  modal.classList.remove("hidden");
  body.innerHTML = `<p class="muted">Generating 3 non-leading Blind-Vault verification questions...</p>`;

  try {
    const ch = await apiFetch(
      `/api/matches/${matchId}/challenge?claimant_email=${encodeURIComponent(state.user.email)}`,
      { method: "POST" }
    );
    renderChallengeForm(matchId, ch);
  } catch (err) {
    body.innerHTML = `<p class="tag tag-blocked">${escapeHtml(err.message)}</p>`;
  }
};

function renderChallengeForm(matchId, ch) {
  const body = $("challengeModalBody");
  const qs = ch.questions || [];
  body.innerHTML = `
    <div class="muted">
      Answer these <strong>3 AI-generated forensic questions</strong> about hidden details of the found item.
      Attempts used: <strong>${ch.attempt_count} / ${ch.max_attempts}</strong>.
    </div>
    <form id="challengeForm" style="display:grid;gap:12px">
      ${qs
        .map(
          (q, idx) => `
        <label>
          <span>Q${idx + 1}. ${escapeHtml(q.question)}</span>
          <input type="text" class="challenge-ans" required placeholder="Type your specific answer..." />
        </label>`
        )
        .join("")}
      <button type="submit" class="btn btn-primary">Submit Ownership Proof</button>
    </form>
    <div id="challengeFeedback"></div>
  `;

  $("challengeForm").onsubmit = async (e) => {
    e.preventDefault();
    const answers = Array.from(document.querySelectorAll(".challenge-ans")).map((i) => i.value.trim());
    const fb = $("challengeFeedback");
    fb.innerHTML = `<p class="muted">Evaluating answers against Blind-Vault forensic markers...</p>`;
    try {
      const res = await apiFetch(`/api/matches/${matchId}/verify`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ claimant_email: state.user.email, answers }),
      });
      const ev = res.evaluation || {};
      const perQ = (ev.per_question || [])
        .map(
          (pq, idx) =>
            `<div class="event-row"><strong>Q${idx + 1}: ${pq.score}% (${escapeHtml(pq.verdict)})</strong> — <span class="muted">${escapeHtml(pq.note)}</span></div>`
        )
        .join("");

      if (res.status === "passed") {
        fb.innerHTML = `
          <div class="custody-card">
            <div style="font-weight:800;color:#6ee7b7">OWNERSHIP VERIFIED (${res.confidence_score}% Confidence)!</div>
            <div class="muted">${escapeHtml(ev.rationale || "")}</div>
            <div>Custody Release Token: <span class="code-box">${escapeHtml(res.custody_code)}</span></div>
            <div class="muted">Safe Exchange Desk: <strong>${escapeHtml(res.safe_zone?.name || "")}</strong></div>
            ${perQ}
          </div>`;
        showToast(`Verified! Blind-Vault unlocked. Token: ${res.custody_code}`);
      } else {
        fb.innerHTML = `
          <div class="event-row" style="border-color:var(--rose)">
            <strong style="color:#fda4af">Verification ${res.status.toUpperCase()} (${res.confidence_score}%)</strong>
            <div class="muted" style="margin:4px 0">${escapeHtml(ev.rationale || "")}</div>
            ${perQ}
          </div>`;
        showToast(`Verification ${res.status}: ${res.confidence_score}% confidence`);
      }
      await loadDashboard();
    } catch (err) {
      fb.innerHTML = `<p class="tag tag-blocked">${escapeHtml(err.message)}</p>`;
    }
  };
}

window.confirmCustody = async (matchId) => {
  const input = $(`codeInput_${matchId}`);
  const code = (input?.value || "").trim();
  if (!code) return showToast("Enter the 6-digit Custody Release Token.");
  try {
    await apiFetch(`/api/matches/${matchId}/recover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ custody_code: code, confirmed_by_email: state.user.email }),
    });
    showToast("Physical handoff confirmed! Item marked RECOVERED.");
    await loadDashboard();
  } catch (err) {
    showToast(err.message);
  }
};

function prefillMacbookScenario() {
  state.orgId = "org_campus";
  localStorage.setItem("tb_org_id", "org_campus");
  $("orgSelect").value = "org_campus";
  renderZoneMap();
  setReportKind("lost");
  $("itemTitle").value = "Silver Apple MacBook Pro 14";
  $("itemCategory").value = "laptop";
  $("itemBrand").value = "Apple";
  $("itemColor1").value = "silver";
  $("itemColor2").value = "blue";
  $("itemDesc").value = "Lost my silver ultrabook laptop in Student Union Room 204 after lab lecture.";
  $("itemMarks").value = "Cyan triangle sticker on top right lid; golden retriever lockscreen";
  $("itemLocation").value = "Student Union Room 204";
  switchTab("report");
  loadDashboard();
  showToast("Pre-filled Lost MacBook scenario! Click Submit to watch autonomous matching.");
}

function setReportKind(kind) {
  $("reportKind").value = kind;
  document.querySelectorAll(".kind-btn").forEach((b) => b.classList.toggle("active", b.dataset.kind === kind));
  $("hiddenNotesWrap").classList.toggle("hidden", kind !== "found");
}

function initEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.querySelectorAll("[data-goto]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.kind) setReportKind(btn.dataset.kind);
      switchTab(btn.dataset.goto);
    });
  });

  $("orgSelect").addEventListener("change", async (e) => {
    state.orgId = e.target.value;
    localStorage.setItem("tb_org_id", state.orgId);
    $("itemLocation").value = "";
    renderZoneMap();
    await loadDashboard();
  });

  document.querySelectorAll(".filter-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".filter-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.invFilter = chip.dataset.inv;
      renderInventory();
    });
  });

  document.querySelectorAll(".kind-btn").forEach((btn) => {
    btn.addEventListener("click", () => setReportKind(btn.dataset.kind));
  });

  $("itemImage").addEventListener("change", (e) => {
    const file = e.target.files[0];
    const box = $("uploadPreviewBox");
    if (!file) {
      box.innerHTML = `<span>No photo selected</span>`;
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      box.innerHTML = `<img src="${reader.result}" alt="Preview" />`;
    };
    reader.readAsDataURL(file);
  });

  $("reportForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("submitItemBtn");
    btn.disabled = true;
    btn.textContent = "Running Autonomous Forensic Agent...";
    try {
      const fd = new FormData();
      fd.append("org_id", state.orgId);
      fd.append("reporter_email", state.user.email);
      fd.append("reporter_name", state.user.name);
      fd.append("kind", $("reportKind").value);
      fd.append("title", $("itemTitle").value);
      fd.append("category", $("itemCategory").value);
      fd.append("brand", $("itemBrand").value);
      fd.append("primary_color", $("itemColor1").value);
      fd.append("secondary_color", $("itemColor2").value);
      fd.append("description", $("itemDesc").value);
      fd.append("distinguishing_marks", $("itemMarks").value);
      fd.append("hidden_forensic_notes", $("itemHiddenNotes").value);
      fd.append("location_name", $("itemLocation").value);
      fd.append("zone_id", $("itemZoneId").value);
      fd.append("lat", $("itemLat").value || "37.7795");
      fd.append("lng", $("itemLng").value || "-122.4140");
      if ($("itemTime").value) {
        fd.append("event_time", new Date($("itemTime").value).toISOString());
      }
      fd.append("time_uncertainty_hours", $("itemUncertainty").value || "2");
      const file = $("itemImage").files[0];
      if (file) fd.append("image", file);

      const res = await apiFetch("/api/items", { method: "POST", body: fd });
      const evHtml = (res.agent_events || [])
        .map((ev) => `<div class="event-row"><div class="event-agent">${escapeHtml(ev.agent_name)}</div><div class="event-summary">${escapeHtml(ev.summary)}</div></div>`)
        .join("");

      $("intakeResultBox").className = "";
      $("intakeResultBox").innerHTML = `
        <div style="display:grid;gap:10px">
          <div class="tag tag-verified" style="width:fit-content">Item Indexed: ${escapeHtml(res.item_id)}</div>
          <div><strong>Autonomous Matches Discovered: ${res.matches_found}</strong></div>
          ${evHtml}
          ${res.matches_found > 0 ? `<button class="btn btn-primary" onclick="switchTabFromResult()">View Matches &amp; Verify Ownership</button>` : ""}
        </div>`;
      window.switchTabFromResult = () => switchTab("matches");
      showToast(`Indexed! Found ${res.matches_found} autonomous match(es).`);
      await loadDashboard();
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Submit & Run Autonomous Agent";
    }
  });

  $("quickDemoBtn").addEventListener("click", prefillMacbookScenario);
  $("prefillMacbookBtn").addEventListener("click", prefillMacbookScenario);
  $("refreshBtn").addEventListener("click", loadDashboard);

  // Notifications Drawer
  $("notifBtn").addEventListener("click", () => $("notifDrawer").classList.toggle("hidden"));
  $("closeNotifBtn").addEventListener("click", () => $("notifDrawer").classList.add("hidden"));
  $("markAllReadBtn").addEventListener("click", async () => {
    await apiFetch(`/api/notifications/read-all?org_id=${encodeURIComponent(state.orgId)}&user_email=${encodeURIComponent(state.user.email)}`, { method: "POST" });
    await loadDashboard();
  });

  // Modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.closeModal).classList.add("hidden"));
  });

  $("authBtn").addEventListener("click", () => {
    $("loginEmail").value = state.user.email;
    $("loginName").value = state.user.name;
    $("loginRole").value = state.user.role;
    $("authModal").classList.remove("hidden");
  });

  document.querySelectorAll("[data-quick-email]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("loginEmail").value = btn.dataset.quickEmail;
      $("loginName").value = btn.dataset.quickName;
    });
  });

  $("authForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: $("loginEmail").value,
          name: $("loginName").value,
          role: $("loginRole").value,
          org_id: state.orgId,
          webhook_url: $("loginWebhook").value,
        }),
      });
      state.user = res.user;
      updateAuthUI();
      $("authModal").classList.add("hidden");
      showToast(`Signed in as ${state.user.email}`);
      await loadDashboard();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("engineBadge").addEventListener("click", () => {
    $("geminiKeyInput").value = state.geminiKey;
    $("engineModal").classList.remove("hidden");
  });
  $("saveGeminiKeyBtn").addEventListener("click", async () => {
    state.geminiKey = $("geminiKeyInput").value.trim();
    sessionStorage.setItem("tb_gemini_key", state.geminiKey);
    $("engineModal").classList.add("hidden");
    await refreshEngineStatus();
    showToast(state.geminiKey ? "Gemini session key applied." : "Switched to built-in Hybrid Engine.");
  });
  $("clearGeminiKeyBtn").addEventListener("click", async () => {
    state.geminiKey = "";
    sessionStorage.removeItem("tb_gemini_key");
    $("geminiKeyInput").value = "";
    $("engineModal").classList.add("hidden");
    await refreshEngineStatus();
    showToast("Using built-in Hybrid 4D Forensic Engine.");
  });

  // Benchmark Lab
  $("runBenchmarkBtn").addEventListener("click", async () => {
    const btn = $("runBenchmarkBtn");
    btn.disabled = true;
    btn.textContent = "Running 8 Live Tests...";
    try {
      const res = await apiFetch("/api/benchmark/run", { method: "POST" });
      $("benchmarkSummary").classList.remove("hidden");
      $("benchmarkSummary").innerHTML = `
        <div class="kpi-card"><div class="kpi-label">Test Cases Run</div><div class="kpi-val">${res.total_cases}</div></div>
        <div class="kpi-card"><div class="kpi-label">Cases Passed</div><div class="kpi-val" style="color:var(--emerald)">${res.passed_cases} / ${res.total_cases}</div></div>
        <div class="kpi-card"><div class="kpi-label">Forensic Accuracy</div><div class="kpi-val" style="color:var(--cyan)">${res.accuracy_percent}%</div></div>
      `;
      $("benchmarkCases").innerHTML = res.cases
        .map(
          (c) => `
        <div class="bench-row">
          <div>
            <div style="font-weight:700">${escapeHtml(c.name)}</div>
            <div class="muted" style="font-size:0.82rem">Expected: ${escapeHtml(c.expected)} • Actual: <strong>${escapeHtml(c.actual)}</strong></div>
          </div>
          <span class="tag ${c.passed ? "tag-verified" : "tag-blocked"}">${c.passed ? "PASS" : "FAIL"}</span>
        </div>`
        )
        .join("");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Live 8-Case Benchmark";
    }
  });
}

(async function bootstrap() {
  updateAuthUI();
  initEvents();
  await Promise.all([loadOrgs(), refreshEngineStatus()]);
  await loadDashboard();
})();
