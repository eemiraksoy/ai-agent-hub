import { apiFetch, getModelDisplayLabel } from "./api.js";
import { ensureActiveThread } from "./composer.js";
import { renderMarkdown } from "./markdown.js";
import { escapeHtml, getProviderMeta, state } from "./state.js";

// ------------------------------------------------------------------
// Multi-Agent Live Workflow Graph & Team Launcher UI
// ------------------------------------------------------------------
let _teamRuns = [];
let _selectedRunId = null;
let _selectedNodeId = null;
let _presets = [];
let _draftWorkers = [];
let _tickTimer = null;
let _resizeObs = null;

const STATUS_META = {
  waiting: { label: "Bekliyor", icon: "⏸", cls: "waiting" },
  running: { label: "Çalışıyor", icon: "⚡", cls: "running" },
  completed: { label: "Tamamlandı", icon: "✅", cls: "completed" },
  failed: { label: "Hata", icon: "❌", cls: "failed" },
  cancelled: { label: "İptal", icon: "✕", cls: "cancelled" },
  interrupted: { label: "Yarım Kaldı", icon: "⚠️", cls: "failed" },
};

function _fmtElapsed(startedAt, finishedAt) {
  if (!startedAt) return "";
  const end = finishedAt || Date.now();
  const sec = Math.max(0, Math.round((end - startedAt) / 1000));
  if (sec < 60) return `${sec} sn`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m} dk ${s} sn`;
}

function _getActiveRun() {
  if (!_teamRuns.length) return null;
  if (_selectedRunId) {
    const found = _teamRuns.find((r) => r.id === _selectedRunId);
    if (found) return found;
  }
  return _teamRuns[0];
}

function _updateTopbarBadge() {
  const btn = document.getElementById("btnToggleTeamGraph");
  const badge = document.getElementById("teamGraphLiveBadge");
  if (!btn || !badge) return;
  const activeRun = _teamRuns.find((r) => r.status === "running");
  if (activeRun) {
    const runningCount = (activeRun.nodes || []).filter((n) => n.status === "running").length;
    badge.textContent = runningCount > 0 ? String(runningCount) : "•";
    badge.classList.remove("hidden");
    btn.classList.add("has-live-team");
  } else if (_teamRuns.length) {
    badge.textContent = String(_teamRuns.length);
    badge.classList.remove("hidden");
    btn.classList.remove("has-live-team");
  } else {
    badge.classList.add("hidden");
    btn.classList.remove("has-live-team");
  }
}

export function openTeamDrawer(fullscreen = false) {
  const drawer = document.getElementById("teamDrawer");
  if (!drawer) return;
  // Close competing right drawers for clean layout
  document.getElementById("overviewDrawer")?.classList.add("hidden");
  document.getElementById("diffDrawer")?.classList.add("hidden");
  document.getElementById("artifactPreviewDrawer")?.classList.add("hidden");
  drawer.classList.remove("hidden");
  if (fullscreen) {
    drawer.classList.add("fullscreen");
    const fsBtn = document.getElementById("btnTeamDrawerFullscreen");
    if (fsBtn) fsBtn.textContent = "↙ Küçült";
  }
  renderTeamGraph();
}

export function closeTeamDrawer() {
  const drawer = document.getElementById("teamDrawer");
  if (!drawer) return;
  drawer.classList.add("hidden");
  drawer.classList.remove("fullscreen");
  const fsBtn = document.getElementById("btnTeamDrawerFullscreen");
  if (fsBtn) fsBtn.textContent = "⛶ Tam Ekran";
}

export function toggleTeamDrawer() {
  const drawer = document.getElementById("teamDrawer");
  if (!drawer) return;
  if (drawer.classList.contains("hidden")) openTeamDrawer(false);
  else closeTeamDrawer();
}

export async function loadTeamRunsForThread(threadId) {
  if (!threadId) {
    _teamRuns = [];
    _selectedRunId = null;
    _selectedNodeId = null;
    _updateTopbarBadge();
    renderTeamGraph();
    return;
  }
  try {
    const data = await apiFetch(`/api/threads/${threadId}/team-runs`);
    if (state.activeThread?.id !== threadId) return;
    _teamRuns = Array.isArray(data.team_runs) ? data.team_runs : [];
    _selectedRunId = _teamRuns[0]?.id || null;
    _selectedNodeId = null;
    _updateTopbarBadge();
    const drawer = document.getElementById("teamDrawer");
    if (drawer && !drawer.classList.contains("hidden")) {
      renderTeamGraph();
    }
  } catch (_e) {
    _teamRuns = [];
    _updateTopbarBadge();
  }
}

export function handleTeamWsEvent(ev) {
  if (!ev || !ev.type) return;
  const activeTid = state.activeThread?.id;

  if (ev.type === "team_run_started" && ev.team_run) {
    if (ev.thread_id && activeTid && ev.thread_id !== activeTid) return;
    const idx = _teamRuns.findIndex((r) => r.id === ev.team_run.id);
    if (idx >= 0) _teamRuns[idx] = ev.team_run;
    else _teamRuns.unshift(ev.team_run);
    _selectedRunId = ev.team_run.id;
    _selectedNodeId = null;
    _updateTopbarBadge();
    // Auto-open live workflow panel when a team or autonomous sub-agent starts!
    openTeamDrawer(false);
    return;
  }

  if (ev.type === "team_node_updated" && ev.team_run_id) {
    if (ev.thread_id && activeTid && ev.thread_id !== activeTid) return;
    const run = _teamRuns.find((r) => r.id === ev.team_run_id);
    if (run) {
      if (Array.isArray(ev.nodes)) run.nodes = ev.nodes;
      if (Array.isArray(ev.edges)) run.edges = ev.edges;
      _updateTopbarBadge();
      const drawer = document.getElementById("teamDrawer");
      if (drawer && !drawer.classList.contains("hidden")) {
        renderTeamGraph();
      }
    }
    return;
  }

  if (ev.type === "team_run_finished" && ev.team_run) {
    if (ev.thread_id && activeTid && ev.thread_id !== activeTid) return;
    const idx = _teamRuns.findIndex((r) => r.id === ev.team_run.id);
    if (idx >= 0) _teamRuns[idx] = ev.team_run;
    else _teamRuns.unshift(ev.team_run);
    _updateTopbarBadge();
    const drawer = document.getElementById("teamDrawer");
    if (drawer && !drawer.classList.contains("hidden")) {
      renderTeamGraph();
    }
  }
}

function _computeNodeLayers(nodes) {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const depth = new Map();

  function getDepth(id, visiting = new Set()) {
    if (depth.has(id)) return depth.get(id);
    if (visiting.has(id)) return 1;
    visiting.add(id);
    const n = byId.get(id);
    if (!n) return 0;
    if (n.kind === "coordinator_in") {
      depth.set(id, 0);
      return 0;
    }
    const deps = n.depends_on || [];
    if (!deps.length) {
      const d = n.kind === "coordinator_out" ? 2 : 1;
      depth.set(id, d);
      return d;
    }
    let maxD = 0;
    for (const did of deps) {
      maxD = Math.max(maxD, getDepth(did, visiting));
    }
    const res = maxD + 1;
    depth.set(id, res);
    return res;
  }

  for (const n of nodes) getDepth(n.id);

  // Ensure coordinator_out is always in the final layer
  let maxWorkerDepth = 1;
  for (const n of nodes) {
    if (n.kind !== "coordinator_out") {
      maxWorkerDepth = Math.max(maxWorkerDepth, depth.get(n.id) || 0);
    }
  }
  for (const n of nodes) {
    if (n.kind === "coordinator_out") {
      depth.set(n.id, maxWorkerDepth + 1);
    }
  }

  const layers = [];
  for (const n of nodes) {
    const d = depth.get(n.id) || 0;
    if (!layers[d]) layers[d] = [];
    layers[d].push(n);
  }
  return layers.filter(Boolean);
}

function _drawSvgEdges(run) {
  const stage = document.getElementById("teamGraphStage");
  const svg = document.getElementById("teamGraphSvg");
  if (!stage || !svg || !run) return;

  const stageRect = stage.getBoundingClientRect();
  const w = Math.max(stage.scrollWidth, stageRect.width, 300);
  const h = Math.max(stage.scrollHeight, stageRect.height, 200);
  svg.setAttribute("width", String(w));
  svg.setAttribute("height", String(h));
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

  const nodesById = new Map((run.nodes || []).map((n) => [n.id, n]));
  const edges = run.edges || [];
  const paths = [];

  for (const e of edges) {
    const fromEl = stage.querySelector(`.team-node-card[data-node-id="${CSS.escape(e.from)}"]`);
    const toEl = stage.querySelector(`.team-node-card[data-node-id="${CSS.escape(e.to)}"]`);
    if (!fromEl || !toEl) continue;

    const r1 = fromEl.getBoundingClientRect();
    const r2 = toEl.getBoundingClientRect();
    const x1 = r1.left - stageRect.left + stage.scrollLeft + r1.width / 2;
    const y1 = r1.bottom - stageRect.top + stage.scrollTop;
    const x2 = r2.left - stageRect.left + stage.scrollLeft + r2.width / 2;
    const y2 = r2.top - stageRect.top + stage.scrollTop;

    const dy = Math.max(24, (y2 - y1) * 0.52);
    const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${x1.toFixed(1)} ${(y1 + dy).toFixed(1)}, ${x2.toFixed(1)} ${(y2 - dy).toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;

    const srcNode = nodesById.get(e.from);
    const dstNode = nodesById.get(e.to);
    let edgeCls = "edge-idle";
    if (dstNode?.status === "running") edgeCls = "edge-running";
    else if (dstNode?.status === "completed") edgeCls = "edge-completed";
    else if (dstNode?.status === "failed") edgeCls = "edge-failed";
    else if (dstNode?.status === "waiting" && srcNode?.status === "running") edgeCls = "edge-waiting";

    paths.push(`<path class="team-edge-path ${edgeCls}" d="${d}" />`);
    // Subtle arrow dot at destination port
    paths.push(`<circle class="team-edge-port ${edgeCls}" cx="${x2.toFixed(1)}" cy="${(y2 - 2).toFixed(1)}" r="3.2" />`);
  }

  svg.innerHTML = paths.join("");
}

function _renderInspector(run) {
  const host = document.getElementById("teamNodeInspector");
  if (!host) return;
  if (!run || !_selectedNodeId) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  const node = (run.nodes || []).find((n) => n.id === _selectedNodeId);
  if (!node) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }

  const st = STATUS_META[node.status] || STATUS_META.waiting;
  const provMeta = getProviderMeta(node.provider || "claude", "agent");
  const modelLbl = node.model ? getModelDisplayLabel(node.provider || "claude", node.model) : provMeta.label;
  const dur = _fmtElapsed(node.started_at, node.finished_at);
  const tools = Array.isArray(node.tool_events) ? node.tool_events : [];

  const stepsHtml = tools.length
    ? `<div class="team-insp-steps">
        <div class="team-insp-sec-title">⚡ Yaptığı İşlemler (${tools.length})</div>
        ${tools
          .slice(-12)
          .map(
            (t, i) =>
              `<div class="team-insp-step-row"><span class="team-insp-step-num">${i + 1}.</span><b>${escapeHtml(
                t.name || "işlem"
              )}</b> <span>${escapeHtml(t.summary || "")}</span></div>`
          )
          .join("")}
      </div>`
    : "";

  const outText = node.output || node.output_preview || "";
  const bodyHtml = outText
    ? `<div class="team-insp-output">${renderMarkdown(outText)}</div>`
    : `<div class="team-insp-empty">${escapeHtml(node.activity || "Henüz çıktı üretilmedi...")}</div>`;

  host.classList.remove("hidden");
  host.innerHTML = `
    <div class="team-insp-head">
      <div class="team-insp-title">
        <span>${escapeHtml(node.icon || "🤖")}</span>
        <b>${escapeHtml(node.role || "Agent")}</b>
        <span class="team-status-pill ${st.cls}">${st.icon} ${st.label}</span>
        <span class="team-model-pill ${escapeHtml(node.provider || "")}">${escapeHtml(modelLbl)}${
    dur ? ` • ⏱ ${dur}` : ""
  }</span>
      </div>
      <button type="button" id="btnCloseNodeInspector" class="btn btn-sm" title="Detayı kapat">✕</button>
    </div>
    ${
      node.task
        ? `<div class="team-insp-task"><b>Görev:</b> ${escapeHtml(node.task)}</div>`
        : ""
    }
    ${stepsHtml}
    <div class="team-insp-body-wrap">
      <div class="team-insp-sec-title">📄 Agent Çıktısı</div>
      ${bodyHtml}
    </div>
  `;

  document.getElementById("btnCloseNodeInspector")?.addEventListener("click", () => {
    _selectedNodeId = null;
    renderTeamGraph();
  });
}

export function renderTeamGraph() {
  const runSelect = document.getElementById("teamRunSelect");
  const statusPill = document.getElementById("teamRunStatusPill");
  const stopBtn = document.getElementById("btnCancelTeamRun");
  const layersHost = document.getElementById("teamGraphLayers");
  const emptyHost = document.getElementById("teamGraphEmpty");
  const stage = document.getElementById("teamGraphStage");
  if (!layersHost || !emptyHost || !stage) return;

  if (runSelect) {
    if (_teamRuns.length) {
      runSelect.classList.remove("hidden");
      runSelect.innerHTML = _teamRuns
        .map((r) => {
          const st = STATUS_META[r.status] || STATUS_META.completed;
          return `<option value="${escapeHtml(r.id)}" ${r.id === _selectedRunId ? "selected" : ""}>${st.icon} ${escapeHtml(
            r.title || "Agent Ekibi"
          )}</option>`;
        })
        .join("");
    } else {
      runSelect.classList.add("hidden");
      runSelect.innerHTML = "";
    }
  }

  const run = _getActiveRun();
  if (!run) {
    if (statusPill) statusPill.classList.add("hidden");
    if (stopBtn) stopBtn.classList.add("hidden");
    layersHost.innerHTML = "";
    const svg = document.getElementById("teamGraphSvg");
    if (svg) svg.innerHTML = "";
    emptyHost.classList.remove("hidden");
    _renderInspector(null);
    return;
  }

  emptyHost.classList.add("hidden");
  const st = STATUS_META[run.status] || STATUS_META.running;
  if (statusPill) {
    statusPill.className = `team-status-pill ${st.cls}`;
    statusPill.textContent = `${st.icon} ${st.label}`;
    statusPill.classList.remove("hidden");
  }
  if (stopBtn) {
    stopBtn.classList.toggle("hidden", run.status !== "running");
  }

  const layers = _computeNodeLayers(run.nodes || []);
  layersHost.innerHTML = layers
    .map(
      (layerNodes, layerIdx) => `
      <div class="team-graph-layer" data-layer="${layerIdx}">
        ${layerNodes
          .map((n) => {
            const nst = STATUS_META[n.status] || STATUS_META.waiting;
            const prov = n.provider || "claude";
            const modelLbl = n.model ? getModelDisplayLabel(prov, n.model) : getProviderMeta(prov, "agent").label;
            const dur = _fmtElapsed(n.started_at, n.finished_at);
            const isSel = _selectedNodeId === n.id;
            const waitBadge =
              n.status === "waiting" && Array.isArray(n.waiting_for) && n.waiting_for.length
                ? `<div class="team-node-wait">⏳ Bekliyor: ${escapeHtml(n.waiting_for.join(", "))}</div>`
                : "";
            const stepCount = (n.tool_events || []).length;
            return `
              <button type="button" class="team-node-card status-${nst.cls} kind-${escapeHtml(n.kind || "worker")} ${
              isSel ? "selected" : ""
            }" data-node-id="${escapeHtml(n.id)}" title="Detay ve tam çıktı için tıklayın">
                <div class="team-node-top">
                  <span class="team-node-title">${escapeHtml(n.icon || "🤖")} ${escapeHtml(n.role || "Agent")}</span>
                  <span class="team-status-dot ${nst.cls}" title="${nst.label}">${nst.icon}</span>
                </div>
                <div class="team-node-meta">
                  <span class="team-model-pill ${escapeHtml(prov)}">${escapeHtml(modelLbl)}</span>
                  ${dur ? `<span class="team-node-dur">⏱ ${dur}</span>` : ""}
                  ${stepCount ? `<span class="team-node-dur">⚙ ${stepCount}</span>` : ""}
                </div>
                ${waitBadge}
                <div class="team-node-activity">${escapeHtml(n.activity || nst.label)}</div>
              </button>
            `;
          })
          .join("")}
      </div>
    `
    )
    .join("");

  layersHost.querySelectorAll(".team-node-card").forEach((card) => {
    card.addEventListener("click", () => {
      const nid = card.getAttribute("data-node-id");
      _selectedNodeId = _selectedNodeId === nid ? null : nid;
      renderTeamGraph();
    });
  });

  _renderInspector(run);
  requestAnimationFrame(() => _drawSvgEdges(run));

  // Keep live elapsed timers ticking every 1s while any run is active
  if (_teamRuns.some((r) => r.status === "running")) {
    if (!_tickTimer) {
      _tickTimer = setInterval(() => {
        const d = document.getElementById("teamDrawer");
        if (!d || d.classList.contains("hidden") || !_teamRuns.some((r) => r.status === "running")) {
          clearInterval(_tickTimer);
          _tickTimer = null;
          return;
        }
        renderTeamGraph();
      }, 1500);
    }
  } else if (_tickTimer) {
    clearInterval(_tickTimer);
    _tickTimer = null;
  }
}

// ------------------------------------------------------------------
// Team Launcher Modal (Presets + Custom Branch Builder)
// ------------------------------------------------------------------
function _modelOptionsHtml(provider, selectedModel) {
  const cat = state.catalogs[provider] || { models: [] };
  const models = cat.models || [];
  if (!models.length) {
    return `<option value="${escapeHtml(selectedModel || "")}">${escapeHtml(selectedModel || provider)}</option>`;
  }
  return models
    .map(
      (m) =>
        `<option value="${escapeHtml(m.id)}" ${m.id === selectedModel ? "selected" : ""}>${escapeHtml(
          m.label || m.id
        )}</option>`
    )
    .join("");
}

function _renderWorkerRows() {
  const listEl = document.getElementById("teamModalWorkersList");
  if (!listEl) return;

  listEl.innerHTML = _draftWorkers
    .map((w, idx) => {
      const earlier = _draftWorkers.slice(0, idx);
      const depVal = (w.depends_on || ["root"]).join(",");
      const depOptions = [
        `<option value="root" ${depVal === "root" ? "selected" : ""}>🚀 Paralel (Ana Görevle Başla)</option>`,
      ];
      if (earlier.length) {
        const allPrevIds = earlier.map((e) => e.id).join(",");
        const allPrevNames = earlier.map((e) => e.role).join(" + ");
        if (earlier.length > 1) {
          depOptions.push(
            `<option value="${escapeHtml(allPrevIds)}" ${depVal === allPrevIds ? "selected" : ""}>⏳ Hepsini Bekle (${escapeHtml(
              allPrevNames
            )})</option>`
          );
        }
        for (const prev of earlier) {
          depOptions.push(
            `<option value="${escapeHtml(prev.id)}" ${depVal === prev.id ? "selected" : ""}>⏳ Bekle: ${escapeHtml(
              prev.role
            )}</option>`
          );
        }
      }

      return `
        <div class="team-worker-row" data-widx="${idx}">
          <div class="team-worker-row-top">
            <input type="text" class="team-w-icon text-input" value="${escapeHtml(w.icon || "🤖")}" maxlength="4" title="Simge" />
            <input type="text" class="team-w-role text-input" value="${escapeHtml(w.role || "")}" placeholder="Rol adı (örn: Araştırmacı)" />
            <select class="team-w-prov model-select">
              <option value="gemini" ${w.provider === "gemini" ? "selected" : ""}>✦ Gemini</option>
              <option value="claude" ${w.provider === "claude" ? "selected" : ""}>◈ Claude</option>
              <option value="codex" ${w.provider === "codex" ? "selected" : ""}>◉ GPT</option>
            </select>
            <select class="team-w-model model-select">${_modelOptionsHtml(w.provider || "claude", w.model)}</select>
            <select class="team-w-dep model-select" title="Bu agent paralel mi çalışsın yoksa öncekini mi beklesin?">${depOptions.join("")}</select>
            <button type="button" class="btn btn-sm team-w-del" title="Bu agent'ı kaldır">✕</button>
          </div>
          <input type="text" class="team-w-inst text-input" value="${escapeHtml(w.instruction || "")}" placeholder="Bu agent'ın özel görevi / rol talimatı..." />
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll(".team-worker-row").forEach((row) => {
    const idx = Number(row.getAttribute("data-widx"));
    row.querySelector(".team-w-icon")?.addEventListener("input", (e) => {
      _draftWorkers[idx].icon = e.target.value;
    });
    row.querySelector(".team-w-role")?.addEventListener("input", (e) => {
      _draftWorkers[idx].role = e.target.value;
    });
    row.querySelector(".team-w-prov")?.addEventListener("change", (e) => {
      const p = e.target.value;
      _draftWorkers[idx].provider = p;
      const cat = state.catalogs[p];
      _draftWorkers[idx].model = cat?.default_model || "";
      _renderWorkerRows();
    });
    row.querySelector(".team-w-model")?.addEventListener("change", (e) => {
      _draftWorkers[idx].model = e.target.value;
    });
    row.querySelector(".team-w-dep")?.addEventListener("change", (e) => {
      _draftWorkers[idx].depends_on = String(e.target.value || "root").split(",").filter(Boolean);
    });
    row.querySelector(".team-w-inst")?.addEventListener("input", (e) => {
      _draftWorkers[idx].instruction = e.target.value;
    });
    row.querySelector(".team-w-del")?.addEventListener("click", () => {
      if (_draftWorkers.length <= 1) return;
      _draftWorkers.splice(idx, 1);
      _renderWorkerRows();
    });
  });
}

function _syncCoordModelSelect() {
  const pSel = document.getElementById("teamCoordProvider");
  const mSel = document.getElementById("teamCoordModel");
  if (!pSel || !mSel) return;
  const prov = pSel.value || "claude";
  const defM = state.catalogs[prov]?.default_model || "";
  mSel.innerHTML = _modelOptionsHtml(prov, defM);
}

export async function openTeamModal() {
  const modal = document.getElementById("teamModal");
  if (!modal) return;
  document.getElementById("composerPlusMenu")?.classList.add("hidden");

  if (!_presets.length) {
    try {
      const data = await apiFetch("/api/team/presets");
      _presets = Array.isArray(data.presets) ? data.presets : [];
    } catch (_e) {
      _presets = [];
    }
  }

  const presetHost = document.getElementById("teamPresetBtns");
  if (presetHost && _presets.length) {
    presetHost.innerHTML = _presets
      .map(
        (p, idx) =>
          `<button type="button" class="team-preset-pill ${idx === 0 ? "active" : ""}" data-preset-id="${escapeHtml(
            p.id
          )}" title="${escapeHtml(p.desc || "")}">${escapeHtml(p.name)}</button>`
      )
      .join("");
    presetHost.querySelectorAll(".team-preset-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pid = btn.getAttribute("data-preset-id");
        const found = _presets.find((x) => x.id === pid);
        if (!found) return;
        presetHost.querySelectorAll(".team-preset-pill").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        _draftWorkers = found.workers.map((w) => ({ ...w, depends_on: [...(w.depends_on || ["root"])] }));
        _renderWorkerRows();
      });
    });
  }

  if (!_draftWorkers.length && _presets.length) {
    _draftWorkers = _presets[0].workers.map((w) => ({ ...w, depends_on: [...(w.depends_on || ["root"])] }));
  }

  const goalInput = document.getElementById("teamGoalInput");
  const composerInput = document.getElementById("promptInput");
  if (goalInput && composerInput && composerInput.value.trim() && !goalInput.value.trim()) {
    goalInput.value = composerInput.value.trim();
  }

  const coordProvSel = document.getElementById("teamCoordProvider");
  if (coordProvSel) {
    coordProvSel.value = state.selectedProvider || "claude";
  }
  _syncCoordModelSelect();
  _renderWorkerRows();

  modal.classList.remove("hidden");
  setTimeout(() => goalInput?.focus(), 40);
}

export function bindTeamGraphEvents() {
  document.getElementById("btnToggleTeamGraph")?.addEventListener("click", toggleTeamDrawer);
  document.getElementById("btnCloseTeamDrawer")?.addEventListener("click", closeTeamDrawer);
  document.getElementById("btnOpenTeamModal")?.addEventListener("click", openTeamModal);
  document.getElementById("btnTeamDrawerNew")?.addEventListener("click", openTeamModal);
  document.getElementById("btnTeamEmptyLaunch")?.addEventListener("click", openTeamModal);

  document.getElementById("btnTeamDrawerFullscreen")?.addEventListener("click", () => {
    const drawer = document.getElementById("teamDrawer");
    const btn = document.getElementById("btnTeamDrawerFullscreen");
    if (!drawer) return;
    const isFs = drawer.classList.toggle("fullscreen");
    if (btn) btn.textContent = isFs ? "↙ Küçült" : "⛶ Tam Ekran";
    const run = _getActiveRun();
    if (run) requestAnimationFrame(() => _drawSvgEdges(run));
  });

  document.getElementById("teamRunSelect")?.addEventListener("change", (e) => {
    _selectedRunId = e.target.value || null;
    _selectedNodeId = null;
    renderTeamGraph();
  });

  document.getElementById("btnCancelTeamRun")?.addEventListener("click", async () => {
    const run = _getActiveRun();
    if (!run) return;
    try {
      await apiFetch(`/api/team-runs/${run.id}/cancel`, { method: "POST" });
    } catch (_e) {}
  });

  // Modal controls
  const closeModal = () => document.getElementById("teamModal")?.classList.add("hidden");
  document.getElementById("btnCloseTeamModal")?.addEventListener("click", closeModal);
  document.getElementById("btnCancelTeamModal")?.addEventListener("click", closeModal);
  document.getElementById("teamCoordProvider")?.addEventListener("change", _syncCoordModelSelect);

  document.getElementById("btnAddTeamWorker")?.addEventListener("click", () => {
    let maxNum = 0;
    for (const w of _draftWorkers) {
      const m = /^w(\d+)$/.exec(String(w.id || ""));
      if (m) maxNum = Math.max(maxNum, Number(m[1]));
    }
    const nextNum = maxNum + 1;
    _draftWorkers.push({
      id: `w${nextNum}`,
      role: `Uzman Agent ${nextNum}`,
      icon: "🤖",
      provider: "gemini",
      model: state.catalogs.gemini?.default_model || "gemini-4-neon",
      effort: "medium",
      depends_on: ["root"],
      instruction: "",
    });
    _renderWorkerRows();
  });

  document.getElementById("btnStartTeamRun")?.addEventListener("click", async () => {
    const goalEl = document.getElementById("teamGoalInput");
    const goal = (goalEl?.value || "").trim();
    if (!goal) {
      goalEl?.focus();
      return;
    }
    const startBtn = document.getElementById("btnStartTeamRun");
    if (startBtn) startBtn.disabled = true;
    try {
      const thread = await ensureActiveThread(goal);
      if (!thread) return;
      const coordProv = document.getElementById("teamCoordProvider")?.value || "claude";
      const coordModel = document.getElementById("teamCoordModel")?.value || null;
      const attIds = (state.pendingAttachments || []).map((a) => a.id).filter(Boolean);

      await apiFetch(`/api/threads/${thread.id}/team`, {
        method: "POST",
        body: JSON.stringify({
          goal,
          workers: _draftWorkers,
          coordinator_provider: coordProv,
          coordinator_model: coordModel,
          coordinator_effort: "medium",
          approval_policy: state.approvalPolicy || "auto",
          attachment_ids: attIds,
        }),
      });
      if (goalEl) goalEl.value = "";
      const comp = document.getElementById("promptInput");
      if (comp && comp.value.trim() === goal) comp.value = "";
      closeModal();
      openTeamDrawer(false);
    } catch (err) {
      alert(`Ekip başlatılamadı: ${err.message}`);
    } finally {
      if (startBtn) startBtn.disabled = false;
    }
  });

  // Redraw SVG edges cleanly when drawer resizes
  const stage = document.getElementById("teamGraphStage");
  if (stage && typeof ResizeObserver !== "undefined" && !_resizeObs) {
    _resizeObs = new ResizeObserver(() => {
      const run = _getActiveRun();
      if (run) _drawSvgEdges(run);
    });
    _resizeObs.observe(stage);
  }
}
