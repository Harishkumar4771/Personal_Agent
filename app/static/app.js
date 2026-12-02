const state = {
  dashboard: null,
};

function showToast(message) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 3500);
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function tierBadge(tier) {
  if (tier === "BLOCKED") return `<span class="pill pill-red">BLOCKED</span>`;
  if (tier === "T3_HIGH_RISK") return `<span class="pill pill-amber">T3 · HIGH RISK (HITL)</span>`;
  if (tier === "T2_MUTATE_LOW") return `<span class="pill pill-sky">T2 · LOW RISK</span>`;
  return `<span class="pill pill-slate">${escapeHtml(tier)}</span>`;
}

function statusBadge(status) {
  if (status === "executed") return `<span class="pill pill-green">EXECUTED</span>`;
  if (status === "rejected") return `<span class="pill pill-slate">REJECTED</span>`;
  if (status === "blocked") return `<span class="pill pill-red">BLOCKED BY POLICY</span>`;
  return `<span class="pill pill-amber">AWAITING SIGN-OFF</span>`;
}

async function fetchStatus() {
  const res = await fetch("/api/status");
  const data = await res.json();
  const container = document.getElementById("status-pills");
  container.innerHTML = `
    <span class="pill pill-sky">${data.demo_mode ? "DEMO SANDBOX" : "LIVE MODE"}</span>
    <span class="pill pill-slate">DB: ${escapeHtml(data.storage_backend)}</span>
    <span class="pill ${data.gemini_enabled ? "pill-green" : "pill-slate"}">
      ${data.gemini_enabled ? "Gemini Active" : "Deterministic Fallback"}
    </span>
    <span class="pill pill-slate">Cap: $${data.max_single_payment_usd}/tx</span>
  `;
}

function renderDashboard(data) {
  state.dashboard = data;
  const { brief, intents, traces, vault, audit } = data;

  document.getElementById("brief-headline").textContent = brief.headline;
  document.getElementById("kpi-triaged").textContent = brief.items_triaged;
  document.getElementById("kpi-refunds").textContent = `$${brief.recoverable_refunds_usd.toFixed(0)}`;
  document.getElementById("kpi-blocked").textContent = brief.threats_or_anomalies_blocked;
  document.getElementById("kpi-saved").textContent = `${brief.estimated_minutes_saved}m`;
  document.getElementById("pending-badge").textContent = `${brief.pending_approvals} Pending`;

  // Render Intents
  const intentList = document.getElementById("intent-list");
  intentList.innerHTML = intents
    .map((intent) => {
      const cardClass =
        intent.status === "blocked"
          ? "intent-card is-blocked"
          : intent.status === "executed"
          ? "intent-card is-executed"
          : "intent-card";

      const riskHtml =
        intent.risk_reasons && intent.risk_reasons.length
          ? `<div class="risk-box">
               <strong>PolicyEngine Flags:</strong>
               <ul>${intent.risk_reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}</ul>
             </div>`
          : "";

      const artifactHtml = intent.preview_artifact_path
        ? `<div class="artifact-preview">
             <img src="${escapeHtml(intent.preview_artifact_path)}" alt="Form pre-submit preview" />
           </div>`
        : "";

      let actionsHtml = "";
      if (intent.status === "pending") {
        actionsHtml = `
          <button class="btn btn-approve" onclick="decideIntent('${intent.intent_id}', 'approve')">Approve &amp; Execute</button>
          <button class="btn btn-reject" onclick="decideIntent('${intent.intent_id}', 'reject')">Hold / Reject</button>
        `;
      } else if (intent.status === "executed") {
        actionsHtml = `
          <button class="btn btn-ghost" onclick="decideIntent('${intent.intent_id}', 'approve')">
            Test Idempotency (Retry)
          </button>
        `;
      }

      return `
        <article class="${cardClass}">
          <div class="intent-top">
            <div class="intent-badges">
              ${tierBadge(intent.tier)}
              <span class="pill pill-slate">${escapeHtml(intent.agent_name)}</span>
            </div>
            ${statusBadge(intent.status)}
          </div>
          <h3>${escapeHtml(intent.title)}</h3>
          <p class="intent-summary">${escapeHtml(intent.summary)}</p>
          ${riskHtml}
          ${artifactHtml}
          <div class="payload-box">
            <div><strong>idempotency_key:</strong> ${escapeHtml(intent.idempotency_key)}</div>
            <div><strong>masked_payload:</strong> ${escapeHtml(JSON.stringify(intent.payload_preview))}</div>
          </div>
          <div class="intent-actions">${actionsHtml}</div>
        </article>
      `;
    })
    .join("");

  // Render Traces
  document.getElementById("trace-list").innerHTML = traces
    .map(
      (t) => `
      <div class="trace-item">
        <div class="trace-head">
          <strong>${escapeHtml(t.agent_name)} — ${escapeHtml(t.step)}</strong>
          ${t.tier ? tierBadge(t.tier) : ""}
        </div>
        <div>${escapeHtml(t.detail)}</div>
        ${
          t.llm_context_preview
            ? `<div class="llm-box"><strong>LLM Context (Redacted):</strong> ${escapeHtml(t.llm_context_preview)}</div>`
            : ""
        }
      </div>
    `
    )
    .join("");

  // Render Vault
  document.getElementById("vault-list").innerHTML = vault
    .map(
      (v) => `
      <div class="vault-item">
        <div>
          <div><strong>${escapeHtml(v.key_name)}</strong></div>
          <div class="vault-token">Token: ${escapeHtml(v.token)}</div>
        </div>
        <div class="vault-masked">${escapeHtml(v.masked_preview)}</div>
      </div>
    `
    )
    .join("");

  // Render Audit Log
  document.getElementById("audit-list").innerHTML = audit
    .map(
      (a) => `
      <div class="audit-item">
        <div class="trace-head">
          <strong>${escapeHtml(a.agent_name)} · ${escapeHtml(a.action_type)}</strong>
          <span class="pill pill-slate">${escapeHtml(a.approval_status)}</span>
        </div>
        <div>${escapeHtml(a.result_summary)}</div>
        <div class="muted small">hash=${escapeHtml(a.inputs_hash)} · tier=${escapeHtml(a.tier)}</div>
      </div>
    `
    )
    .join("");
}

async function loadDashboard() {
  const res = await fetch("/api/dashboard");
  const data = await res.json();
  renderDashboard(data);
}

async function decideIntent(intentId, decision) {
  const res = await fetch(`/api/approvals/${intentId}/decide`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision }),
  });
  const payload = await res.json();
  if (!res.ok) {
    showToast(`Guardrail: ${payload.detail}`);
  } else {
    showToast(
      decision === "approve"
        ? `Executed safely & logged to Audit Trail.`
        : `Held/Rejected & logged to Audit Trail.`
    );
  }
  await loadDashboard();
}

document.getElementById("btn-triage").addEventListener("click", async () => {
  const res = await fetch("/api/triage/run", { method: "POST" });
  renderDashboard(await res.json());
  showToast("Morning Triage completed.");
});

document.getElementById("btn-reset").addEventListener("click", async () => {
  const res = await fetch("/api/demo/reset", { method: "POST" });
  renderDashboard(await res.json());
  showToast("Demo environment reset & re-triaged.");
});

document.getElementById("vault-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const keyName = document.getElementById("vault-key").value;
  const rawValue = document.getElementById("vault-val").value;
  const res = await fetch("/api/vault", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key_name: keyName, raw_value: rawValue }),
  });
  if (res.ok) {
    document.getElementById("vault-key").value = "";
    document.getElementById("vault-val").value = "";
    await loadDashboard();
    showToast(`Encrypted '${keyName.toUpperCase()}' in PII Vault.`);
  }
});

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

window.decideIntent = decideIntent;
fetchStatus().then(loadDashboard);
