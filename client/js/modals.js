import { apiFetch } from "./api.js";
import { renderMessages } from "./messages.js";
import { loadRemoteStatus } from "./remote.js";
import { appendDraftForThread, loadHealth, saveCurrentThreadDraft } from "./sidebar.js";
import { escapeHtml, getProviderMeta, state } from "./state.js";

// ------------------------------------------------------------------
// Live Diff Drawer
// ------------------------------------------------------------------
export async function refreshDiff() {
  if (!state.activeThread || state.selectedMode !== "agent") return;
  try {
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/diff`);
    const files = data.files || [];
    document.getElementById("diffCountBadge").textContent = String(files.length);
    document.getElementById("diffEngineLabel").textContent =
      data.engine === "git"
        ? `Git (${data.branch || "HEAD"})`
        : "Yerel Snapshot Karşılaştırması";

    const filesEl = document.getElementById("diffFilesList");
    if (!files.length) {
      filesEl.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:6px;">Henüz dosya değişikliği yok.</div>`;
    } else {
      filesEl.innerHTML = files
        .map((f) => {
          const sym = f.status === "added" ? "+" : f.status === "deleted" ? "-" : "~";
          const stats =
            f.additions || f.deletions
              ? `<span style="color:#86efac">+${f.additions}</span> <span style="color:#fca5a5">-${f.deletions}</span>`
              : `<span>${escapeHtml(f.status)}</span>`;
          return `<div class="diff-file-row"><span>${sym} ${escapeHtml(f.path)}</span><span>${stats}</span></div>`;
        })
        .join("");
    }

    const diffEl = document.getElementById("diffContent");
    if (!data.unified_diff) {
      diffEl.innerHTML = `<div style="color:var(--text-muted);padding:12px;">Satır farkı bulunmuyor.</div>`;
    } else {
      diffEl.innerHTML = data.unified_diff
        .split("\n")
        .map((ln) => {
          let cls = "";
          if (ln.startsWith("+++") || ln.startsWith("---")) cls = "hdr";
          else if (ln.startsWith("@@")) cls = "hunk";
          else if (ln.startsWith("+")) cls = "add";
          else if (ln.startsWith("-")) cls = "del";
          return `<div class="diff-line ${cls}">${escapeHtml(ln)}</div>`;
        })
        .join("");
    }
  } catch (_e) {
    // ignore diff errors silently
  }
}

export function closeDiffDrawer() {
  state.diffOpen = false;
  document.getElementById("diffDrawer").classList.add("hidden");
}

// ------------------------------------------------------------------
// Modals: Health, Folder Picker, Summary
// ------------------------------------------------------------------
export async function loadUpdateStatus(checkRemote = false) {
  try {
    const st = await apiFetch("/api/update/status");
    const badge = document.getElementById("updateVersionBadge");
    if (badge) badge.textContent = `v${st.version || "1.0.0"}`;
    const repoInp = document.getElementById("updateRepoInput");
    if (repoInp && !repoInp.value) repoInp.value = st.repo || "";
    const tokInp = document.getElementById("updateTokenInput");
    if (tokInp) {
      tokInp.placeholder = st.has_token
        ? "Token kayıtlı (değiştirmek için yenisini girin)"
        : "GitHub Token (sadece gizli repo için)";
    }
  } catch {
    // ignore
  }
  if (checkRemote) {
    await checkForAppUpdate(true);
  }
}

export async function checkForAppUpdate(silent = false) {
  const statusEl = document.getElementById("updateStatusText");
  const applyBtn = document.getElementById("btnApplyUpdate");
  const bannerBtn = document.getElementById("btnUpdateBanner");
  if (!silent && statusEl) {
    statusEl.textContent = "GitHub üzerinden son sürüm kontrol ediliyor...";
  }
  try {
    const res = await apiFetch("/api/update/check");
    if (!res.ok) {
      if (!silent && statusEl) {
        statusEl.textContent = res.error || "Güncelleme kontrol edilemedi.";
      }
      if (applyBtn) applyBtn.classList.add("hidden");
      if (bannerBtn) bannerBtn.classList.add("hidden");
      return res;
    }
    if (res.update_available) {
      const notes = res.notes ? ` — ${res.notes}` : "";
      if (statusEl) {
        statusEl.innerHTML = `<span style="color:#86efac;font-weight:600;">✨ Yeni sürüm hazır: v${escapeHtml(res.latest_version)}</span>${escapeHtml(notes)}`;
      }
      if (applyBtn) {
        applyBtn.textContent = `⬆ v${res.latest_version} Sürümüne Güncelle`;
        applyBtn.classList.remove("hidden");
      }
      if (bannerBtn) {
        bannerBtn.textContent = `⬆ Güncelle (v${res.latest_version})`;
        bannerBtn.title = `Yeni sürüm v${res.latest_version}${notes}`;
        bannerBtn.classList.remove("hidden");
      }
    } else {
      if (!silent && statusEl) {
        statusEl.innerHTML = `<span style="color:#93c5fd;">✓ Uygulama güncel (v${escapeHtml(res.current_version)}).</span>`;
      }
      if (applyBtn) applyBtn.classList.add("hidden");
      if (bannerBtn) bannerBtn.classList.add("hidden");
    }
    return res;
  } catch (err) {
    if (!silent && statusEl) {
      statusEl.textContent = `Kontrol hatası: ${err.message}`;
    }
    return null;
  }
}

export async function applyAppUpdate() {
  if (!confirm("Uygulama GitHub'daki son sürüme güncellenip otomatik yeniden başlatılacak.\nSohbet geçmişiniz (data/) korunur. Devam edilsin mi?")) {
    return;
  }
  const applyBtn = document.getElementById("btnApplyUpdate");
  const bannerBtn = document.getElementById("btnUpdateBanner");
  const statusEl = document.getElementById("updateStatusText");
  if (applyBtn) {
    applyBtn.disabled = true;
    applyBtn.textContent = "⏳ Güncelleniyor...";
  }
  if (bannerBtn) {
    bannerBtn.disabled = true;
    bannerBtn.textContent = "⏳ Güncelleniyor...";
  }
  if (statusEl) statusEl.textContent = "Güncel dosyalar indiriliyor ve uygulanıyor...";
  try {
    const res = await apiFetch("/api/update/apply", { method: "POST" });
    if (statusEl) {
      statusEl.innerHTML = `<span style="color:#86efac;">✓ v${escapeHtml(res.new_version)} yüklendi (${res.updated_files_count} dosya). Sunucu yeniden başlatılıyor...</span>`;
    }
    setTimeout(() => {
      window.location.reload();
    }, 3200);
  } catch (err) {
    alert(`Güncelleme hatası: ${err.message}`);
    if (applyBtn) {
      applyBtn.disabled = false;
      applyBtn.textContent = "⬆ Şimdi Güncelle";
    }
    if (bannerBtn) {
      bannerBtn.disabled = false;
      bannerBtn.textContent = "⬆ Güncelle";
    }
  }
}

export async function openHealthModal() {
  await loadHealth();
  const container = document.getElementById("healthCardsContainer");
  container.innerHTML = state.providersHealth
    .map((p) => {
      const badge = p.installed
        ? `<span style="color:#4ade80;font-weight:700;">● Hazır</span>`
        : `<span style="color:#fbbf24;font-weight:700;">● Kurulum Gerekli</span>`;
      return `
        <div class="provider-health-card">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <span class="ai-pill ${escapeHtml(p.provider)}" style="font-size:12.5px;padding:3px 10px;">
              ${escapeHtml(p.label)}
            </span>
            ${badge}
          </div>
          <div style="font-size:12.5px;color:var(--text-secondary);">${escapeHtml(p.note || "")}</div>
          ${
            p.executable
              ? `<div style="font-size:11.5px;font-family:Consolas,monospace;color:var(--text-muted);">Yol: ${escapeHtml(p.executable)}</div>`
              : ""
          }
          ${
            !p.installed && p.install_command
              ? `<div style="background:var(--bg-root);padding:8px 10px;border-radius:7px;border:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px;">
                  <code style="font-family:Consolas,monospace;font-size:12px;color:#93c5fd;">${escapeHtml(p.install_command)}</code>
                  <button class="btn btn-sm copy-cmd-btn" data-cmd="${escapeHtml(p.install_command)}">Kopyala</button>
                 </div>`
              : ""
          }
          <div style="display:flex;gap:6px;align-items:center;margin-top:2px;">
            <input
              type="text"
              class="search-input custom-bin-input"
              data-prov="${escapeHtml(p.provider)}"
              value="${escapeHtml(p.custom_path || "")}"
              placeholder="Özel çalıştırılabilir dosya yolu (isteğe bağlı)"
              style="font-size:12px;padding:5px 8px;"
            />
            <button class="btn btn-sm save-bin-btn" data-prov="${escapeHtml(p.provider)}">Kaydet</button>
          </div>
        </div>
      `;
    })
    .join("");
  document.getElementById("healthModal").classList.remove("hidden");
  loadUpdateStatus(false);
  loadRemoteStatus();
  loadVoiceDictionaryUI();
}

export async function openFolderModal(initialPath) {
  const startPath =
    initialPath !== undefined ? initialPath : state.selectedProjectPath || "";
  await navigateFolderBrowser(startPath);
  document.getElementById("folderModal").classList.remove("hidden");
}

export async function navigateFolderBrowser(targetPath = "") {
  const data = await apiFetch(`/api/fs/list?path=${encodeURIComponent(targetPath)}`);
  state.folderBrowserCurrent = data.current;
  document.getElementById("folderCurrentInput").value = data.current;
  document.getElementById("btnUpFolder").dataset.parent = data.parent || "";

  document.getElementById("folderShortcuts").innerHTML = (data.shortcuts || [])
    .map(
      (s) =>
        `<button class="btn btn-sm folder-shortcut-btn" data-path="${escapeHtml(s.path)}">📁 ${escapeHtml(s.label)}</button>`
    )
    .join("");

  const dirList = document.getElementById("folderDirList");
  if (!data.directories.length) {
    dirList.innerHTML = `<div style="padding:14px;color:var(--text-muted);font-size:12.5px;">Alt klasör bulunmuyor.</div>`;
  } else {
    dirList.innerHTML = data.directories
      .map(
        (d) =>
          `<div class="dir-row" data-path="${escapeHtml(d.path)}">📁 <span>${escapeHtml(d.name)}</span></div>`
      )
      .join("");
  }
}

// ------------------------------------------------------------------
// Themes, Font Size, Templates, Projects, Export, Voice, Cmd Palette
// ------------------------------------------------------------------
export function applyAppearance(theme = state.theme, fontSize = state.fontSize) {
  state.theme = theme || "charcoal";
  state.fontSize = fontSize || "md";
  localStorage.setItem("aihub_theme", state.theme);
  localStorage.setItem("aihub_fontsize", state.fontSize);
  document.documentElement.setAttribute("data-theme", state.theme);
  document.documentElement.setAttribute("data-fontsize", state.fontSize);

  document.querySelectorAll(".theme-chip").forEach((el) => {
    el.classList.toggle("active", el.dataset.theme === state.theme);
  });
  document.querySelectorAll(".font-size-btn").forEach((el) => {
    el.classList.toggle("active", el.dataset.fontsize === state.fontSize);
  });
}

export async function loadTemplates() {
  try {
    const data = await apiFetch("/api/templates");
    state.templates = data.templates || [];
    renderTemplatesList();
  } catch {
    state.templates = [];
  }
}

export function renderTemplatesList() {
  const el = document.getElementById("templatesList");
  if (!el) return;
  if (!state.templates.length) {
    el.innerHTML = `<div style="font-size:12px;color:var(--text-muted);">Henüz kısayol şablonu yok.</div>`;
    return;
  }
  el.innerHTML = state.templates
    .map(
      (t, idx) => `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:7px;background:var(--bg-root);border:1px solid var(--border);font-size:12px;">
        <div style="min-width:0;flex:1;">
          <span class="slash-cmd">${escapeHtml(t.cmd)}</span>
          <span style="color:var(--text-secondary);margin-left:6px;">${escapeHtml(t.prompt.slice(0, 75))}${t.prompt.length > 75 ? "…" : ""}</span>
        </div>
        <button class="row-icon-btn del-tpl-btn" data-tpl-idx="${idx}" title="Sil">✕</button>
      </div>
    `
    )
    .join("");
}

export function renderSlashMenu(rawInput) {
  const menu = document.getElementById("slashMenu");
  if (!menu) return;
  if (!rawInput.startsWith("/") || rawInput.includes(" ")) {
    menu.classList.add("hidden");
    return;
  }
  const q = rawInput.toLowerCase();
  const builtIn = [
    { cmd: "/compact", prompt: "Sohbeti özetleyip bağlam penceresini sıkıştır (token tasarrufu)" },
    { cmd: "/compact local", prompt: "0 token ile hızlı yerel bağlam sıkıştırma" },
  ];
  const all = [...builtIn, ...state.templates].filter((x) =>
    x.cmd.toLowerCase().startsWith(q)
  );
  if (!all.length) {
    menu.classList.add("hidden");
    return;
  }
  menu.innerHTML = all
    .map(
      (x) => `
      <div class="slash-item" data-slash-cmd="${escapeHtml(x.cmd)}">
        <span class="slash-cmd">${escapeHtml(x.cmd)}</span>
        <span style="color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(x.prompt)}</span>
      </div>
    `
    )
    .join("");
  menu.classList.remove("hidden");
}

export function openProjectModal(projectObj = null) {
  state.editingProjectId = projectObj ? projectObj.id : null;
  document.getElementById("projectModalTitle").textContent = projectObj
    ? `📝 Proje Ayarları — ${projectObj.name}`
    : "📂 Yeni Proje / Ders Klasörü";
  document.getElementById("projNameInput").value = projectObj ? projectObj.name || "" : "";
  document.getElementById("projPathInput").value = projectObj ? projectObj.path || "" : "";
  document.getElementById("projInstructionsInput").value = projectObj
    ? projectObj.custom_instructions || ""
    : "";
  const delBtn = document.getElementById("btnDeleteProject");
  if (delBtn) delBtn.classList.toggle("hidden", !projectObj || !projectObj.id);
  document.getElementById("projectModal").classList.remove("hidden");
  document.getElementById("projNameInput").focus();
}

export function openMoveProjectModal(threadId) {
  state.movingThreadId = threadId;
  const listEl = document.getElementById("moveProjectList");
  const t = state.threads.find((x) => x.id === threadId);
  const currentProj = (t?.project_name || "").toLowerCase();

  let html = `
    <button class="btn" style="justify-content:flex-start;" data-assign-proj="" data-assign-path="">
      💬 Projeden Çıkar (Yakın zamanlılara taşı)
    </button>
  `;
  for (const p of state.projects) {
    const isCurrent = p.name.toLowerCase() === currentProj;
    html += `
      <button class="btn ${isCurrent ? "btn-primary" : ""}" style="justify-content:flex-start;" data-assign-proj="${escapeHtml(p.name)}" data-assign-path="${escapeHtml(p.path || "")}">
        📂 ${escapeHtml(p.name)} ${isCurrent ? " (Mevcut)" : ""}
      </button>
    `;
  }
  listEl.innerHTML = html;
  document.getElementById("moveProjectModal").classList.remove("hidden");
}

export function exportThreadMarkdown() {
  if (!state.activeThread || !state.messages.length) {
    alert("Dışa aktarılacak mesaj bulunmuyor.");
    return;
  }
  const title = state.activeThread.title || "Ders-Notu";
  const lines = [`# ${title}`, ""];
  for (const m of state.messages) {
    if (m.role === "system") continue;
    const who = m.role === "user" ? "## Kullanıcı" : `## ${getProviderMeta(m.provider, state.selectedMode).label}`;
    lines.push(who, "", m.content || "", "", "---", "");
  }
  const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const safeName = title.replace(/[\\/:*?"<>|]+/g, "_").slice(0, 60) || "sohbet";
  a.href = url;
  a.download = `${safeName}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  document.getElementById("exportModal").classList.add("hidden");
}

export function exportThreadPdf() {
  if (!state.activeThread || !state.messages.length) {
    alert("Yazdırılacak mesaj bulunmuyor.");
    return;
  }
  document.getElementById("exportModal").classList.add("hidden");
  const printTid = state.activeThread.id;
  const prevVisible = state.visibleMessageCount;
  const needExpand = state.messages.length > prevVisible;
  if (needExpand) {
    state.visibleMessageCount = state.messages.length;
    renderMessages(false);
  }
  let restored = false;
  let fallbackTimer = null;
  const restore = () => {
    if (restored) return;
    restored = true;
    if (fallbackTimer) clearTimeout(fallbackTimer);
    window.removeEventListener("afterprint", restore);
    if (needExpand && state.activeThread?.id === printTid) {
      state.visibleMessageCount = prevVisible;
      renderMessages(false);
    }
  };
  window.addEventListener("afterprint", restore);
  setTimeout(() => {
    window.print();
    fallbackTimer = setTimeout(restore, 60000);
  }, 180);
}

export async function loadVoiceStatus() {
  try {
    const st = await apiFetch("/api/voice/status");
    state.whisperAvailable = Boolean(st.whisper_available);
    state.voiceGpuAvailable = st.device === "cuda";
    const btn = document.getElementById("btnVoiceInput");
    if (btn) {
      const devLabel = st.device === "cuda" ? "GPU" : st.device ? "CPU" : "";
      const info = st.model ? `${st.model}${devLabel ? ` • ${devLabel}` : ""}` : "Yerel Whisper";
      btn.title = state.whisperAvailable
        ? `Sesli dikte (${info} — TR+EN teknik terimler, siz kapatana kadar açık kalır)`
        : "Sesli dikte (Tarayıcı mikrofonu — siz kapatana kadar açık kalır)";
    }
  } catch {
    state.whisperAvailable = false;
    state.voiceGpuAvailable = false;
  }
}

export function fixVoiceTechTerms(text) {
  // Used ONLY for browser Web Speech API fallback (Whisper already runs server-side apply_tech_fixes)
  const raw = String(text || "");
  const isElec = /\b(?:DCO|FLL|PLL|VCO|TDC|DAC|ADC|dither|NAND|frekans|kHz|MHz|GHz|jitter|Cadence|Verilog|Spectre)\b/i.test(raw);
  const isSoftLsp = /\b(?:server|client|protocol|language|neovim|vscode|ide|editor)\b/i.test(raw);
  let out = raw
    .replace(/\b[Cc]emini\b/g, "Gemini")
    .replace(/\b[Gg]eminay\b/g, "Gemini")
    .replace(/\b[Kk]lot\b/g, "Claude")
    .replace(/\b[Kk]lod\b/g, "Claude")
    .replace(/\b[Kk]odeks\b/g, "Codex")
    .replace(/\b[Dd]okling\b/g, "Docling")
    .replace(/\b[Mm]arkitdavn\b/g, "MarkItDown")
    .replace(/\b[Pp]ayton\b/g, "Python")
    .replace(/\b[Ll]ateks\b/g, "LaTeX")
    .replace(/\b[Mm]etle[bp]\b|\b[Mm]atlap\b/g, "MATLAB")
    .replace(/\b[Ss]imülink\b/g, "Simulink")
    .replace(/(^|[^\p{L}\p{N}_])[Kk](?:eyd[oıiu]ns|eyd[eıi]nz|adens)('?[\p{L}]+)?(?=$|[^\p{L}\p{N}_])/giu, (_, p, s) => `${p}${s ? `Cadence'${s.replace(/^'/, "")}` : "Cadence"}`)
    .replace(/(^|[^\p{L}\p{N}_])[Vv]erilo[gk]\s*[-]?\s*[Aa](?=$|[^\p{L}\p{N}_])/gu, "$1Verilog-A")
    .replace(/(^|[^\p{L}\p{N}_])[Vv]erilok('?(?:la|ta|tan|da|dan|u|a|un))?(?=$|[^\p{L}\p{N}_])/giu, (_, p, s) => `${p}${s ? `Verilog'${s.replace(/^'/, "")}` : "Verilog"}`)
    .replace(/(^|[^\p{L}\p{N}_])(?:decodur|dekod[uıe]r|dikod[ıi]r)('?[\p{L}]+)?(?=$|[^\p{L}\p{N}_])/giu, (_, p, s) => `${p}${s ? `decoder'${s.replace(/^'/, "")}` : "decoder"}`)
    .replace(/(^|[^\p{L}\p{N}_])(?:DITR|dit[eı]r)('?[\p{L}]+)?(?=$|[^\p{L}\p{N}_])/giu, (_, p, s) => `${p}${s ? `dither'${s.replace(/^'/, "")}` : "dither"}`)
    .replace(/(^|[^\p{L}\p{N}_])(?:lead|leyt|leyaut|leavt)\s+sonrası(?=$|[^\p{L}\p{N}_])/giu, "$1layout sonrası")
    .replace(/(^|[^\p{L}\p{N}_])(?:leyaut|leavt)(?=$|[^\p{L}\p{N}_])/giu, "$1layout")
    .replace(/(^|[^\p{L}\p{N}_])EMS(\s+simülasyon[\p{L}]*)(?=$|[^\p{L}\p{N}_])/gu, "$1AMS$2")
    .replace(/(^|[^\p{L}\p{N}_])modeleme([\p{L}]*)(?=$|[^\p{L}\p{N}_])/giu, "$1modelleme$2")
    .replace(/(^|[^\p{L}\p{N}_])modeley([\p{L}]+)(?=$|[^\p{L}\p{N}_])/giu, "$1modelley$2")
    .replace(/(^|[^\p{L}\p{N}_])nihayi(?=$|[^\p{L}\p{N}_])/giu, "$1nihai")
    .replace(/(^|[^\p{L}\p{N}_])projiyi(?=$|[^\p{L}\p{N}_])/giu, "$1projeyi")
    .replace(/(^|[^\p{L}\p{N}_])(FLL|PLL|DCO|VCO|devre|sistem|filtre|layout|şematik)\s+tasarı\s+mı\?/giu, "$1$2 tasarımı")
    .replace(/(^|[^\p{L}\p{N}_])block(lar[\p{L}]*)(?=$|[^\p{L}\p{N}_])/giu, "$1blok$2")
    .replace(/(^|[^\p{L}\p{N}_])bir\s+çoğu(?=$|[^\p{L}\p{N}_])/giu, "$1birçoğu");
  if (isElec && !isSoftLsp) {
    out = out.replace(/(^|[^\p{L}\p{N}_])LSP('?[\p{L}]+)?(?=$|[^\p{L}\p{N}_])/gu, (_, p, s) => `${p}${s ? `LSB'${s.replace(/^'/, "")}` : "LSB"}`);
  }
  return out;
}

function _clearVoiceNoticeBanner() {
  const old = document.getElementById("voiceStatusBanner");
  if (old) old.remove();
}

function _renderVoiceBanner(primaryMessage = "", { canPolish = false, undoPolish = null } = {}) {
  _clearVoiceNoticeBanner();
  const pendingCount = Array.isArray(state.voiceFailed) ? state.voiceFailed.length : 0;
  if (!primaryMessage && pendingCount === 0 && !canPolish && !undoPolish) return;

  const composer =
    document.querySelector("#composerWrap .composer-inner") ||
    document.getElementById("composerWrap");
  if (!composer) return;

  const bar = document.createElement("div");
  bar.id = "voiceStatusBanner";
  bar.style.cssText =
    "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;margin:0 0 6px 0;border-radius:8px;background:rgba(245,158,11,0.14);border:1px solid rgba(245,158,11,0.35);color:var(--text-primary);font-size:12px;";

  const msgSpan = document.createElement("span");
  if (primaryMessage && pendingCount > 0) {
    msgSpan.textContent = `${primaryMessage} (${pendingCount} bekleyen kayıt var)`;
  } else if (primaryMessage) {
    msgSpan.textContent = primaryMessage;
  } else if (pendingCount > 0) {
    msgSpan.textContent =
      pendingCount > 1
        ? `⚠️ ${pendingCount} başarısız ses kaydı bekliyor.`
        : "⚠️ 1 başarısız ses kaydı bekliyor.";
  } else if (canPolish) {
    msgSpan.textContent = "🎙️ Dikte eklendi. İsterseniz tüm mesajı AI ile temizleyebilirsiniz.";
  }
  bar.appendChild(msgSpan);

  const actions = document.createElement("div");
  actions.style.cssText = "display:flex;gap:6px;flex-shrink:0;";
  if (undoPolish) {
    const undoBtn = document.createElement("button");
    undoBtn.type = "button";
    undoBtn.textContent = "↩ Geri al";
    undoBtn.title = "Düzeltme öncesi metne dön";
    undoBtn.style.cssText =
      "padding:2px 8px;border-radius:6px;border:1px solid rgba(148,163,184,0.55);background:rgba(148,163,184,0.16);color:var(--text-primary);cursor:pointer;font-size:12px;";
    undoBtn.onclick = () => {
      const inp = document.getElementById("promptInput");
      const curKey = state.activeThread?.id || "__new__";
      if (inp && curKey === undoPolish.threadKey && inp.value === undoPolish.polished) {
        inp.value = undoPolish.original;
        saveCurrentThreadDraft();
        inp.dispatchEvent(new Event("input"));
        _renderVoiceBanner("↩ Önceki metne dönüldü.");
      } else {
        _renderVoiceBanner("ℹ️ Metin veya sohbet değiştiği için geri alınmadı.");
      }
    };
    actions.appendChild(undoBtn);
  }
  if (canPolish) {
    const polishBtn = document.createElement("button");
    polishBtn.type = "button";
    polishBtn.textContent = "✨ Tüm mesajı düzelt";
    polishBtn.title =
      "İsteğe bağlı: Tüm mesaj kutusunu kurulu ilk AI CLI'ına (önce Gemini) göndererek imla/noktalama temizler (ses yerelde kalır; sayı, birim ve olumsuzluklar korunur)";
    polishBtn.style.cssText =
      "padding:2px 8px;border-radius:6px;border:1px solid rgba(99,102,241,0.55);background:rgba(99,102,241,0.18);color:var(--text-primary);cursor:pointer;font-size:12px;";
    polishBtn.onclick = () => _polishPromptInputWithAI(polishBtn);
    actions.appendChild(polishBtn);
  }
  if (pendingCount > 0) {
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.textContent = pendingCount > 1 ? `Tekrar Dene (${pendingCount})` : "Tekrar Dene";
    retryBtn.style.cssText =
      "padding:2px 8px;border-radius:6px;border:1px solid rgba(245,158,11,0.6);background:rgba(245,158,11,0.22);color:var(--text-primary);cursor:pointer;font-size:12px;";
    retryBtn.onclick = () => _retryNextFailedVoice();
    actions.appendChild(retryBtn);

    const dropBtn = document.createElement("button");
    dropBtn.type = "button";
    dropBtn.textContent = "Kaydı sil";
    dropBtn.title = "Sıradaki başarısız kaydı kalıcı olarak sil";
    dropBtn.style.cssText =
      "padding:2px 7px;border-radius:6px;border:1px solid rgba(239,68,68,0.45);background:transparent;color:var(--text-secondary);cursor:pointer;font-size:11px;";
    dropBtn.onclick = () => {
      state.voiceFailed.shift();
      _renderVoiceBanner("");
    };
    actions.appendChild(dropBtn);
  }
  if (primaryMessage || canPolish || undoPolish) {
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.title = "Bildirimi kapat";
    closeBtn.textContent = "✕";
    closeBtn.style.cssText = "padding:2px 6px;border:none;background:transparent;color:var(--text-secondary);cursor:pointer;";
    closeBtn.onclick = () => _renderVoiceBanner("");
    actions.appendChild(closeBtn);
  }
  bar.appendChild(actions);
  composer.insertBefore(bar, composer.firstChild);
}

async function _polishPromptInputWithAI(btn) {
  const inp = document.getElementById("promptInput");
  const text = (inp?.value || "").trim();
  if (!text) return;
  const targetKey = state.activeThread?.id || "__new__";
  const snapshot = inp.value;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Düzeltiliyor…";
  }
  try {
    const res = await apiFetch("/api/voice/polish", {
      method: "POST",
      body: { text },
    });
    if (res.rejected) {
      _renderVoiceBanner(`⚠️ Düzeltme güvenlik filtresine takıldı: ${res.reason}`);
      return;
    }
    const curKey = state.activeThread?.id || "__new__";
    if (curKey === targetKey && inp.value === snapshot && res.text) {
      inp.value = res.text;
      const appliedValue = inp.value;
      saveCurrentThreadDraft();
      inp.dispatchEvent(new Event("input"));
      _renderVoiceBanner("✨ Mesaj temizlendi.", {
        undoPolish: { threadKey: targetKey, original: snapshot, polished: appliedValue },
      });
    } else {
      _renderVoiceBanner("ℹ️ Metin veya sohbet değiştiği için düzeltme uygulanmadı.");
    }
  } catch (err) {
    _renderVoiceBanner(`⚠️ Düzeltme başarısız: ${err.message}`);
  }
}

export function appendDictatedText(
  text,
  { skipClientFixes = false, targetThreadKey = null, selection = null, initialValue = null } = {}
) {
  const clean = (skipClientFixes ? String(text || "") : fixVoiceTechTerms(text)).trim();
  if (!clean) return { savedToDraft: false };
  const currentKey = state.activeThread?.id || "__new__";
  if (targetThreadKey && targetThreadKey !== currentKey) {
    // User switched threads while transcribing -> save safely into the original thread's draft!
    appendDraftForThread(targetThreadKey, clean);
    return { savedToDraft: true };
  }
  const inp = document.getElementById("promptInput");
  if (!inp) return { savedToDraft: false };
  const canUseSelection =
    selection &&
    (initialValue === null || inp.value === initialValue) &&
    typeof selection.start === "number" &&
    typeof selection.end === "number" &&
    selection.start >= 0 &&
    selection.end <= inp.value.length;
  if (canUseSelection) {
    const before = inp.value.slice(0, selection.start);
    const after = inp.value.slice(selection.end);
    const needLeadSpace = before && !/\s$/.test(before);
    const needTrailSpace = after && !/^\s/.test(after);
    const insert = `${needLeadSpace ? " " : ""}${clean}${needTrailSpace ? " " : ""}`;
    inp.value = before + insert + after;
    const caret = before.length + insert.length;
    inp.selectionStart = inp.selectionEnd = caret;
  } else {
    inp.value = inp.value ? `${inp.value.trimEnd()} ${clean}` : clean;
  }
  // Persist draft synchronously so a concurrent thread switch cannot overwrite the dictated text
  saveCurrentThreadDraft();
  inp.dispatchEvent(new Event("input"));
  inp.focus();
  return { savedToDraft: false };
}

async function _uploadAndTranscribeVoice(job) {
  const btn = document.getElementById("btnVoiceInput");
  state.voiceTranscribing = true;
  state.voiceJob = job;
  if (btn) {
    btn.classList.remove("voice-recording");
    btn.disabled = true;
    btn.textContent = "⏳";
  }
  try {
    const fd = new FormData();
    fd.append("audio", job.blob, "dictation.webm");
    fd.append("language", "tr");
    if (job.threadId) {
      fd.append("thread_id", job.threadId);
    }
    const res = await fetch("/api/voice/transcribe", {
      method: "POST",
      headers: { "X-Relay-Client": "1" },
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Ses çözümlenemedi");
    const txt = String(data.text || "").trim();
    if (!txt) {
      job.selection = null;
      job.initialValue = null;
      // Rotate to back of queue so a repeatedly empty clip never blocks other queued recordings
      state.voiceFailed = [...state.voiceFailed.filter((j) => j !== job), job];
      _renderVoiceBanner("🎙️ Konuşma algılanmadı. İsterseniz tekrar deneyebilirsiniz.");
      return;
    }
    // Remove ONLY this job from failed queue; preserve any other queued failed recordings!
    state.voiceFailed = state.voiceFailed.filter((j) => j !== job);
    const { savedToDraft } = appendDictatedText(txt, {
      skipClientFixes: true,
      targetThreadKey: job.threadKey,
      selection: job.selection,
      initialValue: job.initialValue,
    });
    const notices = [];
    if (savedToDraft) notices.push("🎙️ Dikte metni kaydı başlattığınız sohbetin taslağına kaydedildi.");
    if (data.warning) notices.push(`⚠️ ${data.warning}`);
    _renderVoiceBanner(notices.join(" "), { canPolish: !savedToDraft });
  } catch (err) {
    job.selection = null;
    job.initialValue = null;
    state.voiceFailed = [...state.voiceFailed.filter((j) => j !== job), job];
    _renderVoiceBanner(`⚠️ Dikte hatası (${err.message}). Kaydınız korundu.`);
  } finally {
    state.voiceTranscribing = false;
    state.voiceActive = false;
    state.voiceRecorder = null;
    if (state.voiceJob === job) state.voiceJob = null;
    if (btn) {
      btn.disabled = false;
      btn.classList.remove("voice-recording");
      btn.textContent = "🎙️";
    }
  }
}

async function _retryNextFailedVoice() {
  if (state.voiceTranscribing || state.voiceStarting || state.voiceActive) return;
  if (!Array.isArray(state.voiceFailed) || !state.voiceFailed.length) return;
  const nextJob = state.voiceFailed[0];
  await _uploadAndTranscribeVoice(nextJob);
}

function _stopMediaStream(stream) {
  if (!stream) return;
  try {
    stream.getTracks().forEach((t) => t.stop());
  } catch {
    // ignore
  }
}

let _livePreviewSession = null;

function _renderLivePreviewStrip(text) {
  let el = document.getElementById("voiceLivePreview");
  if (!text) {
    if (el) el.remove();
    return;
  }
  const composer =
    document.querySelector("#composerWrap .composer-inner") ||
    document.getElementById("composerWrap");
  if (!composer) return;
  if (!el) {
    el = document.createElement("div");
    el.id = "voiceLivePreview";
    el.style.cssText =
      "padding:6px 10px;margin:0 0 6px 0;border-radius:8px;background:rgba(59,130,246,0.10);border:1px dashed rgba(59,130,246,0.35);color:var(--text-secondary);font-size:12px;line-height:1.4;max-height:72px;overflow-y:auto;";
    composer.insertBefore(el, composer.firstChild);
  }
  el.textContent = `🎙️ Canlı önizleme (son 15 sn): ${text}`;
  el.scrollTop = el.scrollHeight;
}

function _isLocalPreviewHost() {
  const h = (window.location?.hostname || "").toLowerCase();
  return h === "localhost" || h === "127.0.0.1" || h === "::1" || h === "[::1]";
}

function _stopLivePreview() {
  const sess = _livePreviewSession;
  _livePreviewSession = null;
  if (sess) {
    sess.stopped = true;
    if (sess.timer) clearInterval(sess.timer);
    if (sess.abortCtrl) {
      try {
        sess.abortCtrl.abort();
      } catch {}
    }
    if (sess.node) {
      try {
        sess.node.disconnect();
      } catch {}
    }
    if (sess.source) {
      try {
        sess.source.disconnect();
      } catch {}
    }
    if (sess.ctx) {
      const ctxToClose = sess.ctx;
      sess.ctx = null;
      ctxToClose.close().catch(() => {});
    }
  }
  _renderLivePreviewStrip("");
}

async function _startLivePreview(localStream, { threadId }) {
  _stopLivePreview();
  // Restrict high-bandwidth PCM live preview to local PC (protects mobile 4G data usage)
  if (!_isLocalPreviewHost()) return;
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx || !window.AudioWorkletNode) return;

  const sess = {
    stopped: false,
    ctx: null,
    source: null,
    node: null,
    timer: null,
    abortCtrl: null,
    inFlight: false,
    chunks: [],
    totalBytes: 0,
    dirtyBytes: 0,
  };
  _livePreviewSession = sess;
  const MAX_ROLLING_BYTES = 15 * 16000 * 2; // 15s of 16 kHz Int16 mono PCM (480 KB)

  try {
    let ctx;
    try {
      ctx = new AudioCtx({ sampleRate: 16000 });
    } catch {
      ctx = new AudioCtx();
    }
    sess.ctx = ctx;
    if (ctx.state === "suspended") {
      await ctx.resume().catch(() => {});
    }
    await ctx.audioWorklet.addModule("/js/pcm_worklet.js");
    if (sess.stopped) {
      const ctxToClose = sess.ctx;
      sess.ctx = null;
      if (ctxToClose) ctxToClose.close().catch(() => {});
      return;
    }
    const source = ctx.createMediaStreamSource(localStream);
    const node = new AudioWorkletNode(ctx, "relay-pcm-processor");
    sess.source = source;
    sess.node = node;
    source.connect(node);
    // Do NOT connect to ctx.destination so microphone is never echoed to speakers

    node.port.onmessage = (ev) => {
      if (sess.stopped || !(ev.data instanceof ArrayBuffer)) return;
      const chunk = new Uint8Array(ev.data);
      sess.chunks.push(chunk);
      sess.totalBytes += chunk.byteLength;
      sess.dirtyBytes += chunk.byteLength;
      while (sess.totalBytes > MAX_ROLLING_BYTES && sess.chunks.length > 1) {
        const dropped = sess.chunks.shift();
        sess.totalBytes -= dropped.byteLength;
      }
    };

    sess.timer = setInterval(async () => {
      if (sess.stopped || sess.inFlight) return;
      // Refresh GPU status if model was still loading at page open (never mutate whisperAvailable here)
      if (!state.voiceGpuAvailable) {
        sess.inFlight = true;
        try {
          const st = await apiFetch("/api/voice/status");
          state.voiceGpuAvailable = st.device === "cuda";
          if (st.loaded && st.device !== "cuda" && _livePreviewSession === sess) {
            _stopLivePreview();
          }
        } catch {
          // ignore transient status check errors
        } finally {
          sess.inFlight = false;
        }
        return;
      }
      // Drop-old / skip if not enough new audio (~1s)
      if (sess.dirtyBytes < 32000 || sess.totalBytes < 32000) return;
      sess.inFlight = true;
      sess.dirtyBytes = 0;
      const merged = new Uint8Array(sess.totalBytes);
      let off = 0;
      for (const c of sess.chunks) {
        merged.set(c, off);
        off += c.byteLength;
      }
      const ctrl = new AbortController();
      sess.abortCtrl = ctrl;
      try {
        const qs = new URLSearchParams({ language: "tr" });
        if (threadId) qs.set("thread_id", threadId);
        const res = await fetch(`/api/voice/preview?${qs.toString()}`, {
          method: "POST",
          headers: {
            "X-Relay-Client": "1",
            "Content-Type": "application/octet-stream",
          },
          body: merged,
          signal: ctrl.signal,
        });
        if (!res.ok || sess.stopped) return;
        const data = await res.json().catch(() => ({}));
        if (!sess.stopped && !data.skipped && data.text) {
          _renderLivePreviewStrip(data.text);
        }
      } catch {
        // Preview is best-effort only; MediaRecorder final audio is unaffected
      } finally {
        if (sess.abortCtrl === ctrl) sess.abortCtrl = null;
        sess.inFlight = false;
      }
    }, 2500);
  } catch {
    // Graceful degradation: live preview unavailable, final recording continues normally
    if (_livePreviewSession === sess) _stopLivePreview();
  }
}

export async function toggleVoiceInput() {
  const btn = document.getElementById("btnVoiceInput");

  // Guard: ignore clicks while starting mic or transcribing (prevents overlapping recorders & leaked streams)
  if (state.voiceTranscribing || state.voiceStarting) return;

  // Always allow stopping an active MediaRecorder regardless of transient whisperAvailable status!
  if (state.voiceActive && state.voiceRecorder) {
    state.voiceActive = false;
    state.voiceTranscribing = true;
    _stopLivePreview();
    if (btn) {
      btn.classList.remove("voice-recording");
      btn.disabled = true;
      btn.textContent = "⏳";
    }
    try {
      state.voiceRecorder.stop();
    } catch {
      _stopMediaStream(state.voiceStream);
      state.voiceStream = null;
      state.voiceRecorder = null;
      state.voiceJob = null;
      state.voiceTranscribing = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "🎙️";
      }
    }
    return;
  }

  // Mode 1: Local faster-whisper (MediaRecorder -> stays open until user clicks again!)
  if (state.whisperAvailable && navigator.mediaDevices && window.MediaRecorder) {

    let localStream = null;
    state.voiceStarting = true;
    if (btn) btn.disabled = true;
    try {
      try {
        localStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: false, autoGainControl: true, channelCount: 1 },
        });
      } catch {
        localStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      }
      const inp = document.getElementById("promptInput");
      const targetThreadId = state.activeThread?.id || "";
      const targetThreadKey = targetThreadId || "__new__";
      const job = {
        blob: null,
        threadId: targetThreadId,
        threadKey: targetThreadKey,
        selection: inp
          ? { start: inp.selectionStart ?? inp.value.length, end: inp.selectionEnd ?? inp.value.length }
          : null,
        initialValue: inp ? inp.value : null,
      };
      state.voiceJob = job;

      const localChunks = [];
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "";
      const recorder = mime ? new MediaRecorder(localStream, { mimeType: mime }) : new MediaRecorder(localStream);
      state.voiceStream = localStream;
      state.voiceRecorder = recorder;
      state.voiceActive = true;
      _renderVoiceBanner("");
      if (btn) {
        btn.disabled = false;
        btn.classList.add("voice-recording");
        btn.textContent = "⏹";
      }

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) localChunks.push(ev.data);
      };
      recorder.onstop = async () => {
        _stopLivePreview();
        _stopMediaStream(localStream);
        if (state.voiceStream === localStream) state.voiceStream = null;
        const blob = new Blob(localChunks, { type: recorder.mimeType || "audio/webm" });
        if (blob.size > 0) {
          job.blob = blob;
          await _uploadAndTranscribeVoice(job);
        } else {
          state.voiceTranscribing = false;
          state.voiceActive = false;
          state.voiceRecorder = null;
          if (state.voiceJob === job) state.voiceJob = null;
          if (btn) {
            btn.disabled = false;
            btn.classList.remove("voice-recording");
            btn.textContent = "🎙️";
          }
        }
      };
      recorder.start(500);
      // Fire-and-forget lightweight GPU live preview (never blocks or affects final MediaRecorder recording)
      _startLivePreview(localStream, { threadId: targetThreadId });
      return;
    } catch (err) {
      _stopLivePreview();
      _stopMediaStream(localStream);
      if (state.voiceStream === localStream) state.voiceStream = null;
      state.voiceActive = false;
      state.voiceTranscribing = false;
      state.voiceRecorder = null;
      state.voiceJob = null;
      if (btn) {
        btn.disabled = false;
        btn.classList.remove("voice-recording");
        btn.textContent = "🎙️";
      }
      _renderVoiceBanner(`⚠️ Mikrofon erişimi açılamadı: ${err.message}`);
      return;
    } finally {
      state.voiceStarting = false;
      if (btn && !state.voiceTranscribing) {
        btn.disabled = false;
      }
    }
  }

  // Mode 2 (Fallback): Continuous Web Speech API (auto-restarts on silence until user clicks stop)
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    alert("Tarayıcınız mikrofon dikte desteklemiyor. Chrome veya Edge ile kullanabilirsiniz.");
    return;
  }
  if (state.voiceActive && state.voiceRecognition) {
    state.voiceActive = false;
    try {
      state.voiceRecognition.stop();
    } catch {
      // ignore
    }
    if (btn) {
      btn.classList.remove("voice-recording");
      btn.textContent = "🎙️";
    }
    return;
  }

  const rec = new SpeechRec();
  rec.lang = "tr-TR";
  rec.interimResults = false;
  rec.continuous = true;
  const speechThreadKey = state.activeThread?.id || "__new__";
  state.voiceRecognition = rec;
  state.voiceActive = true;
  if (btn) {
    btn.classList.add("voice-recording");
    btn.textContent = "⏹";
  }

  rec.onresult = (ev) => {
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      if (ev.results[i].isFinal) {
        appendDictatedText(ev.results[i][0]?.transcript || "", {
          targetThreadKey: speechThreadKey,
        });
      }
    }
  };
  rec.onerror = (ev) => {
    if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
      state.voiceActive = false;
      if (btn) {
        btn.classList.remove("voice-recording");
        btn.textContent = "🎙️";
      }
    }
  };
  rec.onend = () => {
    // Keep open until the user explicitly clicks stop!
    if (state.voiceActive) {
      try {
        rec.start();
      } catch {
        state.voiceActive = false;
        if (btn) {
          btn.classList.remove("voice-recording");
          btn.textContent = "🎙️";
        }
      }
    } else if (btn) {
      btn.classList.remove("voice-recording");
      btn.textContent = "🎙️";
    }
  };
  rec.start();
}

let _voiceStatusPollTimer = null;
function _stopVoiceStatusPoll() {
  if (_voiceStatusPollTimer) {
    clearTimeout(_voiceStatusPollTimer);
    _voiceStatusPollTimer = null;
  }
}

async function _refreshVoiceStatusBadge() {
  _stopVoiceStatusPoll();
  const modal = document.getElementById("healthModal");
  const badge = document.getElementById("voiceModelStatusBadge");
  if (!badge || !modal || modal.classList.contains("hidden")) return;
  try {
    const st = await apiFetch("/api/voice/status");
    const envNote = badge.dataset.envOverride === "1" ? " • ortam değişkeni" : "";
    if (!st.whisper_available) {
      badge.textContent = "Whisper kurulu değil";
    } else if (st.loading) {
      badge.textContent = `Yükleniyor (${st.model})…`;
      _voiceStatusPollTimer = setTimeout(_refreshVoiceStatusBadge, 1500);
    } else if (st.load_error) {
      badge.textContent = `Hata: ${String(st.load_error).slice(0, 40)}`;
    } else if (st.loaded) {
      const dev = st.device === "cuda" ? "GPU" : "CPU";
      badge.textContent = `Hazır • ${dev}${st.load_warning ? " (CPU)" : ""}${envNote}`;
      loadVoiceStatus();
    } else {
      badge.textContent = `Beklemede${envNote}`;
      _voiceStatusPollTimer = setTimeout(_refreshVoiceStatusBadge, 1500);
    }
  } catch {
    badge.textContent = "—";
    _voiceStatusPollTimer = setTimeout(_refreshVoiceStatusBadge, 3000);
  }
}

export async function loadVoiceDictionaryUI() {
  const listEl = document.getElementById("voiceDictList");
  const modelSel = document.getElementById("voiceModelSelect");
  const badge = document.getElementById("voiceModelStatusBadge");
  if (!listEl) return;
  try {
    const data = await apiFetch("/api/voice/dictionary");
    state.voiceDictionary = Array.isArray(data.terms) ? data.terms : [];
    if (modelSel && data.model) {
      modelSel.value = data.model;
      modelSel.dataset.prevModel = data.model;
    }
    if (badge) {
      badge.dataset.envOverride = data.env_model_override ? "1" : "0";
      badge.title = data.env_model_override
        ? "RELAY_WHISPER_MODEL ortam değişkeni tanımlı; yeniden başlatmada bu değer önceliklidir."
        : "";
    }
    renderVoiceDictionaryList();
    _bindVoiceDictionaryControls();
    _refreshVoiceStatusBadge();
  } catch {
    listEl.innerHTML = `<div style="font-size:12px;color:var(--text-muted);">Sözlük yüklenemedi.</div>`;
  }
}

function renderVoiceDictionaryList() {
  const listEl = document.getElementById("voiceDictList");
  if (!listEl) return;
  const terms = state.voiceDictionary || [];
  if (!terms.length) {
    listEl.innerHTML = `<div style="font-size:12px;color:var(--text-muted);">Henüz özel terim eklenmemiş.</div>`;
    return;
  }
  listEl.innerHTML = terms
    .map((t, idx) => {
      const aliases = (t.aliases || []).join(", ");
      const ctx = t.context ? ` • bağlam: ${t.context}` : "";
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 8px;border-radius:7px;background:var(--bg-root);border:1px solid var(--border);font-size:12px;">
          <div style="min-width:0;flex:1;">
            <strong>${escapeHtml(t.term)}</strong>
            ${aliases ? `<span style="color:var(--text-secondary);margin-left:6px;">← ${escapeHtml(aliases)}</span>` : ""}
            ${ctx ? `<span style="color:var(--text-muted);font-size:11px;">${escapeHtml(ctx)}</span>` : ""}
          </div>
          <button type="button" class="row-icon-btn del-voice-term-btn" data-vidx="${idx}" title="Sil">✕</button>
        </div>
      `;
    })
    .join("");
}

let _voiceDictBound = false;
function _bindVoiceDictionaryControls() {
  if (_voiceDictBound) return;
  _voiceDictBound = true;

  const modelSel = document.getElementById("voiceModelSelect");
  if (modelSel) {
    modelSel.onchange = async () => {
      const prevModel = modelSel.dataset.prevModel || "large-v3-turbo";
      const badge = document.getElementById("voiceModelStatusBadge");
      if (badge) badge.textContent = `Geçiliyor (${modelSel.value})…`;
      try {
        const res = await apiFetch("/api/voice/dictionary", {
          method: "PUT",
          body: { terms: state.voiceDictionary, model: modelSel.value },
        });
        state.voiceDictionary = res.terms || state.voiceDictionary;
        modelSel.dataset.prevModel = res.model || modelSel.value;
        loadVoiceStatus();
        _refreshVoiceStatusBadge();
      } catch (err) {
        modelSel.value = prevModel;
        _refreshVoiceStatusBadge();
        alert(`Model değiştirilemedi: ${err.message}`);
      }
    };
  }

  const addBtn = document.getElementById("btnAddVoiceTerm");
  if (addBtn) {
    addBtn.onclick = async () => {
      const termInp = document.getElementById("voiceTermInput");
      const aliasesInp = document.getElementById("voiceAliasesInput");
      const ctxInp = document.getElementById("voiceContextInput");
      const term = (termInp?.value || "").trim();
      if (!term) return;
      const newAliases = (aliasesInp?.value || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const newContext = (ctxInp?.value || "").trim();
      const existing = (state.voiceDictionary || []).find(
        (t) => t.term.toLowerCase() === term.toLowerCase()
      );
      const mergedAliases = existing
        ? Array.from(new Set([...newAliases, ...(existing.aliases || [])]))
        : newAliases;
      const mergedContext = newContext || existing?.context || "";
      // Prepend new/updated term to the front so it always enters Whisper's top-25 hotwords!
      const next = [
        { term, aliases: mergedAliases, context: mergedContext },
        ...(state.voiceDictionary || []).filter((t) => t.term.toLowerCase() !== term.toLowerCase()),
      ];
      try {
        const res = await apiFetch("/api/voice/dictionary", {
          method: "PUT",
          body: { terms: next },
        });
        state.voiceDictionary = res.terms || next;
        if (termInp) termInp.value = "";
        if (aliasesInp) aliasesInp.value = "";
        if (ctxInp) ctxInp.value = "";
        renderVoiceDictionaryList();
      } catch (err) {
        alert(`Terim eklenemedi: ${err.message}`);
      }
    };
  }

  const listEl = document.getElementById("voiceDictList");
  if (listEl) {
    listEl.onclick = async (e) => {
      const del = e.target.closest(".del-voice-term-btn");
      if (!del) return;
      const idx = Number(del.dataset.vidx);
      const next = (state.voiceDictionary || []).filter((_, i) => i !== idx);
      try {
        const res = await apiFetch("/api/voice/dictionary", {
          method: "PUT",
          body: { terms: next },
        });
        state.voiceDictionary = res.terms || next;
        renderVoiceDictionaryList();
      } catch (err) {
        alert(`Terim silinemedi: ${err.message}`);
      }
    };
  }
}

export function openCmdPalette() {
  const modal = document.getElementById("cmdPaletteModal");
  const inp = document.getElementById("cmdPaletteInput");
  inp.value = "";
  renderCmdPalette("");
  modal.classList.remove("hidden");
  inp.focus();
}

export function renderCmdPalette(query) {
  const resEl = document.getElementById("cmdPaletteResults");
  const q = String(query || "").trim().toLowerCase();
  const cmds = [
    { id: "cmd:new_chat", label: "➕ Yeni Sohbet Başlat (Ctrl+N)" },
    { id: "cmd:new_proj", label: "📂 Yeni Proje / Ders Klasörü Oluştur" },
    { id: "cmd:compact", label: "🗜️ Sohbeti Sıkıştır (/compact)" },
    { id: "cmd:export", label: "⬇ PDF / Markdown Olarak Dışa Aktar" },
    { id: "cmd:settings", label: "⚙ Ayarlar, Temalar & Kısayol Şablonları" },
  ].filter((c) => !q || c.label.toLowerCase().includes(q));

  const matchedThreads = state.threads
    .filter((t) => !q || (t.title || "").toLowerCase().includes(q) || (t.project_name || "").toLowerCase().includes(q))
    .slice(0, 12);

  let html = cmds
    .map((c) => `<div class="slash-item" data-pal-action="${c.id}"><span>${escapeHtml(c.label)}</span></div>`)
    .join("");
  if (matchedThreads.length) {
    html += `<div style="font-size:11px;color:var(--text-muted);padding:6px 8px 2px;">Sohbetler</div>`;
    html += matchedThreads
      .map(
        (t) =>
          `<div class="slash-item" data-pal-tid="${escapeHtml(t.id)}"><span>💬 ${escapeHtml(t.title)}</span><span style="font-size:11px;color:var(--text-muted);">${escapeHtml(t.project_name || "")}</span></div>`
      )
      .join("");
  }
  resEl.innerHTML = html || `<div style="padding:10px;font-size:12px;color:var(--text-muted);">Sonuç bulunamadı.</div>`;
}
