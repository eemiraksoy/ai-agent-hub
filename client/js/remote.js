import { apiFetch } from "./api.js";
import { escapeHtml } from "./state.js";

let _remoteCache = null;
let _selectedQrUrl = null;
let _deferredInstallPrompt = null;
let _bridgeCache = null;

export function isStandalonePwa() {
  return (
    window.matchMedia?.("(display-mode: standalone)")?.matches ||
    window.navigator?.standalone === true
  );
}

function isIosSafari() {
  const ua = navigator.userAgent || "";
  return /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

export function updatePcBridgeUi(bridge) {
  _bridgeCache = bridge || null;
  const pill = document.getElementById("pcBridgeBadge");
  if (!pill) return;
  if (!bridge || !bridge.is_cloud) {
    pill.classList.add("hidden");
    return;
  }
  pill.classList.remove("hidden");
  if (bridge.pc_online) {
    const host = bridge.worker?.hostname ? ` (${bridge.worker.hostname})` : "";
    pill.textContent = "● PC Çevrimiçi";
    pill.title = `Windows PC Agent Köprüsü bağlı${host} — Agent modu ve yerel dosyalar aktif.`;
    pill.classList.add("online");
    pill.classList.remove("offline");
  } else {
    pill.textContent = "○ PC Çevrimdışı";
    pill.title = "Windows PC şu an kapalı — Sohbet (Chat) modu 7/24 aktif, Agent modu PC açılınca otomatik bağlanır.";
    pill.classList.add("offline");
    pill.classList.remove("online");
  }
}

function syncInstallButtonVisibility() {
  const topBtn = document.getElementById("btnInstallPwaTop");
  if (!topBtn) return;
  if (isStandalonePwa()) {
    topBtn.classList.add("hidden");
    return;
  }
  if (_deferredInstallPrompt || isIosSafari()) {
    topBtn.classList.remove("hidden");
  }
}

export async function triggerPwaInstall() {
  if (isStandalonePwa()) {
    alert("Relay zaten bu cihazda tam ekran uygulama olarak kurulu.");
    return;
  }
  if (_deferredInstallPrompt) {
    try {
      _deferredInstallPrompt.prompt();
      await _deferredInstallPrompt.userChoice;
    } catch (_e) {}
    _deferredInstallPrompt = null;
    syncInstallButtonVisibility();
    return;
  }
  if (isIosSafari()) {
    alert(
      "iPhone / iPad'e Tam Ekran Uygulama Olarak Kurma:\n\n" +
        "1) Safari alt menüsündeki Paylaş (↑) simgesine dokunun.\n" +
        "2) 'Ana Ekrana Ekle' (Add to Home Screen) seçeneğine dokunun.\n" +
        "3) Sağ üstten 'Ekle' deyin — Relay adres çubuğu olmadan gerçek uygulama gibi açılır!"
    );
    return;
  }
  alert(
    "Uygulama olarak kurmak için Relay'i HTTPS üzerinden (Cloudflare Tüneli veya Bulut adresinizle) açıp tarayıcı menüsünden 'Uygulamayı Yükle' / 'Ana Ekrana Ekle' seçeneğine tıklayın."
  );
}

export function isMobileViewport() {
  return window.innerWidth <= 900;
}

export function closeMobileSidebar() {
  const sb = document.getElementById("sidebar");
  const bd = document.getElementById("sidebarBackdrop");
  if (sb) sb.classList.remove("mobile-open");
  if (bd) bd.classList.add("hidden");
}

export function toggleSidebarResponsive() {
  const sb = document.getElementById("sidebar");
  const bd = document.getElementById("sidebarBackdrop");
  if (!sb) return;
  if (isMobileViewport()) {
    const opening = !sb.classList.contains("mobile-open");
    sb.classList.toggle("mobile-open", opening);
    sb.classList.remove("collapsed");
    if (bd) bd.classList.toggle("hidden", !opening);
  } else {
    const collapsed = sb.classList.toggle("collapsed");
    try {
      localStorage.setItem("relay_sidebar_collapsed", collapsed ? "1" : "0");
    } catch (_e) {}
  }
}

export async function loadRemoteStatus() {
  try {
    const [data, bridge] = await Promise.all([
      apiFetch("/api/remote/status"),
      apiFetch("/api/bridge/status").catch(() => null),
    ]);
    _remoteCache = data;
    if (bridge) updatePcBridgeUi(bridge);
    renderRemoteSettingsCard(data);
  } catch (_e) {
    // ignore if offline
  }
}

export function renderRemoteSettingsCard(data) {
  const box = document.getElementById("remoteAccessBody");
  const badge = document.getElementById("remoteStatusBadge");
  if (!box || !data) return;

  if (badge) {
    if (data.enabled && data.has_pin) {
      badge.textContent = "● Aktif (PIN Korumalı)";
      badge.style.color = "#4ade80";
    } else if (data.has_pin) {
      badge.textContent = "○ Kapalı";
      badge.style.color = "var(--text-muted)";
    } else {
      badge.textContent = "○ PIN Belirlenmedi";
      badge.style.color = "#fbbf24";
    }
  }

  const net = data.network || {};
  const tunnel = data.tunnel || {};
  const tunnelUrl = tunnel.running && tunnel.url ? tunnel.url : null;
  const lanUrls = net.lan_urls || [];
  const tsUrls = net.tailscale_urls || [];
  const allUrls = [...(tunnelUrl ? [tunnelUrl] : []), ...lanUrls, ...tsUrls];
  if (!_selectedQrUrl || !allUrls.includes(_selectedQrUrl)) {
    _selectedQrUrl = allUrls[0] || net.primary_url || "";
  }

  // If user opened Settings from a phone/tablet (not host PC), show Install App + Cloud Bridge info + Logout
  if (!data.is_local) {
    const bridgeBoxHtml =
      _bridgeCache && _bridgeCache.is_cloud
        ? `
          <div style="padding:8px 10px;border-radius:10px;background:var(--bg-root);border:1px solid var(--border);display:flex;flex-direction:column;gap:6px;margin-top:8px;">
            <div style="font-size:12px;font-weight:600;color:var(--text-primary);">
              🖥️ Windows PC Agent Köprüsü:
              ${
                _bridgeCache.pc_online
                  ? `<span style="color:#4ade80;margin-left:4px;">● Çevrimiçi (${escapeHtml(_bridgeCache.worker?.hostname || "PC")})</span>`
                  : `<span style="color:var(--text-muted);margin-left:4px;">○ Çevrimdışı (Sohbet 7/24 aktif)</span>`
              }
            </div>
            ${
              _bridgeCache.bridge_token
                ? `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                     <code style="font-size:11px;word-break:break-all;flex:1;">${escapeHtml(_bridgeCache.bridge_token)}</code>
                     <button type="button" class="btn btn-sm copy-cmd-btn" data-cmd="${escapeHtml(_bridgeCache.bridge_token)}">Köprü Anahtarını Kopyala</button>
                   </div>`
                : ""
            }
          </div>
        `
        : "";
    box.innerHTML = `
      <div style="font-size:12px;color:var(--text-secondary);line-height:1.5;">
        Bu cihaza uzaktan (PIN doğrulamalı) bağlısınız.
      </div>
      ${bridgeBoxHtml}
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
        ${
          !isStandalonePwa()
            ? `<button type="button" id="btnRemoteInstallApp" class="btn btn-sm btn-primary">📲 Tam Ekran Uygulama Olarak Kur</button>`
            : `<span style="font-size:11.5px;color:#4ade80;align-self:center;">✓ Tam ekran uygulama modunda çalışıyor</span>`
        }
        <button type="button" id="btnRemoteDeviceLogout" class="btn btn-sm btn-danger">🔒 Bu Cihazdan Çıkış Yap</button>
      </div>
    `;
    const btnInst = document.getElementById("btnRemoteInstallApp");
    if (btnInst) btnInst.onclick = () => triggerPwaInstall();
    const btnOut = document.getElementById("btnRemoteDeviceLogout");
    if (btnOut) {
      btnOut.onclick = async () => {
        await apiFetch("/api/remote/logout", { method: "POST" });
        location.reload();
      };
    }
    return;
  }

  const qrSvg = (data.qr_svgs && data.qr_svgs[_selectedQrUrl]) || "";
  const urlRowsHtml = allUrls.length
    ? allUrls
        .map((u) => {
          const isCf = u === tunnelUrl;
          const isTs = tsUrls.includes(u);
          const tag = isCf ? "🌐 HTTPS • Her Yerden" : isTs ? "Tailscale" : "Ev Wi-Fi";
          const tagStyle = isCf
            ? 'style="background:rgba(16,185,129,0.16);color:#6ee7b7;border-color:rgba(52,211,153,0.4);"'
            : "";
          const active = u === _selectedQrUrl ? "active" : "";
          return `
            <div class="remote-url-row ${active}">
              <button type="button" class="remote-url-pick" data-qr-url="${escapeHtml(u)}" title="QR kodunu bu adres için göster">
                <span class="mode-tag" ${tagStyle}>${tag}</span>
                <code>${escapeHtml(u)}</code>
              </button>
              <button type="button" class="btn btn-sm copy-cmd-btn" data-cmd="${escapeHtml(u)}">Kopyala</button>
            </div>
          `;
        })
        .join("")
    : `<div style="font-size:12px;color:var(--text-muted);">Yerel ağ IP adresi bulunamadı. Wi-Fi bağlantınızı kontrol edin.</div>`;

  const tunnelErrHtml = tunnel.error
    ? `<div style="font-size:11.5px;color:#f87171;">⚠️ ${escapeHtml(tunnel.error)}</div>`
    : "";

  box.innerHTML = `
    <div class="remote-controls-row">
      <label class="mem-toggle-row" style="align-items:center;margin:0;">
        <input id="chkRemoteEnabled" type="checkbox" ${data.enabled ? "checked" : ""} />
        <span><b>Telefon &amp; Tablet Erişimini Aç</b> <span style="color:var(--text-muted);">(PC'den girerken PIN sormaz)</span></span>
      </label>
    </div>

    <div class="remote-pin-row">
      <input
        id="remotePinInput"
        type="password"
        inputmode="numeric"
        class="search-input"
        style="flex:1;min-width:150px;font-size:12.5px;padding:6px 10px;"
        placeholder="${data.has_pin ? "Yeni PIN gir (en az 6 karakter)" : "En az 6 haneli erişim PIN'i belirle (örn: 482915)"}"
      />
      <button type="button" id="btnSaveRemotePin" class="btn btn-sm btn-primary">${data.has_pin ? "PIN Güncelle" : "PIN Kaydet & Aç"}</button>
      ${
        data.has_pin
          ? `<button type="button" id="btnRemoteLogoutAll" class="btn btn-sm" title="Bağlı tüm telefon/tablet oturumlarını kapat">🔒 Cihazları Çıkar</button>`
          : ""
      }
    </div>

    <!-- Cloudflare HTTPS Tunnel (Anywhere Access — zero phone app needed!) -->
    <div class="remote-tunnel-box" style="padding:8px 10px;border-radius:10px;background:var(--bg-root);border:1px solid var(--border);display:flex;flex-direction:column;gap:7px;">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <span style="font-size:12px;font-weight:600;color:var(--text-primary);">
          🌐 Her Yerden Erişim (Cloudflare HTTPS)
          ${
            tunnelUrl
              ? '<span style="color:#4ade80;font-weight:700;margin-left:6px;">● Canlı</span>'
              : '<span style="color:var(--text-muted);font-weight:400;margin-left:6px;">Telefona uygulama gerekmez</span>'
          }
        </span>
        ${
          tunnelUrl
            ? `<button type="button" id="btnStopCfTunnel" class="btn btn-sm btn-danger">■ Tüneli Kapat</button>`
            : `<button type="button" id="btnStartCfTunnel" class="btn btn-sm btn-primary" ${
                tunnel.starting ? "disabled" : ""
              }>${tunnel.starting ? "⏳ Başlatılıyor..." : "🌐 HTTPS Tünelini Başlat"}</button>`
        }
      </div>
      <label class="mem-toggle-row" style="align-items:center;margin:0;font-size:11.5px;">
        <input id="chkTunnelAutostart" type="checkbox" ${data.tunnel_autostart ? "checked" : ""} />
        <span>Relay açıldığında Cloudflare HTTPS tünelini otomatik başlat</span>
      </label>
      ${tunnelErrHtml}
    </div>

    <div id="remoteMsgHint" style="font-size:11.5px;color:var(--text-muted);"></div>

    <div class="remote-connect-grid">
      <div class="remote-urls-col">
        <div style="font-size:11.5px;font-weight:600;color:var(--text-secondary);margin-bottom:4px;">Bağlantı Adresleri (QR için tıklayın)</div>
        ${urlRowsHtml}
        <div style="font-size:11px;color:var(--text-muted);margin-top:6px;line-height:1.45;">
          💡 Telefon/tablet kamerasıyla QR kodu okutup açın, PIN'inizi girin ve <b>"Ana Ekrana Ekle"</b> diyerek uygulama gibi kullanın. HTTPS tüneli açıkken okuldan / 4G'den mikrofon dikte dahil her şey çalışır.
        </div>
      </div>
      ${
        qrSvg
          ? `<div class="remote-qr-box" title="${escapeHtml(_selectedQrUrl)}">${qrSvg}<div class="remote-qr-cap">${escapeHtml(_selectedQrUrl)}</div></div>`
          : ""
      }
    </div>
  `;

  const hintEl = document.getElementById("remoteMsgHint");
  const showHint = (msg, isErr = false) => {
    if (!hintEl) return;
    hintEl.textContent = msg;
    hintEl.style.color = isErr ? "#f87171" : "#4ade80";
  };

  const chk = document.getElementById("chkRemoteEnabled");
  if (chk) {
    chk.onchange = async () => {
      try {
        const res = await apiFetch("/api/remote/config", {
          method: "POST",
          body: { enabled: chk.checked },
        });
        _remoteCache = res;
        renderRemoteSettingsCard(res);
      } catch (err) {
        chk.checked = !chk.checked;
        showHint(err.message || "Önce en az 6 haneli PIN belirleyin.", true);
      }
    };
  }

  const btnPin = document.getElementById("btnSaveRemotePin");
  if (btnPin) {
    btnPin.onclick = async () => {
      const inp = document.getElementById("remotePinInput");
      const pin = (inp?.value || "").trim();
      if (pin.length < 6) {
        showHint("PIN güvenlik gereği en az 6 karakter olmalıdır.", true);
        return;
      }
      btnPin.disabled = true;
      try {
        const res = await apiFetch("/api/remote/config", {
          method: "POST",
          body: { pin, enabled: true },
        });
        _remoteCache = res;
        renderRemoteSettingsCard(res);
        showHint("✓ PIN kaydedildi ve uzaktan erişim açıldı!", false);
      } catch (err) {
        showHint(err.message || "PIN kaydedilemedi.", true);
      } finally {
        btnPin.disabled = false;
      }
    };
  }

  const btnOutAll = document.getElementById("btnRemoteLogoutAll");
  if (btnOutAll) {
    btnOutAll.onclick = async () => {
      await apiFetch("/api/remote/logout-all", { method: "POST" });
      showHint("✓ Tüm mobil/tablet oturumları sonlandırıldı.", false);
    };
  }

  const btnStartCf = document.getElementById("btnStartCfTunnel");
  if (btnStartCf) {
    btnStartCf.onclick = async () => {
      btnStartCf.disabled = true;
      btnStartCf.textContent = "⏳ Tünel açılıyor...";
      showHint("Cloudflare HTTPS tüneli hazırlanıyor (3-6 sn)...", false);
      try {
        const res = await apiFetch("/api/remote/tunnel/start", { method: "POST" });
        _remoteCache = res;
        if (res.tunnel?.url) _selectedQrUrl = res.tunnel.url;
        renderRemoteSettingsCard(res);
      } catch (err) {
        btnStartCf.disabled = false;
        btnStartCf.textContent = "🌐 HTTPS Tünelini Başlat";
        showHint(err.message || "Tünel başlatılamadı.", true);
      }
    };
  }

  const btnStopCf = document.getElementById("btnStopCfTunnel");
  if (btnStopCf) {
    btnStopCf.onclick = async () => {
      btnStopCf.disabled = true;
      try {
        const res = await apiFetch("/api/remote/tunnel/stop", { method: "POST" });
        _remoteCache = res;
        _selectedQrUrl = null;
        renderRemoteSettingsCard(res);
      } catch (err) {
        btnStopCf.disabled = false;
        showHint(err.message || "Tünel durdurulamadı.", true);
      }
    };
  }

  const chkAuto = document.getElementById("chkTunnelAutostart");
  if (chkAuto) {
    chkAuto.onchange = async () => {
      try {
        const res = await apiFetch("/api/remote/config", {
          method: "POST",
          body: { tunnel_autostart: chkAuto.checked },
        });
        _remoteCache = res;
      } catch (err) {
        chkAuto.checked = !chkAuto.checked;
        showHint(err.message || "Ayar kaydedilemedi.", true);
      }
    };
  }

  box.querySelectorAll("[data-qr-url]").forEach((btn) => {
    btn.onclick = () => {
      _selectedQrUrl = btn.getAttribute("data-qr-url");
      if (_remoteCache) renderRemoteSettingsCard(_remoteCache);
    };
  });
}

export function bindRemoteAndMobileEvents() {
  const bd = document.getElementById("sidebarBackdrop");
  if (bd) {
    bd.onclick = () => closeMobileSidebar();
  }
  const insideCollapse = document.getElementById("btnCollapseSidebarInside");
  if (insideCollapse) {
    insideCollapse.onclick = () => toggleSidebarResponsive();
  }
  // Restore persisted desktop collapsed sidebar preference
  if (!isMobileViewport()) {
    try {
      if (localStorage.getItem("relay_sidebar_collapsed") === "1") {
        document.getElementById("sidebar")?.classList.add("collapsed");
      }
    } catch (_e) {}
  }
  // Ctrl+B / Cmd+B toggles left sidebar cleanly anywhere
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "b") {
      const tag = (document.activeElement?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || document.activeElement?.isContentEditable) return;
      e.preventDefault();
      toggleSidebarResponsive();
    }
  });
  window.addEventListener("resize", () => {
    if (!isMobileViewport()) {
      closeMobileSidebar();
    }
  });
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    _deferredInstallPrompt = e;
    syncInstallButtonVisibility();
  });
  window.addEventListener("appinstalled", () => {
    _deferredInstallPrompt = null;
    syncInstallButtonVisibility();
  });
  const topBtn = document.getElementById("btnInstallPwaTop");
  if (topBtn) {
    topBtn.onclick = () => {
      document.getElementById("topbarMoreMenu")?.classList.add("hidden");
      triggerPwaInstall();
    };
  }
  syncInstallButtonVisibility();
}
