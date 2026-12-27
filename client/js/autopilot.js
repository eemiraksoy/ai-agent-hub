import { apiFetch, getModelDisplayLabel, stripModelParen } from "./api.js";
import { ensureActiveThread } from "./composer.js";
import { bindMultiAndScheduleEvents, renderActiveFeatureChips } from "./multi_schedule.js";
import { dispatchOsNotification } from "./notifications.js";
import {
  EFFORT_LABELS,
  escapeHtml,
  getProviderMeta,
  state,
} from "./state.js";

// ------------------------------------------------------------------
// Autopilot (Planla ve Faz Faz Yürüt) UI Controller
// ------------------------------------------------------------------
export const AP_LOAD_OPTIONS = [
  { id: "light", label: "Hafif" },
  { id: "medium", label: "Orta" },
  { id: "heavy", label: "Ağır" },
  { id: "critical", label: "Kritik" },
];

export const AP_STATUS_LABELS = {
  awaiting_approval: "⏳ Onay Bekliyor",
  running: "⚡ Çalışıyor",
  paused: "⏸️ Duraklatıldı",
  waiting_quota: "⏳ Kota Bekleniyor",
  completed: "✅ Tamamlandı",
  failed: "❌ Hata",
  cancelled: "✕ İptal",
};

export function showAutopilotNotification(title, body, threadId) {
  if (!state.notifyEnabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  if (!document.hidden && document.hasFocus()) return;
  dispatchOsNotification({
    title,
    body: String(body || "").slice(0, 140),
    tag: `relay-autopilot-${threadId || "global"}-${Date.now()}`,
    threadId: threadId || null,
    autoCloseMs: 0,
  });
}

export function pickClientModelForLoad(provider, load, isReview = false) {
  const cat = state.catalogs[provider] || { models: [], default_model: "" };
  const models = cat.models || [];
  const defModel = cat.default_model || (models[0]?.id || "");
  const findKw = (kws) => {
    for (const kw of kws) {
      const m = models.find((x) => String(x.id || "").toLowerCase().includes(kw));
      if (m) return m.id;
    }
    return null;
  };
  let chosen = defModel;
  let prefEff = ["medium", "low", "high"];
  if (provider === "gemini") {
    const lightM = findKw(["hydrogen", "flash", "lite"]) || defModel;
    const medM = findKw(["carbon", "pro"]) || defModel;
    const smartM = findKw(["neon", "ultra", "carbon"]) || defModel;
    chosen = isReview || load === "heavy" || load === "critical" ? smartM : load === "light" ? lightM : medM;
  } else if (provider === "claude") {
    const lightM = findKw(["haiku", "sonnet"]) || defModel;
    const smartM = findKw(["opus", "sonnet"]) || defModel;
    chosen = isReview || load === "heavy" || load === "critical" ? smartM : lightM;
  } else {
    const lightM = findKw(["mini", "nano", "spark"]) || defModel;
    const smartM = findKw(["astra", "codex", "5.4", "5.3"]) || defModel;
    chosen = isReview || load === "heavy" || load === "critical" ? smartM : load === "light" ? lightM : defModel;
  }
  if (isReview) prefEff = ["high", "medium", "xhigh"];
  else if (load === "light") prefEff = ["low", "medium"];
  else if (load === "heavy") prefEff = ["high", "medium", "xhigh"];
  else if (load === "critical") prefEff = ["xhigh", "high", "max", "medium"];

  const mObj = models.find((x) => x.id === chosen);
  const allowed = mObj?.efforts || [];
  let eff = null;
  if (allowed.length) {
    eff = prefEff.find((e) => allowed.includes(e)) || allowed[0];
  }
  return { model: chosen, effort: eff };
}

export function renderAutopilotConfigBar() {
  const toggleBtn = document.getElementById("btnToggleAutopilot");
  const cfgBar = document.getElementById("autopilotConfigBar");
  const chipsEl = document.getElementById("autopilotOrderChips");
  const sendBtn = document.getElementById("btnSend");
  const pctInp = document.getElementById("autopilotQuotaPct");
  const polSel = document.getElementById("autopilotQuotaPolicy");
  const revChk = document.getElementById("autopilotCrossReview");

  if (toggleBtn) toggleBtn.classList.toggle("active", state.autopilotMode);
  if (cfgBar) cfgBar.classList.toggle("hidden", !state.autopilotMode);
  if (sendBtn && !sendBtn.classList.contains("hidden")) {
    const isRunning = Boolean(state.activeThread && state.activeThreadIds.has(state.activeThread.id));
    if (!isRunning) {
      sendBtn.textContent = state.autopilotPlanning
        ? "⏳"
        : state.autopilotMode
        ? "🗺️ Planla"
        : "↑";
    }
  }
  if (pctInp) pctInp.value = String(state.autopilotQuotaThreshold || 10);
  if (polSel) polSel.value = state.autopilotQuotaPolicy || "handoff";
  renderActiveFeatureChips();
  if (revChk) revChk.checked = Boolean(state.autopilotCrossReview);

  // Sync Planner Provider / Model / Effort selectors
  const pProvSel = document.getElementById("autopilotPlannerProv");
  const pModSel = document.getElementById("autopilotPlannerModel");
  const pEffSel = document.getElementById("autopilotPlannerEffort");
  if (pProvSel) {
    pProvSel.value = state.autopilotPlannerProvider || "auto";
  }
  const effPlannerProv =
    state.autopilotPlannerProvider && state.autopilotPlannerProvider !== "auto"
      ? state.autopilotPlannerProvider
      : (state.autopilotOrder?.[0] || "codex");
  const pCat = state.catalogs[effPlannerProv] || { models: [] };
  const pModels = pCat.models || [];
  if (pModSel) {
    const rec = pickClientModelForLoad(effPlannerProv, "medium", false);
    const chosenM = pModels.some((m) => m.id === state.autopilotPlannerModel)
      ? state.autopilotPlannerModel
      : rec.model;
    state.autopilotPlannerModel = chosenM;
    pModSel.innerHTML = pModels.length
      ? pModels
          .map(
            (m) =>
              `<option value="${escapeHtml(m.id)}" ${m.id === chosenM ? "selected" : ""}>${escapeHtml(
                stripModelParen(m.label || m.id)
              )}</option>`
          )
          .join("")
      : `<option value="">Varsayılan</option>`;
    if (pEffSel) {
      const mObj = pModels.find((m) => m.id === chosenM);
      const effs = mObj?.efforts || [];
      if (effs.length) {
        const chosenE = effs.includes(state.autopilotPlannerEffort)
          ? state.autopilotPlannerEffort
          : rec.effort || effs[0];
        state.autopilotPlannerEffort = chosenE;
        pEffSel.innerHTML = effs
          .map(
            (ef) =>
              `<option value="${escapeHtml(ef)}" ${ef === chosenE ? "selected" : ""}>${escapeHtml(
                EFFORT_LABELS[ef] || ef
              )}</option>`
          )
          .join("");
        pEffSel.classList.remove("hidden");
      } else {
        state.autopilotPlannerEffort = "";
        pEffSel.innerHTML = "";
        pEffSel.classList.add("hidden");
      }
    }
  }

  if (chipsEl) {
    const order = Array.isArray(state.autopilotOrder) && state.autopilotOrder.length
      ? state.autopilotOrder
      : ["codex", "gemini", "claude"];
    chipsEl.innerHTML = order
      .map((pid, idx) => {
        const meta = getProviderMeta(pid, "chat");
        return `
          <span class="autopilot-order-chip">
            <span>${idx + 1}. ${meta.icon} ${escapeHtml(meta.label)}</span>
            ${idx > 0 ? `<button type="button" class="autopilot-order-btn" data-ap-move="${idx}" data-ap-dir="-1" title="Öne al">◀</button>` : ""}
            ${idx < order.length - 1 ? `<button type="button" class="autopilot-order-btn" data-ap-move="${idx}" data-ap-dir="1" title="Arkaya al">▶</button>` : ""}
          </span>
        `;
      })
      .join("");
  }
}

export async function loadThreadAutopilotPlan(threadId) {
  if (!threadId) {
    state.autopilotPlan = null;
    renderAutopilotPlanCard();
    return;
  }
  try {
    const data = await apiFetch(`/api/threads/${threadId}/autopilot`);
    state.autopilotPlan = data.plan || null;
  } catch (_e) {
    state.autopilotPlan = null;
  }
  renderAutopilotPlanCard();
}

export function updateAutopilotLiveActivity(text) {
  state.autopilotLiveActivity = text;
  const el = document.getElementById("apLiveActivityText");
  if (el) el.textContent = text;
}

export function syncAutopilotTickTimer() {
  const isRunning =
    state.autopilotPlan &&
    (state.autopilotPlan.status === "running" || state.autopilotPlan.status === "waiting_quota");
  if (isRunning && !state._autopilotTickTimer) {
    if (!state.autopilotPhaseStartedAt) state.autopilotPhaseStartedAt = Date.now();
    state._autopilotTickTimer = setInterval(() => {
      const timerEl = document.getElementById("apLiveTimer");
      if (timerEl && state.autopilotPhaseStartedAt) {
        const secs = Math.max(0, Math.floor((Date.now() - state.autopilotPhaseStartedAt) / 1000));
        const m = Math.floor(secs / 60);
        const s = secs % 60;
        timerEl.textContent = m > 0 ? `⏱️ ${m}dk ${s}sn` : `⏱️ ${s} sn`;
      }
    }, 1000);
  } else if (!isRunning && state._autopilotTickTimer) {
    clearInterval(state._autopilotTickTimer);
    state._autopilotTickTimer = null;
  }
}

export async function generateAutopilotPlanFromComposer(goalText, readyAtts = []) {
  if (state.autopilotPlanning) return false;
  const thread = await ensureActiveThread();
  state.autopilotPlanning = true;
  renderAutopilotConfigBar();
  const attIds = (readyAtts || []).map((a) => a.id).filter(Boolean);
  const attNote = attIds.length ? ` (${attIds.length} ekli dosya inceleniyor)` : "";
  const host = document.getElementById("autopilotPlanHost");
  if (host) {
    host.classList.remove("hidden");
    host.innerHTML = `
      <div class="autopilot-compact-pill-bar">
        <span><span class="streaming-pulse"></span> <b>🗺️ Plan Oluşturuluyor...</b> İş 3–5 kaba faza bölünüyor ve modeller atanıyor${escapeHtml(attNote)}...</span>
      </div>
    `;
  }
  try {
    const data = await apiFetch(`/api/threads/${thread.id}/autopilot/plan`, {
      method: "POST",
      body: {
        goal: goalText,
        attachment_ids: attIds,
        provider_order: state.autopilotOrder,
        quota_threshold: state.autopilotQuotaThreshold,
        quota_policy: state.autopilotQuotaPolicy,
        enable_cross_review: state.autopilotCrossReview,
        approval_policy: state.approvalPolicy,
        planner_provider:
          state.autopilotPlannerProvider && state.autopilotPlannerProvider !== "auto"
            ? state.autopilotPlannerProvider
            : null,
        planner_model: state.autopilotPlannerModel || null,
        planner_effort: state.autopilotPlannerEffort || null,
      },
    });
    state.autopilotPlan = data.plan;
    state.autopilotCollapsed = false;
    state.autopilotModalOpen = true; // Auto-open spacious Plan Window!
    renderAutopilotPlanCard();
    return true;
  } catch (err) {
    alert(`Plan oluşturma hatası: ${err.message}`);
    renderAutopilotPlanCard();
    return false;
  } finally {
    state.autopilotPlanning = false;
    renderAutopilotConfigBar();
  }
}

export async function saveAutopilotDraftChanges() {
  if (!state.autopilotPlan) return;
  try {
    const data = await apiFetch(`/api/autopilot/${state.autopilotPlan.id}`, {
      method: "PATCH",
      body: { phases: state.autopilotPlan.phases },
    });
    if (data.plan) state.autopilotPlan = data.plan;
  } catch (_e) {}
}

export function renderAutopilotPlanCard() {
  const bottomHost = document.getElementById("autopilotPlanHost");
  const liveHost = document.getElementById("autopilotLiveChatHost");
  const modal = document.getElementById("autopilotPlanModal");
  const modalBox = document.getElementById("autopilotPlanModalBox");
  const plan = state.autopilotPlan;

  if (!plan || (state.activeThread && plan.thread_id !== state.activeThread.id)) {
    if (bottomHost) {
      bottomHost.classList.add("hidden");
      bottomHost.innerHTML = "";
    }
    if (liveHost) {
      liveHost.classList.add("hidden");
      liveHost.innerHTML = "";
    }
    if (modal) modal.classList.add("hidden");
    state.autopilotModalOpen = false;
    syncAutopilotTickTimer();
    return;
  }

  const phases = plan.phases || [];
  const doneCount = phases.filter((p) => p.status === "completed" || p.status === "skipped").length;
  const pct = phases.length ? Math.round((doneCount / phases.length) * 100) : 0;
  const isEditable = plan.status === "awaiting_approval" || plan.status === "paused";
  const stLabel = AP_STATUS_LABELS[plan.status] || plan.status;

  // 1) Compact 1-line bar above composer ONLY for draft awaiting_approval (never cramps running view!)
  if (bottomHost) {
    if (plan.status === "awaiting_approval") {
      bottomHost.classList.remove("hidden");
      bottomHost.innerHTML = `
        <div class="autopilot-compact-pill-bar">
          <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;">
            <span class="autopilot-status-badge awaiting_approval">🗺️ Plan Hazır (${phases.length} faz)</span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary);">${escapeHtml(plan.goal)}</span>
          </div>
          <div style="display:flex;gap:6px;flex-shrink:0;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">📋 Planı Gör / Düzenle</button>
            <button type="button" class="btn btn-sm btn-primary" data-ap-action="start">🚀 Projeyi Başlat</button>
            <button type="button" class="btn btn-sm btn-danger" data-ap-action="delete">✕</button>
          </div>
        </div>
      `;
    } else {
      bottomHost.classList.add("hidden");
      bottomHost.innerHTML = "";
    }
  }

  // 2) Spacious Live Autopilot Dashboard INSIDE main chat area (when running / paused / waiting / completed / cancelled)
  if (liveHost) {
    if (plan.status !== "awaiting_approval") {
      liveHost.classList.remove("hidden");
      const activePhase = phases.find((p) => p.status === "running") || phases[plan.current_phase_idx || 0];
      const liveText =
        state.autopilotLiveActivity ||
        plan.status_note ||
        (activePhase ? `Faz ${activePhase.index}: ${activePhase.title}` : "Hazırlanıyor...");
      const elapsedSec = state.autopilotPhaseStartedAt
        ? Math.max(0, Math.floor((Date.now() - state.autopilotPhaseStartedAt) / 1000))
        : 0;

      const spotlightHtml =
        plan.status === "running" || plan.status === "waiting_quota"
          ? `
            <div class="autopilot-live-spotlight">
              <div class="autopilot-live-activity">
                <span class="streaming-pulse"></span>
                <span id="apLiveActivityText">${escapeHtml(liveText)}</span>
              </div>
              <span id="apLiveTimer" class="autopilot-live-timer">⏱️ ${elapsedSec} sn</span>
            </div>
          `
          : plan.status_note
          ? `<div class="autopilot-status-note" style="font-size:13px;padding:8px 14px;">${escapeHtml(plan.status_note)}</div>`
          : "";

      const livePhasesHtml = phases
        .map((p) => {
          const prov = p.provider || "codex";
          const curModel = p.model || "";
          const phaseIcon =
            p.status === "completed"
              ? "✅"
              : p.status === "running"
              ? "⚡"
              : p.status === "skipped"
              ? "⏭️"
              : p.status === "failed"
              ? "❌"
              : "⏳";
          const roleTag = p.is_review
            ? `<span class="mode-tag" style="background:rgba(168,85,247,0.2);color:#d8b4fe;">🔍 Kontrolcü</span>`
            : p.is_rework
            ? `<span class="mode-tag" style="background:rgba(251,146,60,0.2);color:#fdba74;">🔧 Düzeltme</span>`
            : "";
          const quotaPill =
            p.quota_before_pct != null || p.quota_after_pct != null || p.duration_sec != null
              ? `<span class="autopilot-quota-pill">5s Kota: ${
                  p.quota_before_pct != null ? "%" + p.quota_before_pct : "—"
                } → ${
                  p.quota_used_pct != null ? "-%" + p.quota_used_pct : "—"
                } → ${
                  p.quota_after_pct != null ? "%" + p.quota_after_pct : "—"
                }${p.duration_sec != null ? " • " + p.duration_sec + " sn" : ""}</span>`
              : "";
          const delivPreview = (p.deliverables || []).length
            ? `<div style="font-size:12px;color:var(--text-secondary);line-height:1.45;">📦 ${(p.deliverables || [])
                .map((d) => escapeHtml(d))
                .join(" • ")}</div>`
            : "";
          return `
            <div class="autopilot-live-phase-item ${escapeHtml(p.status)} ${p.is_review ? "is-review" : ""}">
              <div class="autopilot-phase-top">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                  <span>${phaseIcon} <b>Faz ${p.index} — ${escapeHtml(p.title || "")}</b></span>
                  ${roleTag}
                </div>
                <div class="autopilot-phase-meta">
                  <span class="ai-pill ${escapeHtml(prov)}" style="padding:2px 8px;font-size:11.5px;">${escapeHtml(
                    getProviderMeta(prov, "chat").label
                  )}</span>
                  <span class="mode-tag">${escapeHtml(getModelDisplayLabel(prov, curModel))}${
                    p.reasoning_effort ? " • " + escapeHtml(p.reasoning_effort) : ""
                  }</span>
                  ${quotaPill}
                </div>
              </div>
              ${delivPreview}
            </div>
          `;
        })
        .join("");

      let liveFooter = "";
      if (plan.status === "running" || plan.status === "waiting_quota") {
        liveFooter = `
          <span style="font-size:12.5px;color:var(--text-secondary);">İlerleme: <b>${doneCount}/${phases.length}</b> faz tamamlandı (%${pct})</span>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">📋 Planı Gör</button>
            <button type="button" class="btn btn-sm" data-ap-action="pause">⏸️ Duraklat</button>
            <button type="button" class="btn btn-sm" data-ap-action="skip">⏭️ Fazı Atla</button>
            <button type="button" class="btn btn-sm btn-danger" data-ap-action="cancel">■ İptal Et</button>
          </div>
        `;
      } else if (plan.status === "paused") {
        liveFooter = `
          <span style="font-size:12.5px;color:var(--text-secondary);">Plan duraklatıldı. Kalan fazları düzenleyip devam edebilirsiniz.</span>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">✏️ Planı Düzenle</button>
            <button type="button" class="btn btn-sm btn-primary" data-ap-action="start">▶ Kaldığı Yerden Devam Et</button>
            <button type="button" class="btn btn-sm" data-ap-action="skip">⏭️ Fazı Atla</button>
            <button type="button" class="btn btn-sm btn-danger" data-ap-action="cancel">✕ İptal</button>
          </div>
        `;
      } else {
        const qTotals = (plan.summary?.quota_by_provider || [])
          .map(
            (q) =>
              `${escapeHtml(q.label)}: ${q.start_pct != null ? "%" + q.start_pct : "—"} → -%${q.total_used_pct} → ${
                q.end_pct != null ? "%" + q.end_pct : "—"
              }`
          )
          .join(" | ");
        liveFooter = `
          <span style="font-size:12.5px;color:var(--text-secondary);">${qTotals || "Plan sonlandı."}</span>
          <div style="display:flex;gap:8px;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">📋 Detaylar</button>
            <button type="button" class="btn btn-sm" data-ap-action="delete">Kapat</button>
          </div>
        `;
      }

      liveHost.innerHTML = `
        <div class="autopilot-live-card">
          <div class="autopilot-plan-header" style="padding:11px 14px;">
            <div class="autopilot-plan-title-wrap">
              <span class="autopilot-status-badge ${escapeHtml(plan.status)}">${stLabel}</span>
              <span style="font-size:14px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(plan.goal)}">
                🗺️ ${escapeHtml(plan.goal)}
              </span>
            </div>
            <div style="display:flex;align-items:center;gap:8px;">
              <span style="font-size:12px;color:var(--text-muted);">${doneCount}/${phases.length} faz</span>
              <button type="button" class="btn btn-sm" data-ap-action="toggle_collapse">
                ${state.autopilotCollapsed ? "▾ Fazları Göster" : "▴ Daralt"}
              </button>
            </div>
          </div>
          <div class="autopilot-progress-track"><div class="autopilot-progress-fill" style="width:${pct}%"></div></div>
          ${spotlightHtml}
          ${state.autopilotCollapsed ? "" : `<div class="autopilot-live-phases">${livePhasesHtml}</div>`}
          <div class="autopilot-plan-footer" style="padding:10px 14px;">${liveFooter}</div>
        </div>
      `;
    } else {
      liveHost.classList.add("hidden");
      liveHost.innerHTML = "";
    }
  }

  // 3) Full-Size Spacious Plan Review & Edit Modal
  if (modal && modalBox) {
    if (state.autopilotModalOpen) {
      modal.classList.remove("hidden");
      const modalPhasesHtml = phases
        .map((p, idx) => {
          const prov = p.provider || "codex";
          const cat = state.catalogs[prov] || { models: [] };
          const models = cat.models || [];
          const curModel = p.model || (models[0]?.id || "");
          const mObj = models.find((x) => x.id === curModel);
          const efforts = mObj?.efforts || [];
          const phaseIcon =
            p.status === "completed" ? "✅" : p.status === "running" ? "⚡" : p.status === "skipped" ? "⏭️" : "⏳";
          const roleTag = p.is_review
            ? `<span class="mode-tag" style="background:rgba(168,85,247,0.22);color:#d8b4fe;font-size:12px;padding:3px 8px;">🔍 Çapraz AI Kontrolcüsü</span>`
            : p.is_rework
            ? `<span class="mode-tag" style="background:rgba(251,146,60,0.22);color:#fdba74;font-size:12px;padding:3px 8px;">🔧 Düzeltme Fazı</span>`
            : "";

          if (isEditable && p.status !== "completed" && p.status !== "skipped") {
            const provOpts = ["codex", "gemini", "claude"]
              .map(
                (pid) =>
                  `<option value="${pid}" ${pid === prov ? "selected" : ""}>${escapeHtml(
                    getProviderMeta(pid, "chat").label
                  )}</option>`
              )
              .join("");
            const loadOpts = AP_LOAD_OPTIONS.map(
              (lo) => `<option value="${lo.id}" ${lo.id === (p.load || "medium") ? "selected" : ""}>Yük: ${lo.label}</option>`
            ).join("");
            const modelOpts = models.length
              ? models
                  .map(
                    (m) =>
                      `<option value="${escapeHtml(m.id)}" ${m.id === curModel ? "selected" : ""}>${escapeHtml(
                        m.label || m.id
                      )}</option>`
                  )
                  .join("")
              : `<option value="${escapeHtml(curModel)}">${escapeHtml(curModel)}</option>`;
            const effOpts = efforts.length
              ? efforts
                  .map(
                    (ef) =>
                      `<option value="${escapeHtml(ef)}" ${ef === p.reasoning_effort ? "selected" : ""}>${escapeHtml(
                        EFFORT_LABELS[ef] || ef
                      )}</option>`
                  )
                  .join("")
              : `<option value="">Varsayılan</option>`;
            const delivText = (p.deliverables || []).join("\n");

            return `
              <div class="autopilot-modal-phase ${p.is_review ? "is-review" : ""} ${p.is_rework ? "is-rework" : ""}">
                <div class="autopilot-phase-top">
                  <div style="display:flex;align-items:center;gap:8px;flex:1;min-width:260px;">
                    <span style="font-size:15px;">${phaseIcon} <b>Faz ${p.index}</b></span>
                    <input type="text" class="autopilot-modal-title-input" data-ap-field="title" data-ap-idx="${idx}" value="${escapeHtml(p.title || "")}" />
                    ${roleTag}
                  </div>
                  <div class="autopilot-phase-controls">
                    <select class="autopilot-modal-select" data-ap-field="load" data-ap-idx="${idx}">${loadOpts}</select>
                    <select class="autopilot-modal-select" data-ap-field="provider" data-ap-idx="${idx}">${provOpts}</select>
                    <select class="autopilot-modal-select" data-ap-field="model" data-ap-idx="${idx}">${modelOpts}</select>
                    <select class="autopilot-modal-select" data-ap-field="reasoning_effort" data-ap-idx="${idx}">${effOpts}</select>
                    <button type="button" class="btn btn-sm btn-danger" data-ap-del="${idx}" title="Bu fazı sil">🗑️</button>
                  </div>
                </div>
                <div>
                  <div class="autopilot-modal-field-label">📝 Bu Fazda Yapılacaklar (İstediğiniz gibi düzenleyebilirsiniz):</div>
                  <textarea class="autopilot-modal-textarea" data-ap-field="description" data-ap-idx="${idx}" rows="3">${escapeHtml(p.description || "")}</textarea>
                </div>
                <div>
                  <div class="autopilot-modal-field-label">📦 Üretilecek / Kaydedilecek Çıktılar (her satıra bir madde):</div>
                  <textarea class="autopilot-modal-textarea" data-ap-field="deliverables" data-ap-idx="${idx}" rows="3" style="min-height:66px;">${escapeHtml(delivText)}</textarea>
                </div>
              </div>
            `;
          }

          return `
            <div class="autopilot-modal-phase ${p.is_review ? "is-review" : ""}">
              <div class="autopilot-phase-top">
                <div style="font-size:14.5px;">${phaseIcon} <b>Faz ${p.index} — ${escapeHtml(p.title || "")}</b> ${roleTag}</div>
                <div class="autopilot-phase-meta">
                  <span class="ai-pill ${escapeHtml(prov)}">${escapeHtml(getProviderMeta(prov, "chat").label)}</span>
                  <span class="mode-tag">${escapeHtml(getModelDisplayLabel(prov, curModel))}${
                    p.reasoning_effort ? " • " + escapeHtml(p.reasoning_effort) : ""
                  }</span>
                </div>
              </div>
              <div style="font-size:13.5px;line-height:1.55;color:var(--text-primary);white-space:pre-wrap;">${escapeHtml(p.description || "")}</div>
              ${
                (p.deliverables || []).length
                  ? `<ul style="margin:2px 0 0 18px;font-size:13px;color:var(--text-secondary);line-height:1.5;">${(
                      p.deliverables || []
                    )
                      .map((d) => `<li>${escapeHtml(d)}</li>`)
                      .join("")}</ul>`
                  : ""
              }
            </div>
          `;
        })
        .join("");

      const modalFooterHtml = isEditable
        ? `
          <div class="autopilot-revise-wrap">
            <input id="apReviseInput" type="text" class="autopilot-revise-input" style="padding:7px 10px;font-size:13px;" placeholder="Planı AI ile revize et (ör. 2. faza ses efektleri ve kayıt sistemi ekle)..." />
            <button type="button" class="btn btn-sm" data-ap-action="revise">↻ Planı Revize Et</button>
            <button type="button" class="btn btn-sm" data-ap-action="add_phase">+ Faz Ekle</button>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <button type="button" class="btn btn-sm" data-ap-action="close_modal">Kapat</button>
            <button type="button" class="btn btn-primary" data-ap-action="start" style="padding:8px 18px;font-size:13.5px;font-weight:700;">🚀 Projeyi Başlat</button>
          </div>
        `
        : `
          <span style="font-size:12.5px;color:var(--text-muted);">${doneCount}/${phases.length} faz tamamlandı (%${pct})</span>
          <button type="button" class="btn btn-sm btn-primary" data-ap-action="close_modal">Kapat</button>
        `;

      const planAtts = Array.isArray(plan.attachments) ? plan.attachments : [];
      const planAttChipsHtml = planAtts.length
        ? `<div style="display:flex;flex-wrap:wrap;gap:6px;padding:8px 18px;border-bottom:1px solid var(--border);background:var(--bg-surface-2, rgba(255,255,255,0.02));font-size:12px;align-items:center;">
            <span style="color:var(--text-muted);font-weight:600;">📎 Plana Dahil Edilen Dosyalar (${planAtts.length}):</span>
            ${planAtts.map((a) => `<span class="mode-tag" style="font-size:11.5px;">📄 ${escapeHtml(a.filename || "dosya")}</span>`).join("")}
          </div>`
        : "";

      modalBox.innerHTML = `
        <div class="autopilot-modal-header">
          <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;">
            <span class="autopilot-status-badge ${escapeHtml(plan.status)}" style="font-size:12px;">${stLabel}</span>
            <div style="min-width:0;">
              <div style="font-size:15px;font-weight:700;color:var(--text-primary);">🗺️ Otopilot Proje Planı</div>
              <div style="font-size:12.5px;color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(plan.goal)}</div>
            </div>
          </div>
          <button type="button" class="btn btn-sm" data-ap-action="close_modal">✕</button>
        </div>
        ${planAttChipsHtml}
        ${plan.status_note ? `<div class="autopilot-status-note" style="font-size:12.5px;padding:8px 18px;">${escapeHtml(plan.status_note)}</div>` : ""}
        <div class="autopilot-modal-body">${modalPhasesHtml}</div>
        <div class="autopilot-modal-footer">${modalFooterHtml}</div>
      `;
    } else {
      modal.classList.add("hidden");
    }
  }

  syncAutopilotTickTimer();
}

export function bindAutopilotEvents() {
  const toggleBtn = document.getElementById("btnToggleAutopilot");
  if (toggleBtn) {
    toggleBtn.onclick = () => {
      state.autopilotMode = !state.autopilotMode;
      renderAutopilotConfigBar();
    };
  }

  const chipsEl = document.getElementById("autopilotOrderChips");
  if (chipsEl) {
    chipsEl.onclick = (e) => {
      const btn = e.target.closest("[data-ap-move]");
      if (!btn) return;
      const idx = Number(btn.dataset.apMove);
      const dir = Number(btn.dataset.apDir);
      const next = [...state.autopilotOrder];
      const swapIdx = idx + dir;
      if (swapIdx >= 0 && swapIdx < next.length) {
        [next[idx], next[swapIdx]] = [next[swapIdx], next[idx]];
        state.autopilotOrder = next;
        localStorage.setItem("relay_autopilot_order", JSON.stringify(next));
        renderAutopilotConfigBar();
      }
    };
  }

  const pctInp = document.getElementById("autopilotQuotaPct");
  if (pctInp) {
    pctInp.onchange = () => {
      const v = Math.max(1, Math.min(50, Number(pctInp.value || 10)));
      state.autopilotQuotaThreshold = v;
      localStorage.setItem("relay_autopilot_quota_pct", String(v));
    };
  }

  const polSel = document.getElementById("autopilotQuotaPolicy");
  if (polSel) {
    polSel.onchange = () => {
      state.autopilotQuotaPolicy = polSel.value;
      localStorage.setItem("relay_autopilot_quota_policy", polSel.value);
    };
  }

  const revChk = document.getElementById("autopilotCrossReview");
  if (revChk) {
    revChk.onchange = () => {
      state.autopilotCrossReview = revChk.checked;
      localStorage.setItem("relay_autopilot_cross_review", revChk.checked ? "1" : "0");
    };
  }

  const pProvSel = document.getElementById("autopilotPlannerProv");
  const pModSel = document.getElementById("autopilotPlannerModel");
  const pEffSel = document.getElementById("autopilotPlannerEffort");
  if (pProvSel) {
    pProvSel.onchange = () => {
      state.autopilotPlannerProvider = pProvSel.value || "auto";
      state.autopilotPlannerModel = "";
      state.autopilotPlannerEffort = "";
      localStorage.setItem("relay_ap_planner_prov", state.autopilotPlannerProvider);
      localStorage.setItem("relay_ap_planner_model", "");
      localStorage.setItem("relay_ap_planner_effort", "");
      renderAutopilotConfigBar();
    };
  }
  if (pModSel) {
    pModSel.onchange = () => {
      state.autopilotPlannerModel = pModSel.value || "";
      state.autopilotPlannerEffort = "";
      localStorage.setItem("relay_ap_planner_model", state.autopilotPlannerModel);
      renderAutopilotConfigBar();
    };
  }
  if (pEffSel) {
    pEffSel.onchange = () => {
      state.autopilotPlannerEffort = pEffSel.value || "";
      localStorage.setItem("relay_ap_planner_effort", state.autopilotPlannerEffort);
    };
  }

  const handleApChange = async (e) => {
    const el = e.target.closest("[data-ap-field]");
    if (!el || !state.autopilotPlan) return;
    const idx = Number(el.dataset.apIdx);
    const field = el.dataset.apField;
    const phase = state.autopilotPlan.phases?.[idx];
    if (!phase) return;

    if (field === "deliverables") {
      phase.deliverables = el.value
        .split("\n")
        .map((s) => s.trim())
        .filter(Boolean);
    } else if (field === "provider") {
      phase.provider = el.value;
      const rec = pickClientModelForLoad(phase.provider, phase.load || "medium", Boolean(phase.is_review));
      phase.model = rec.model;
      phase.reasoning_effort = rec.effort;
      renderAutopilotPlanCard();
    } else if (field === "load") {
      phase.load = el.value;
      const rec = pickClientModelForLoad(phase.provider, phase.load, Boolean(phase.is_review));
      phase.model = rec.model;
      phase.reasoning_effort = rec.effort;
      renderAutopilotPlanCard();
    } else if (field === "model") {
      phase.model = el.value;
      const cat = state.catalogs[phase.provider] || { models: [] };
      const mObj = (cat.models || []).find((m) => m.id === phase.model);
      const effs = mObj?.efforts || [];
      if (effs.length && !effs.includes(phase.reasoning_effort)) {
        phase.reasoning_effort = mObj.default_effort || effs[0];
      } else if (!effs.length) {
        phase.reasoning_effort = null;
      }
      renderAutopilotPlanCard();
    } else {
      phase[field] = el.value;
    }
    await saveAutopilotDraftChanges();
  };

  const handleApClick = async (e) => {
    const delBtn = e.target.closest("[data-ap-del]");
    if (delBtn && state.autopilotPlan) {
      const idx = Number(delBtn.dataset.apDel);
      state.autopilotPlan.phases.splice(idx, 1);
      state.autopilotPlan.phases.forEach((p, i) => (p.index = i + 1));
      await saveAutopilotDraftChanges();
      renderAutopilotPlanCard();
      return;
    }

    const actBtn = e.target.closest("[data-ap-action]");
    if (!actBtn || !state.autopilotPlan) return;
    const act = actBtn.dataset.apAction;
    const pid = state.autopilotPlan.id;

    if (act === "open_modal") {
      state.autopilotModalOpen = true;
      renderAutopilotPlanCard();
    } else if (act === "close_modal") {
      state.autopilotModalOpen = false;
      renderAutopilotPlanCard();
    } else if (act === "toggle_collapse") {
      state.autopilotCollapsed = !state.autopilotCollapsed;
      renderAutopilotPlanCard();
    } else if (act === "add_phase") {
      const prov = state.autopilotOrder[0] || "codex";
      const rec = pickClientModelForLoad(prov, "medium", false);
      const revIdx = state.autopilotPlan.phases.findIndex((p) => p.is_review);
      const newPhase = {
        id: `ph-${Date.now().toString(36)}`,
        index: 1,
        title: "Yeni Faz",
        load: "medium",
        description: "",
        deliverables: [],
        acceptance_criteria: "",
        provider: prov,
        model: rec.model,
        reasoning_effort: rec.effort,
        is_review: false,
        is_rework: false,
        status: "pending",
      };
      if (revIdx >= 0) state.autopilotPlan.phases.splice(revIdx, 0, newPhase);
      else state.autopilotPlan.phases.push(newPhase);
      state.autopilotPlan.phases.forEach((p, i) => (p.index = i + 1));
      await saveAutopilotDraftChanges();
      renderAutopilotPlanCard();
    } else if (act === "revise") {
      const revInp = document.getElementById("apReviseInput");
      const note = revInp?.value.trim();
      if (!note) {
        alert("Lütfen revizyon notunuzu yazın.");
        return;
      }
      actBtn.disabled = true;
      actBtn.textContent = "⏳ Revize ediliyor...";
      try {
        const data = await apiFetch(`/api/autopilot/${pid}/revise`, {
          method: "POST",
          body: {
            revision_note: note,
            planner_provider:
              state.autopilotPlannerProvider && state.autopilotPlannerProvider !== "auto"
                ? state.autopilotPlannerProvider
                : null,
            planner_model: state.autopilotPlannerModel || null,
            planner_effort: state.autopilotPlannerEffort || null,
          },
        });
        state.autopilotPlan = data.plan;
        renderAutopilotPlanCard();
      } catch (err) {
        alert(`Revizyon hatası: ${err.message}`);
      }
    } else if (act === "start") {
      await saveAutopilotDraftChanges();
      state.autopilotModalOpen = false;
      state.autopilotMode = false;
      state.autopilotCollapsed = false;
      state.autopilotPhaseStartedAt = Date.now();
      state.autopilotLiveActivity = "🚀 Otopilot başlatıldı — kota kontrol ediliyor...";
      const data = await apiFetch(`/api/autopilot/${pid}/start`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotConfigBar();
      renderAutopilotPlanCard();
      const sc = document.getElementById("messagesScroll");
      if (sc) sc.scrollTop = 0;
    } else if (act === "pause") {
      const data = await apiFetch(`/api/autopilot/${pid}/pause`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotPlanCard();
    } else if (act === "skip") {
      const data = await apiFetch(`/api/autopilot/${pid}/skip`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotPlanCard();
    } else if (act === "cancel") {
      const data = await apiFetch(`/api/autopilot/${pid}/cancel`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotPlanCard();
    } else if (act === "delete") {
      await apiFetch(`/api/autopilot/${pid}`, { method: "DELETE" });
      state.autopilotPlan = null;
      state.autopilotModalOpen = false;
      renderAutopilotPlanCard();
    }
  };

  ["autopilotPlanHost", "autopilotPlanModalBox", "autopilotLiveChatHost"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) {
      node.onchange = handleApChange;
      node.onclick = handleApClick;
    }
  });
  const apModal = document.getElementById("autopilotPlanModal");
  if (apModal) {
    apModal.addEventListener("click", (e) => {
      if (e.target === apModal) {
        state.autopilotModalOpen = false;
        renderAutopilotPlanCard();
      }
    });
  }

  // Quota compact drawer toggle (for half-screen / narrow viewports)
  const btnToggleQuota = document.getElementById("btnToggleQuotaCompact");
  const quotaPanelEl = document.getElementById("quotaPanel");
  if (btnToggleQuota && quotaPanelEl) {
    btnToggleQuota.onclick = (e) => {
      e.stopPropagation();
      const exp = quotaPanelEl.classList.toggle("expanded");
      btnToggleQuota.textContent = exp ? "▴" : "▾";
    };
    const qHeader = quotaPanelEl.querySelector(".quota-panel-header");
    if (qHeader) {
      qHeader.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        if (window.innerWidth <= 1260) {
          const exp = quotaPanelEl.classList.toggle("expanded");
          btnToggleQuota.textContent = exp ? "▴" : "▾";
        }
      });
    }
  }

  renderAutopilotConfigBar();
  bindMultiAndScheduleEvents();
}
