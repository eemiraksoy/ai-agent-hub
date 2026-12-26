import { apiFetch } from "./api.js";

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const usageState = {
  range: "30d",
  provider: "all",
  metric: "cost", // "cost" | "tokens"
  loading: false,
  data: null,
};

const PROV_META = {
  gemini: { label: "Gemini", color: "#60a5fa", icon: "✦" },
  claude: { label: "Claude", color: "#f59e0b", icon: "◈" },
  codex: { label: "ChatGPT", color: "#34d399", icon: "◉" },
};

function fmtUsd(val) {
  const n = Number(val || 0);
  if (n >= 1000) return "$" + n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n >= 10) return "$" + n.toFixed(2);
  if (n >= 0.01) return "$" + n.toFixed(2);
  if (n > 0) return "$" + n.toFixed(4);
  return "$0.00";
}

function fmtTokens(val) {
  const n = Number(val || 0);
  if (n >= 1_000_000_000) return (n / 1_000_000_000).toFixed(2) + "B";
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
  if (n >= 1_000) return (n / 1_000).toFixed(1) + "K";
  return String(Math.round(n));
}

function fmtShortDay(isoDay) {
  if (!isoDay || isoDay.length < 10) return isoDay || "";
  return isoDay.slice(8, 10) + "." + isoDay.slice(5, 7);
}

function fmtDateTime(ms) {
  if (!ms) return "—";
  try {
    return new Date(ms).toLocaleString("tr-TR", {
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return "—";
  }
}

function renderStackedBarChart(daily, metric) {
  if (!daily || !daily.length) {
    return `<div class="usage-empty-chart">Seçili aralıkta kayıt bulunamadı.</div>`;
  }
  const W = 760;
  const H = 190;
  const padL = 52;
  const padR = 14;
  const padT = 14;
  const padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const vals = daily.map((d) => (metric === "cost" ? Number(d.cost_usd || 0) : Number(d.total_tokens || 0)));
  const maxVal = Math.max(...vals, metric === "cost" ? 0.01 : 100);

  const step = plotW / Math.max(1, daily.length);
  const barW = Math.max(4, Math.min(28, step * 0.68));
  const labelEvery = daily.length <= 10 ? 1 : daily.length <= 31 ? 5 : 14;

  // Horizontal grid lines (4 ticks)
  let gridSvg = "";
  for (let i = 0; i <= 3; i++) {
    const frac = i / 3;
    const y = padT + plotH * (1 - frac);
    const tickVal = maxVal * frac;
    const lbl = metric === "cost" ? (tickVal >= 1 ? "$" + tickVal.toFixed(0) : fmtUsd(tickVal)) : fmtTokens(tickVal);
    gridSvg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" class="usage-grid-line" />`;
    gridSvg += `<text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" class="usage-axis-label">${escapeHtml(lbl)}</text>`;
  }

  let barsSvg = "";
  let xLabelsSvg = "";
  const provOrder = ["codex", "gemini", "claude"];

  daily.forEach((d, idx) => {
    const cx = padL + idx * step + step / 2;
    const x = cx - barW / 2;
    let curY = padT + plotH;
    const byMap = metric === "cost" ? d.by_provider_cost || {} : d.by_provider_tokens || {};
    const totalDayVal = vals[idx];

    const tipParts = provOrder
      .filter((p) => Number(byMap[p] || 0) > 0)
      .map((p) => `${PROV_META[p].label}: ${metric === "cost" ? fmtUsd(byMap[p]) : fmtTokens(byMap[p])}`)
      .join(" • ");
    const tipTitle = `${d.day} — ${metric === "cost" ? fmtUsd(totalDayVal) : fmtTokens(totalDayVal)}${tipParts ? " (" + tipParts + ")" : ""}`;

    if (totalDayVal > 0) {
      for (const p of provOrder) {
        const pv = Number(byMap[p] || 0);
        if (pv <= 0) continue;
        const h = Math.max(1.5, (pv / maxVal) * plotH);
        curY -= h;
        barsSvg += `<rect x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="2" fill="${PROV_META[p].color}" class="usage-bar-seg"><title>${escapeHtml(tipTitle)}</title></rect>`;
      }
    } else {
      barsSvg += `<rect x="${x.toFixed(1)}" y="${(padT + plotH - 1.5).toFixed(1)}" width="${barW.toFixed(1)}" height="1.5" rx="1" fill="var(--border)" opacity="0.45"><title>${escapeHtml(d.day)} — Kullanım yok</title></rect>`;
    }

    if (idx % labelEvery === 0 || idx === daily.length - 1) {
      xLabelsSvg += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" class="usage-axis-label">${escapeHtml(fmtShortDay(d.day))}</text>`;
    }
  });

  return `
    <div class="usage-chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" class="usage-chart-svg" role="img" aria-label="Günlük kullanım grafiği">
        ${gridSvg}
        ${barsSvg}
        ${xLabelsSvg}
      </svg>
      <div class="usage-chart-legend">
        ${provOrder
          .map(
            (p) =>
              `<span class="usage-legend-item"><span class="usage-legend-dot" style="background:${PROV_META[p].color};"></span>${PROV_META[p].label}</span>`
          )
          .join("")}
      </div>
    </div>
  `;
}

function renderUsageBody() {
  const body = document.getElementById("usageModalBody");
  if (!body) return;

  if (usageState.loading && !usageState.data) {
    body.innerHTML = `<div class="usage-loading">Yerel CLI kayıtları taranıyor (Codex, Antigravity, Claude)...</div>`;
    return;
  }

  const d = usageState.data;
  if (!d) {
    body.innerHTML = `<div class="usage-loading">Veri yüklenemedi.</div>`;
    return;
  }

  const t = d.totals || {};
  const providers = d.providers || [];
  const models = d.models || [];
  const sessions = d.top_sessions || [];
  const src = d.source_files || {};

  const kpiHtml = `
    <div class="usage-kpi-grid">
      <div class="usage-kpi-card accent">
        <div class="usage-kpi-label">API-Eşdeğer Harcama</div>
        <div class="usage-kpi-value">${escapeHtml(fmtUsd(t.cost_usd))}</div>
        <div class="usage-kpi-sub">Günlük ort. ${escapeHtml(fmtUsd(t.avg_daily_cost_usd))} • ${t.active_days || 0} aktif gün</div>
      </div>
      <div class="usage-kpi-card savings">
        <div class="usage-kpi-label">Önbellek Tasarrufu</div>
        <div class="usage-kpi-value">${escapeHtml(fmtUsd(t.cache_savings_usd))}</div>
        <div class="usage-kpi-sub">Önbellek isabeti: <b>%${Number(t.cache_hit_pct || 0).toFixed(1)}</b></div>
      </div>
      <div class="usage-kpi-card">
        <div class="usage-kpi-label">Toplam Token</div>
        <div class="usage-kpi-value">${escapeHtml(fmtTokens(t.total_tokens))}</div>
        <div class="usage-kpi-sub">Girdi ${fmtTokens(t.uncached_input_tokens)} • Önbellek ${fmtTokens(t.cached_input_tokens)} • Çıktı ${fmtTokens(t.output_tokens)}</div>
      </div>
      <div class="usage-kpi-card">
        <div class="usage-kpi-label">Oturum & Çağrı</div>
        <div class="usage-kpi-value">${t.sessions || 0} oturum</div>
        <div class="usage-kpi-sub">${Number(t.requests || 0).toLocaleString("tr-TR")} istek • ${d.retention_days || 92}g arşiv (${d.scan_ms || 0} ms)</div>
      </div>
    </div>
  `;

  const chartHtml = `
    <div class="usage-section">
      <div class="usage-section-head">
        <span>${usageState.metric === "cost" ? "Günlük API-Eşdeğer Maliyet ($)" : "Günlük Token Tüketimi"}</span>
        <span class="usage-muted-note">Kaynak: ${src.codex || 0} Codex • ${src.antigravity || 0} Antigravity • ${src.claude || 0} Claude dosyası</span>
      </div>
      ${renderStackedBarChart(d.daily || [], usageState.metric)}
    </div>
  `;

  const provHtml = `
    <div class="usage-section">
      <div class="usage-section-head"><span>Sağlayıcı Dağılımı</span></div>
      <div class="usage-prov-grid">
        ${providers
          .map((p) => {
            const meta = PROV_META[p.provider] || { label: p.provider, color: "#888", icon: "•" };
            const pct = Math.max(0, Math.min(100, Number(p.share_pct || 0)));
            return `
              <div class="usage-prov-card">
                <div class="usage-prov-top">
                  <span class="usage-prov-name" style="color:${meta.color};">${meta.icon} ${escapeHtml(meta.label)}</span>
                  <span class="usage-prov-cost">${escapeHtml(fmtUsd(p.cost_usd))}</span>
                </div>
                <div class="usage-prov-bar-bg">
                  <div class="usage-prov-bar-fill" style="width:${pct}%;background:${meta.color};"></div>
                </div>
                <div class="usage-prov-meta">
                  <span>%${pct.toFixed(1)} pay • ${fmtTokens(p.total_tokens)} tok</span>
                  <span>Önbellek %${Number(p.cache_hit_pct || 0).toFixed(0)} (+${fmtUsd(p.cache_savings_usd)})</span>
                </div>
              </div>
            `;
          })
          .join("")}
      </div>
    </div>
  `;

  const modelRows = models.length
    ? models
        .map((m) => {
          const meta = PROV_META[m.provider] || { label: m.provider, color: "#888", icon: "•" };
          const unpricedTag = m.rate_source === "unpriced" ? ` <span class="usage-unpriced-tag" title="Bu model için açık API fiyatı tanımlı değil">fiyatsız</span>` : "";
          return `
            <tr>
              <td class="usage-td-model">
                <span class="usage-prov-dot" style="background:${meta.color};"></span>
                <span class="usage-model-name">${escapeHtml(m.model)}</span>${unpricedTag}
              </td>
              <td class="num">${Number(m.requests || 0).toLocaleString("tr-TR")}</td>
              <td class="num">${fmtTokens(m.uncached_input_tokens)}</td>
              <td class="num">${fmtTokens(m.cached_input_tokens)} <span class="usage-dim">(%${Number(m.cache_hit_pct || 0).toFixed(0)})</span></td>
              <td class="num">${fmtTokens(m.output_tokens)}</td>
              <td class="num savings-txt">${fmtUsd(m.cache_savings_usd)}</td>
              <td class="num cost-txt">${fmtUsd(m.cost_usd)}</td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="7" style="text-align:center;color:var(--text-muted);padding:18px;">Kayıt yok.</td></tr>`;

  const modelsHtml = `
    <div class="usage-section">
      <div class="usage-section-head"><span>Model Bazlı Maliyet & Token Dökümü</span></div>
      <div class="usage-table-wrap">
        <table class="usage-table">
          <thead>
            <tr>
              <th>Model</th>
              <th class="num">İstek</th>
              <th class="num">Girdi</th>
              <th class="num">Önbellek</th>
              <th class="num">Çıktı</th>
              <th class="num">Tasarruf</th>
              <th class="num">API Maliyeti</th>
            </tr>
          </thead>
          <tbody>${modelRows}</tbody>
        </table>
      </div>
    </div>
  `;

  const sessionsHtml = sessions.length
    ? `
      <details class="usage-section usage-sessions-details">
        <summary class="usage-section-head" style="cursor:pointer;">
          <span>En Yoğun Oturumlar (${sessions.length})</span>
          <span class="usage-muted-note">Detaylar için tıkla</span>
        </summary>
        <div class="usage-table-wrap" style="margin-top:8px;">
          <table class="usage-table">
            <thead>
              <tr>
                <th>Oturum</th>
                <th>Son Model</th>
                <th class="num">İstek</th>
                <th class="num">Token</th>
                <th class="num">Son Aktivite</th>
                <th class="num">Maliyet</th>
              </tr>
            </thead>
            <tbody>
              ${sessions
                .map((s) => {
                  const meta = PROV_META[s.provider] || { label: s.provider, color: "#888", icon: "•" };
                  const shortId = String(s.session_id || "").split(":").pop().slice(0, 14);
                  return `
                    <tr>
                      <td><span class="usage-prov-dot" style="background:${meta.color};"></span><code>${escapeHtml(shortId)}</code></td>
                      <td>${escapeHtml(s.model)}</td>
                      <td class="num">${s.requests}</td>
                      <td class="num">${fmtTokens(s.total_tokens)}</td>
                      <td class="num usage-dim">${escapeHtml(fmtDateTime(s.last_ts))}</td>
                      <td class="num cost-txt">${fmtUsd(s.cost_usd)}</td>
                    </tr>
                  `;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </details>
    `
    : "";

  body.innerHTML = kpiHtml + chartHtml + provHtml + modelsHtml + sessionsHtml;
}

function syncUsageToolbarUi() {
  document.querySelectorAll("[data-usage-range]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-usage-range") === usageState.range);
  });
  document.querySelectorAll("[data-usage-prov]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-usage-prov") === usageState.provider);
  });
  document.querySelectorAll("[data-usage-metric]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-usage-metric") === usageState.metric);
  });
}

export async function loadUsageSummary(force = false) {
  usageState.loading = true;
  if (!usageState.data) renderUsageBody();
  const statusEl = document.getElementById("usageRefreshStatus");
  if (statusEl && force) statusEl.textContent = "Taranıyor...";
  try {
    const url = `/api/usage/summary?range=${encodeURIComponent(usageState.range)}&provider=${encodeURIComponent(usageState.provider)}&force=${force ? "1" : "0"}`;
    usageState.data = await apiFetch(url);
    if (statusEl) statusEl.textContent = "";
  } catch (err) {
    if (statusEl) statusEl.textContent = err.message || "Hata";
  } finally {
    usageState.loading = false;
    renderUsageBody();
  }
}

export function openUsageModal() {
  const modal = document.getElementById("usageModal");
  if (!modal) return;
  modal.classList.remove("hidden");
  // Close popovers if open
  document.getElementById("quotaPanel")?.classList.add("hidden");
  document.getElementById("topbarMoreMenu")?.classList.add("hidden");
  syncUsageToolbarUi();
  loadUsageSummary(false);
}

export function closeUsageModal() {
  document.getElementById("usageModal")?.classList.add("hidden");
}

export function bindUsageEvents() {
  const openBtns = [
    document.getElementById("btnOpenUsageSidebar"),
    document.getElementById("btnOpenUsageFromQuota"),
    document.getElementById("btnOpenUsageMore"),
  ];
  openBtns.forEach((btn) => {
    if (btn) btn.onclick = () => openUsageModal();
  });

  const closeBtn = document.getElementById("btnCloseUsageModal");
  if (closeBtn) closeBtn.onclick = () => closeUsageModal();

  const modal = document.getElementById("usageModal");
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeUsageModal();
    });
  }

  document.querySelectorAll("[data-usage-range]").forEach((btn) => {
    btn.onclick = () => {
      usageState.range = btn.getAttribute("data-usage-range") || "30d";
      syncUsageToolbarUi();
      loadUsageSummary(false);
    };
  });

  document.querySelectorAll("[data-usage-prov]").forEach((btn) => {
    btn.onclick = () => {
      usageState.provider = btn.getAttribute("data-usage-prov") || "all";
      syncUsageToolbarUi();
      loadUsageSummary(false);
    };
  });

  document.querySelectorAll("[data-usage-metric]").forEach((btn) => {
    btn.onclick = () => {
      usageState.metric = btn.getAttribute("data-usage-metric") || "cost";
      syncUsageToolbarUi();
      renderUsageBody();
    };
  });

  const btnRescan = document.getElementById("btnRescanUsage");
  if (btnRescan) btnRescan.onclick = () => loadUsageSummary(true);

  const btnRefreshRates = document.getElementById("btnRefreshUsageRates");
  if (btnRefreshRates) {
    btnRefreshRates.onclick = async () => {
      const statusEl = document.getElementById("usageRefreshStatus");
      btnRefreshRates.disabled = true;
      if (statusEl) statusEl.textContent = "Fiyat listesi güncelleniyor...";
      try {
        const res = await apiFetch("/api/usage/refresh-rates", { method: "POST" });
        if (statusEl) statusEl.textContent = `${res.count || 0} model fiyatı güncellendi`;
        await loadUsageSummary(false);
      } catch (err) {
        if (statusEl) statusEl.textContent = err.message || "Fiyatlar alınamadı";
      } finally {
        btnRefreshRates.disabled = false;
      }
    };
  }

  // T3 Code style shortcut: Ctrl+U / Cmd+U opens Usage & Cost Dashboard (when not editing text)
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "u") {
      const tag = (document.activeElement?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || document.activeElement?.isContentEditable) return;
      e.preventDefault();
      if (modal && !modal.classList.contains("hidden")) {
        closeUsageModal();
      } else {
        openUsageModal();
      }
    }
  });
}
