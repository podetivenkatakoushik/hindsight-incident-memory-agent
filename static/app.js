const state = {
  scenarios: [],
  lastIncident: null,
  timelineEvents: [],
  timelineExpanded: false,
};

function $(id) {
  return document.getElementById(id);
}

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(message) {
  const toast = $("toast");
  toast.textContent = message;
  toast.style.display = "block";
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    toast.style.display = "none";
  }, 3500);
}

function setStatusText(text) {
  $("demo-status-text").textContent = text;
}

function toConciseBullets(summary, items = [], maxItems = 3) {
  const bullets = [];
  if (summary) {
    const firstSentence = summary.split(/(?<=[.!?])\s+/)[0] || summary;
    bullets.push(firstSentence.trim());
  }
  for (const item of items) {
    if (bullets.length >= maxItems) break;
    if (item && !bullets.includes(item)) {
      bullets.push(item);
    }
  }
  return bullets.slice(0, maxItems);
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Request failed (${resp.status})`);
  }
  return data;
}

async function loadHealth() {
  try {
    const data = await apiFetch("/api/health");
    $("bank-pill").textContent = `Bank: ${data.hindsight_bank_id}`;

    const hsPill = $("hindsight-pill");
    if (data.hindsight_reachable) {
      hsPill.textContent = "Hindsight: Connected";
      hsPill.className = "pill ok";
    } else {
      hsPill.textContent = "Hindsight: Unreachable";
      hsPill.className = "pill warn";
      hsPill.title = data.hindsight_error || "Check HINDSIGHT_BASE_URL";
    }

    const llmPill = $("llm-pill");
    if (data.llm_configured) {
      llmPill.textContent = `LLM: ${data.primary_model}`;
      llmPill.className = "pill ok";
    } else {
      llmPill.textContent = "LLM: Fallback Only (No API Key)";
      llmPill.className = "pill warn";
    }
  } catch (err) {
    showToast(`Health check failed: ${err.message}`);
  }
}

async function loadScenarios() {
  try {
    const data = await apiFetch("/api/scenarios");
    state.scenarios = data.scenarios || [];
    const select = $("scenario-select");
    select.innerHTML = "";
    state.scenarios.forEach((sc, index) => {
      const opt = document.createElement("option");
      opt.value = String(index);
      opt.textContent = sc.label;
      select.appendChild(opt);
    });
    select.addEventListener("change", () => {
      const sc = state.scenarios[Number(select.value)];
      if (sc) applyScenario(sc);
    });
    if (state.scenarios.length > 0 && !$("inc-title").value) {
      applyScenario(state.scenarios[0]);
    }
  } catch (err) {
    console.error("Failed loading scenarios", err);
  }
}

function applyScenario(sc) {
  const inc = sc.incident;
  const generatedId = `INC-${Math.random().toString(16).slice(2, 8).toUpperCase()}`;
  $("incident-id-badge").textContent = generatedId;
  $("inc-title").value = inc.title || "";
  $("inc-service").value = inc.affected_service || "";
  $("inc-severity").value = inc.severity || "SEV-1";
  $("inc-deploy").value = inc.deploy_version || "";
  $("inc-timestamp").value = new Date().toISOString();
  $("inc-logs").value = inc.error_logs || "";
  $("inc-context").value = inc.recent_context || "";
  $("res-id").value = generatedId;
  state.lastIncident = { ...inc, incident_id: generatedId };
}

function renderTimelineFeed() {
  const feed = $("timeline-feed");
  const toggleBtn = $("btn-toggle-timeline");
  const events = state.timelineEvents || [];

  if (events.length === 0) {
    toggleBtn.classList.add("hidden");
    feed.innerHTML = `<div class="muted">No events recorded yet. Run a triage or click <strong>Seed Demo History</strong>.</div>`;
    return;
  }

  const limit = 4;
  if (events.length > limit) {
    toggleBtn.classList.remove("hidden");
    toggleBtn.textContent = state.timelineExpanded ? "Show recent 4" : `Show all (${events.length})`;
  } else {
    toggleBtn.classList.add("hidden");
  }

  const visible = state.timelineExpanded ? events : events.slice(0, limit);
  feed.innerHTML = visible
    .map((ev) => {
      const typeColor =
        ev.event_type === "resolve" || ev.event_type === "seed"
          ? "ok"
          : ev.event_type === "reset"
          ? "err"
          : ev.event_type === "triage"
          ? "purple"
          : "";

      let scoreHtml = "";
      if (ev.specificity_score !== null && ev.specificity_score !== undefined) {
        const base = ev.baseline_specificity_score ?? 0;
        const delta = ev.specificity_score - base;
        scoreHtml = `<span class="pill ${delta > 10 ? "ok" : ""}">Specificity: ${base} → ${ev.specificity_score} (${delta >= 0 ? "+" : ""}${delta})</span>`;
      }

      return `
        <div class="timeline-item">
          <div class="hypothesis-top">
            <div>
              <span class="pill ${typeColor}">${escapeHtml(ev.event_type.toUpperCase())}</span>
              <strong style="margin-left: 6px;">${escapeHtml(ev.title)}</strong>
            </div>
            <span class="muted" style="font-size: 0.74rem; white-space: nowrap;">${escapeHtml(new Date(ev.timestamp).toLocaleTimeString())}</span>
          </div>
          <p class="muted" style="margin: 4px 0 6px;">${escapeHtml(ev.summary)}</p>
          <div style="display: flex; gap: 6px; flex-wrap: wrap;">
            ${ev.service ? `<span class="pill">${escapeHtml(ev.service)}</span>` : ""}
            ${ev.memories_count ? `<span class="pill">Memories: ${ev.memories_count}</span>` : ""}
            ${ev.model_used ? `<span class="pill">${escapeHtml(ev.model_used)}</span>` : ""}
            ${scoreHtml}
          </div>
        </div>
      `;
    })
    .join("");
}

async function loadTimeline() {
  try {
    const data = await apiFetch("/api/timeline");
    $("metric-retained").textContent = data.retained_memories_count;
    $("metric-triages").textContent = data.triage_runs_count;
    const gain = data.average_specificity_gain || 0;
    $("metric-gain").textContent = gain >= 0 ? `+${gain}` : `${gain}`;
    state.timelineEvents = data.events || [];
    renderTimelineFeed();
  } catch (err) {
    $("timeline-feed").innerHTML = `<div class="muted">Failed to load timeline: ${escapeHtml(err.message)}</div>`;
  }
}

function renderTriageResult(data) {
  $("triage-empty").classList.add("hidden");
  $("triage-results").classList.remove("hidden");

  $("res-model-pill").textContent = data.fallback_triggered
    ? `Model: ${data.model_used} (Auto-Failover)`
    : `Model: ${data.model_used}`;
  $("res-model-pill").className =
    data.fallback_triggered && data.model_used === "deterministic-fallback" ? "pill warn" : "pill purple";

  const memState = data.memory_influence.memory_bank_state;
  const statePill = $("res-memory-state-pill");
  if (memState === "memory_enriched") {
    statePill.textContent = `Hindsight: ${data.memory_influence.memories_recalled_count} recalled`;
    statePill.className = "pill ok";
  } else if (memState === "cold_empty") {
    statePill.textContent = "Cold Bank (0 recalled)";
    statePill.className = "pill warn";
  } else {
    statePill.textContent = "Hindsight Unavailable";
    statePill.className = "pill err";
  }

  if (data.llm_error_note) {
    $("llm-warning-banner").classList.remove("hidden");
    const isRateLimit = /429|rate.?limit/i.test(data.llm_error_note);
    $("llm-warning-text").textContent = isRateLimit
      ? `Transient rate limit (429) on primary model — routed cleanly to ${data.model_used}.`
      : data.llm_error_note;
  } else {
    $("llm-warning-banner").classList.add("hidden");
  }

  // Concise Before vs After panel (2-3 crisp bullets each)
  const mi = data.memory_influence;
  $("stateless-score-badge").textContent = `${mi.stateless_specificity_score}/100`;
  $("stateless-score-bar").style.width = `${mi.stateless_specificity_score}%`;
  const statelessTopHyp = data.stateless_diagnosis?.hypotheses?.[0]?.hypothesis;
  const statelessFirstStep = data.stateless_diagnosis?.remediation_checklist?.[0]?.action;
  const statelessBullets = toConciseBullets(
    mi.stateless_summary,
    [statelessTopHyp ? `Top guess: ${statelessTopHyp}` : "", statelessFirstStep ? `First step: ${statelessFirstStep}` : ""],
    3
  );
  $("stateless-bullets").innerHTML = statelessBullets.map((b) => `<li>${escapeHtml(b)}</li>`).join("");

  const deltaText = mi.specificity_delta >= 0 ? `+${mi.specificity_delta}` : `${mi.specificity_delta}`;
  $("enriched-score-badge").textContent = `${mi.memory_enriched_specificity_score}/100 (${deltaText})`;
  $("enriched-score-bar").style.width = `${mi.memory_enriched_specificity_score}%`;
  const enrichedBullets = toConciseBullets(
    mi.memory_enriched_summary,
    mi.key_differences || [],
    3
  );
  $("enriched-bullets").innerHTML = enrichedBullets.map((b) => `<li>${escapeHtml(b)}</li>`).join("");

  // Recalled memories + reflect + diff details
  $("key-differences-list").innerHTML = (mi.key_differences || [])
    .map((d) => `<li>${escapeHtml(d)}</li>`)
    .join("");
  $("recalled-summary-toggle").textContent = `Inspect Recalled Memories & Reflect Synthesis (${mi.memories_recalled_count})`;
  $("reflect-synthesis-text").textContent = mi.reflect_synthesis || "No Hindsight Reflect synthesis returned (bank may be empty).";
  $("recalled-memories-list").innerHTML =
    mi.recalled_memories && mi.recalled_memories.length > 0
      ? mi.recalled_memories
          .map(
            (m) => `
          <div class="memory-item">
            <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;">
              <span class="pill purple">${escapeHtml(m.fact_type)}</span>
              ${m.context ? `<span class="muted">${escapeHtml(m.context)}</span>` : ""}
            </div>
            <div style="font-size:0.82rem;">${escapeHtml(m.text)}</div>
          </div>`
          )
          .join("")
      : `<div class="muted">No prior memories matched in this bank.</div>`;

  // Pitfalls
  const pitfalls = data.diagnosis.pitfalls_to_avoid || [];
  if (pitfalls.length > 0) {
    $("pitfalls-box").classList.remove("hidden");
    $("pitfalls-list").innerHTML = pitfalls.map((p) => `<li>${escapeHtml(p)}</li>`).join("");
  } else {
    $("pitfalls-box").classList.add("hidden");
  }

  // Compact Ranked hypotheses (collapsible evidence)
  $("hypotheses-list").innerHTML = (data.diagnosis.hypotheses || [])
    .map((h) => {
      const pct = Math.round((h.confidence || 0) * 100);
      const ev = (h.supporting_evidence || []).map((e) => `<li>${escapeHtml(e)}</li>`).join("");
      return `
        <div class="hypothesis-item">
          <div class="hypothesis-top">
            <div>
              <strong>#${h.rank}: ${escapeHtml(h.hypothesis)}</strong>
              ${h.historical_match ? `<span class="pill ok" style="margin-left:6px;">${escapeHtml(h.historical_match)}</span>` : ""}
            </div>
            <span class="pill purple">${pct}%</span>
          </div>
          ${ev ? `<details class="inline-details"><summary>Evidence (${h.supporting_evidence.length})</summary><ul class="diff-list muted" style="margin-top:4px;">${ev}</ul></details>` : ""}
        </div>
      `;
    })
    .join("");

  // Compact Remediation checklist (collapsible command & rationale)
  $("checklist-list").innerHTML = (data.diagnosis.remediation_checklist || [])
    .map((step) => {
      const prioClass =
        step.priority === "immediate"
          ? "err"
          : step.priority === "avoid"
          ? "warn"
          : step.priority === "verify"
          ? "ok"
          : "purple";
      const hasDetails = Boolean(step.command_or_check || step.rationale);
      return `
        <div class="step-item">
          <div class="step-top">
            <strong>${step.step_number}. ${escapeHtml(step.action)}</strong>
            <span class="pill ${prioClass}">${escapeHtml(step.priority.toUpperCase())}</span>
          </div>
          ${
            hasDetails
              ? `<details class="inline-details">
                  <summary>Command &amp; rationale</summary>
                  ${step.command_or_check ? `<code class="code-chip">${escapeHtml(step.command_or_check)}</code>` : ""}
                  ${step.rationale ? `<div class="muted" style="margin-top:4px;">${escapeHtml(step.rationale)}</div>` : ""}
                </details>`
              : ""
          }
        </div>
      `;
    })
    .join("");

  // Sync resolution form ID
  $("res-id").value = data.incident.incident_id;
  state.lastIncident = data.incident;
}

// Event Listeners
$("triage-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("btn-triage");
  btn.disabled = true;
  btn.textContent = "Recalling Memory & Triaging...";
  setStatusText("Running Hindsight recall + reflect...");

  try {
    const incidentId = $("incident-id-badge").textContent.startsWith("INC-")
      ? $("incident-id-badge").textContent
      : `INC-${Math.random().toString(16).slice(2, 8).toUpperCase()}`;

    const payload = {
      incident_id: incidentId,
      title: $("inc-title").value.trim(),
      affected_service: $("inc-service").value.trim(),
      severity: $("inc-severity").value,
      deploy_version: $("inc-deploy").value.trim() || "unknown",
      timestamp: $("inc-timestamp").value.trim() || new Date().toISOString(),
      error_logs: $("inc-logs").value.trim(),
      recent_context: $("inc-context").value.trim(),
    };

    const result = await apiFetch("/api/triage", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderTriageResult(result);
    await loadTimeline();
    showToast(`Triage complete (${result.memory_influence.memories_recalled_count} memories recalled)`);
    setStatusText(`Triaged ${payload.affected_service} (${result.memory_influence.memory_bank_state})`);
  } catch (err) {
    showToast(`Triage failed: ${err.message}`);
    setStatusText(`Error: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Run Memory-Backed Triage";
  }
});

$("resolve-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("btn-resolve");
  btn.disabled = true;
  btn.textContent = "Retaining in Hindsight...";

  try {
    const failedLines = $("res-failed").value
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);

    const payload = {
      incident_id: $("res-id").value.trim() || `INC-${Date.now()}`,
      title: $("inc-title").value.trim() || "Resolved Incident",
      affected_service: $("inc-service").value.trim() || "unknown-service",
      severity: $("inc-severity").value || "SEV-2",
      deploy_version: $("inc-deploy").value.trim() || "unknown",
      error_logs: $("inc-logs").value.trim(),
      confirmed_root_cause: $("res-root-cause").value.trim(),
      applied_fix: $("res-fix").value.trim(),
      failed_attempts: failedLines,
      postmortem_note: $("res-note").value.trim(),
      time_to_resolve_minutes: parseInt($("res-ttr").value || "0", 10) || null,
    };

    const res = await apiFetch("/api/resolve", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    await loadTimeline();
    showToast(res.retained_to_hindsight ? `Retained ${res.incident_id} into Hindsight!` : "Saved locally (Hindsight error)");
    setStatusText(`Retained ${res.incident_id} in ${res.bank_id}`);
  } catch (err) {
    showToast(`Resolution failed: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Mark Resolved & Retain in Hindsight";
  }
});

$("btn-seed").addEventListener("click", async () => {
  const btn = $("btn-seed");
  btn.disabled = true;
  btn.textContent = "Seeding...";
  setStatusText("Seeding historical incidents...");
  try {
    const res = await apiFetch("/api/memory/seed", { method: "POST" });
    await loadTimeline();
    await loadHealth();
    showToast(`Seeded ${res.seeded_count} historical incidents.`);
    setStatusText(`Seeded ${res.seeded_count} incidents into ${res.bank_id}`);
  } catch (err) {
    showToast(`Seed failed: ${err.message}`);
    setStatusText(`Seed failed: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Seed Demo History";
  }
});

$("btn-reset").addEventListener("click", async () => {
  const btn = $("btn-reset");
  btn.disabled = true;
  btn.textContent = "Resetting...";
  setStatusText("Resetting Hindsight bank...");
  try {
    const res = await apiFetch("/api/memory/reset", { method: "POST" });
    $("triage-results").classList.add("hidden");
    $("triage-empty").classList.remove("hidden");
    await loadTimeline();
    await loadHealth();
    showToast(res.message);
    setStatusText(`Fresh bank ready (${res.bank_id})`);
  } catch (err) {
    showToast(`Reset failed: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Reset / Fresh Bank";
  }
});

$("btn-toggle-timeline").addEventListener("click", () => {
  state.timelineExpanded = !state.timelineExpanded;
  renderTimelineFeed();
});

$("btn-refresh-timeline").addEventListener("click", loadTimeline);

// Initialize
loadHealth();
loadScenarios();
loadTimeline();
