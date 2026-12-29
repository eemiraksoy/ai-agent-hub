import { apiFetch } from "./api.js";
import { renderAutopilotConfigBar } from "./autopilot.js";
import { EFFORT_LABELS, escapeHtml, getProviderMeta, state } from "./state.js";

// ------------------------------------------------------------------
// Multi-Send (Çoklu Gönder) & Scheduled Tasks (Zamanlamalı Görev)
// ------------------------------------------------------------------
export function toLocalDatetimeInputValue(dateObj) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}T${pad(
    dateObj.getHours()
  )}:${pad(dateObj.getMinutes())}`;
}

export function renderMultiSendBar() {
  const multiBar = document.getElementById("multiSendBar");
  if (!multiBar) return;
  const provOrder = [
    { id: "gemini", icon: "✦", label: "Gemini" },
    { id: "claude", icon: "◈", label: "Claude" },
    { id: "codex", icon: "◉", label: "ChatGPT" },
  ];
  const selectedSet = new Set(state.multiSendProviders || []);

  const slotsHtml = provOrder
    .map((p) => {
      const checked = selectedSet.has(p.id);
      const cat = state.catalogs?.[p.id] || { models: [], default_model: "", default_effort: "medium" };
      const models = cat.models || [];
      const pref = state.providerPrefs?.[p.id] || {};
      const curModelId =
        pref.model && models.some((m) => m.id === pref.model)
          ? pref.model
          : cat.default_model || models[0]?.id || "";
      const modelObj = models.find((m) => m.id === curModelId) || models[0] || null;
      const efforts = modelObj?.efforts || [];
      const curEffort =
        pref.effort && efforts.includes(pref.effort)
          ? pref.effort
          : modelObj?.default_effort || cat.default_effort || efforts[0] || "";

      // Ensure providerPrefs stays synced with resolved defaults
      if (curModelId) {
        state.providerPrefs[p.id] = { model: curModelId, effort: curEffort || null };
      }

      const modelOpts = models
        .map(
          (m) =>
            `<option value="${escapeHtml(m.id)}" ${m.id === curModelId ? "selected" : ""}>${escapeHtml(
              m.label || m.id
            )}</option>`
        )
        .join("");

      const effortOpts = efforts
        .map((e) => {
          const lbl = String(EFFORT_LABELS[e] || e).replace(/^🧠\s*/, "");
          return `<option value="${escapeHtml(e)}" ${e === curEffort ? "selected" : ""}>🧠 ${escapeHtml(
            lbl
          )}</option>`;
        })
        .join("");

      return `
        <div class="multi-ai-slot ${checked ? "" : "is-off"}" data-mp-slot="${p.id}">
          <label class="multi-ai-check" data-mp="${p.id}">
            <input type="checkbox" value="${p.id}" ${checked ? "checked" : ""} />
            <span>${p.icon} ${p.label}</span>
          </label>
          <select class="multi-ai-select" data-mp-model="${p.id}" title="${p.label} modeli" ${
            checked ? "" : "disabled"
          }>${modelOpts}</select>
          ${
            efforts.length
              ? `<select class="multi-ai-select multi-ai-effort" data-mp-effort="${p.id}" title="${p.label} düşünme seviyesi" ${
                  checked ? "" : "disabled"
                }>${effortOpts}</select>`
              : ""
          }
        </div>
      `;
    })
    .join("");

  multiBar.innerHTML = `
    <div class="multi-send-head">
      <span class="autopilot-cfg-label">🔀 Aynı anda gönder (her AI için model & düşünme seç):</span>
      <span class="multi-send-hint">Paralel cevaplar; sonraki AI hepsini görür.</span>
    </div>
    <div class="multi-send-slots">${slotsHtml}</div>
  `;
}

export function renderFeatureBars() {
  const btnMulti = document.getElementById("btnToggleMultiSend");
  const multiBar = document.getElementById("multiSendBar");
  const btnSched = document.getElementById("btnToggleSchedule");
  const schedBar = document.getElementById("scheduleConfigBar");
  const sendBtn = document.getElementById("btnSend");

  if (btnMulti) btnMulti.classList.toggle("active", Boolean(state.multiSendMode));
  if (multiBar) {
    multiBar.classList.toggle("hidden", !state.multiSendMode);
    if (state.multiSendMode) renderMultiSendBar();
  }
  if (btnSched) btnSched.classList.toggle("active", Boolean(state.scheduleMode));
  if (schedBar) schedBar.classList.toggle("hidden", !state.scheduleMode);

  const isRunning = Boolean(
    state.activeThread && state.activeThreadIds.has(state.activeThread.id)
  );
  if (sendBtn && !state.autopilotMode) {
    if (isRunning && !state.scheduleMode) {
      sendBtn.textContent = "+ Kuyruk";
    } else if (state.scheduleMode) {
      if (state.scheduleTriggerType === "on_pc_online") {
        sendBtn.textContent = "🖥️ PC";
      } else {
        const dtVal = document.getElementById("scheduleDateTimeInput")?.value || "";
        const hhmm = dtVal.includes("T") ? dtVal.split("T")[1].slice(0, 5) : "";
        sendBtn.textContent = hhmm ? `⏰ ${hhmm}` : "⏰";
      }
    } else if (state.multiSendMode && state.multiSendProviders.length >= 2) {
      sendBtn.textContent = `🔀 ${state.multiSendProviders.length}`;
    } else {
      sendBtn.textContent = "↑";
    }
  }
  renderActiveFeatureChips();
}

export function renderActiveFeatureChips() {
  const host = document.getElementById("activeFeatureChips");
  if (!host) return;
  const chips = [];
  if (state.activePlugin === "markitdown") {
    chips.push({ id: "plugin", label: "⚡ MarkItDown (.md)" });
  } else if (state.activePlugin === "docling") {
    chips.push({ id: "plugin", label: "🔬 Docling (.md)" });
  }
  if (state.autopilotMode) {
    chips.push({ id: "autopilot", label: "🗺️ Planla ve Yürüt" });
  }
  if (state.multiSendMode) {
    chips.push({ id: "multi", label: `🔀 Çoklu Gönder (${state.multiSendProviders.length} AI)` });
  }
  if (state.scheduleMode) {
    chips.push({
      id: "schedule",
      label: state.scheduleTriggerType === "on_pc_online" ? "🖥️ PC Açılınca Çalıştır" : "⏰ Zamanla",
    });
  }
  if (!chips.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("hidden");
  host.innerHTML = chips
    .map(
      (c) =>
        `<span class="active-feature-chip">${escapeHtml(c.label)} <button type="button" data-dismiss-feat="${c.id}" title="Kapat">✕</button></span>`
    )
    .join("");
}

export async function loadScheduledTasks(threadId = null) {
  try {
    const tid = threadId || state.activeThread?.id;
    const url = tid ? `/api/schedules?thread_id=${encodeURIComponent(tid)}` : "/api/schedules";
    const data = await apiFetch(url);
    state.scheduledTasks = (data.tasks || []).filter(
      (t) => t.status === "pending" || t.status === "running"
    );
  } catch (_e) {
    state.scheduledTasks = [];
  }
  renderScheduledTasksHost();
}

export function renderScheduledTasksHost() {
  const host = document.getElementById("scheduledTasksHost");
  if (!host) return;
  const tid = state.activeThread?.id;
  const list = state.scheduledTasks.filter(
    (t) => (!tid || t.thread_id === tid) && (t.status === "pending" || t.status === "running")
  );
  if (!list.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("hidden");
  host.innerHTML = list
    .map((t) => {
      const isOnPc = t.trigger_type === "on_pc_online";
      const dt = new Date(t.scheduled_for);
      const timeLbl = isOnPc
        ? "PC Açılınca"
        : dt.toLocaleString("tr-TR", {
            day: "2-digit",
            month: "short",
            hour: "2-digit",
            minute: "2-digit",
          });
      const diffMins = Math.max(0, Math.round((t.scheduled_for - Date.now()) / 60000));
      const relLbl =
        t.status === "running"
          ? "Çalışıyor..."
          : isOnPc
          ? "PC bekleniyor"
          : diffMins >= 60
          ? `${Math.floor(diffMins / 60)}s ${diffMins % 60}dk kaldı`
          : `${diffMins} dk kaldı`;
      const badgeIcon = isOnPc ? "🖥️" : "⏰";
      const provs =
        t.multi_providers && t.multi_providers.length >= 2
          ? t.multi_providers.map((p) => getProviderMeta(p, t.mode || "chat").label).join(" + ")
          : getProviderMeta(t.provider, t.mode || "chat").label;
      return `
        <div class="scheduled-task-card">
          <div class="scheduled-task-meta">
            <span class="mode-tag" style="background:rgba(59,130,246,0.22);color:#93c5fd;">${badgeIcon} ${escapeHtml(timeLbl)} (${escapeHtml(relLbl)})</span>
            <span class="mode-tag">${escapeHtml(provs)}</span>
            <span class="scheduled-task-preview" title="${escapeHtml(t.content)}">${escapeHtml(t.content)}</span>
          </div>
          <button type="button" class="btn btn-sm btn-danger" data-del-sched="${escapeHtml(t.id)}" title="Zamanlanmış görevi iptal et">✕</button>
        </div>
      `;
    })
    .join("");
}

export function bindMultiAndScheduleEvents() {
  const btnMulti = document.getElementById("btnToggleMultiSend");
  if (btnMulti) {
    btnMulti.onclick = () => {
      state.multiSendMode = !state.multiSendMode;
      if (state.multiSendMode && state.autopilotMode) {
        state.autopilotMode = false;
        renderAutopilotConfigBar();
      }
      renderFeatureBars();
    };
  }

  const multiBar = document.getElementById("multiSendBar");
  if (multiBar) {
    multiBar.onchange = (e) => {
      const t = e.target;
      if (t && t.matches('select[data-mp-model]')) {
        const prov = t.dataset.mpModel;
        const newModel = t.value;
        const cat = state.catalogs?.[prov] || {};
        const mObj = (cat.models || []).find((m) => m.id === newModel);
        const effs = mObj?.efforts || [];
        const prevEff = state.providerPrefs?.[prov]?.effort;
        const nextEff = effs.includes(prevEff) ? prevEff : mObj?.default_effort || effs[0] || null;
        state.providerPrefs[prov] = { model: newModel, effort: nextEff };
        if (state.selectedProvider === prov) {
          state.selectedModel = newModel;
          state.selectedEffort = nextEff;
        }
        renderMultiSendBar();
        return;
      }
      if (t && t.matches('select[data-mp-effort]')) {
        const prov = t.dataset.mpEffort;
        const newEff = t.value || null;
        const prevModel = state.providerPrefs?.[prov]?.model || state.catalogs?.[prov]?.default_model || null;
        state.providerPrefs[prov] = { model: prevModel, effort: newEff };
        if (state.selectedProvider === prov) {
          state.selectedEffort = newEff;
        }
        return;
      }
      const checked = Array.from(multiBar.querySelectorAll('input[type="checkbox"]:checked')).map(
        (el) => el.value
      );
      state.multiSendProviders = checked;
      renderFeatureBars();
    };
  }

  const btnSched = document.getElementById("btnToggleSchedule");
  const dtInput = document.getElementById("scheduleDateTimeInput");
  if (btnSched) {
    btnSched.onclick = () => {
      state.scheduleMode = !state.scheduleMode;
      if (state.scheduleMode) {
        if (state.autopilotMode) {
          state.autopilotMode = false;
          renderAutopilotConfigBar();
        }
        if (dtInput && !dtInput.value) {
          const def = new Date(Date.now() + 60 * 60 * 1000);
          def.setSeconds(0, 0);
          dtInput.value = toLocalDatetimeInputValue(def);
        }
      }
      renderFeatureBars();
    };
  }

  if (dtInput) {
    dtInput.onchange = () => {
      state.scheduleTriggerType = "time";
      document.getElementById("btnSchedOnPcOnline")?.classList.remove("active");
      renderFeatureBars();
    };
  }

  const schedBar = document.getElementById("scheduleConfigBar");
  if (schedBar) {
    schedBar.onclick = (e) => {
      const pcBtn = e.target.closest("#btnSchedOnPcOnline");
      if (pcBtn) {
        const nextPc = state.scheduleTriggerType !== "on_pc_online";
        state.scheduleTriggerType = nextPc ? "on_pc_online" : "time";
        pcBtn.classList.toggle("active", nextPc);
        renderFeatureBars();
        return;
      }
      const btn = e.target.closest(".sched-quick-btn");
      if (!btn || !dtInput) return;
      state.scheduleTriggerType = "time";
      document.getElementById("btnSchedOnPcOnline")?.classList.remove("active");
      const mins = Number(btn.dataset.schedMins || 0);
      let target;
      if (btn.dataset.schedPreset === "tomorrow9") {
        target = new Date();
        target.setDate(target.getDate() + 1);
        target.setHours(9, 0, 0, 0);
      } else {
        target = new Date(Date.now() + mins * 60 * 1000);
        target.setSeconds(0, 0);
      }
      dtInput.value = toLocalDatetimeInputValue(target);
      renderFeatureBars();
    };
  }

  const schedHost = document.getElementById("scheduledTasksHost");
  if (schedHost) {
    schedHost.onclick = async (e) => {
      const delBtn = e.target.closest("[data-del-sched]");
      if (!delBtn) return;
      const sid = delBtn.dataset.delSched;
      await apiFetch(`/api/schedules/${encodeURIComponent(sid)}`, { method: "DELETE" });
      state.scheduledTasks = state.scheduledTasks.filter((t) => t.id !== sid);
      renderScheduledTasksHost();
    };
  }

  // Refresh countdown text every 30s
  setInterval(() => {
    if (state.scheduledTasks.length) renderScheduledTasksHost();
  }, 30000);
}
