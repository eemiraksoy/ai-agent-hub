import { apiFetch } from "./api.js";
import { escapeHtml } from "./state.js";

let _remoteCache = null;
let _selectedQrUrl = null;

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
    sb.classList.toggle("collapsed");
  }
}

export async function loadRemoteStatus() {
  try {
    const data = await apiFetch("/api/remote/status");
    _remoteCache = data;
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

  // If user opened Settings from a phone/tablet (not host PC), show clean Logout control
  if (!data.is_local) {
    box.innerHTML = `
      <div style="font-size:12px;color:var(--text-secondary);line-height:1.5;">
        Bu cihaza uzaktan (PIN doğrulamalı) bağlısınız. Güvenlik gereği uzaktan erişim ve PIN ayarları yalnızca ana bilgisayardan değiştirilebilir.
      </div>
      <div>
        <button type="button" id="btnRemoteDeviceLogout" class="btn btn-sm btn-danger">🔒 Bu Cihazdan Çıkış Yap</button>
      </div>
    `;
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
        placeholder="${data.has_pin ? "Yeni PIN gir (değiştirmek için)" : "En az 4 haneli erişim PIN'i belirle (örn: 4829)"}"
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
        showHint(err.message || "Önce en az 4 haneli PIN belirleyin.", true);
      }
    };
  }

  const btnPin = document.getElementById("btnSaveRemotePin");
  if (btnPin) {
    btnPin.onclick = async () => {
      const inp = document.getElementById("remotePinInput");
      const pin = (inp?.value || "").trim();
      if (pin.length < 4) {
        showHint("PIN en az 4 karakter olmalıdır.", true);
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
  window.addEventListener("resize", () => {
    if (!isMobileViewport()) {
      closeMobileSidebar();
    }
  });
}
