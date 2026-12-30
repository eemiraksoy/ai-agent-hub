import { apiFetch } from "./api.js";
import { renderMessages } from "./messages.js";
import { loadRemoteStatus } from "./remote.js";
import { loadHealth } from "./sidebar.js";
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
  }
}

export function fixVoiceTechTerms(text) {
  return String(text || "")
    .replace(/\b[Cc]emil\b/g, "Gemini")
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
    .replace(/\b[Kk](?:eyd[oıiu]ns|eyd[eıi]nz|adens)('?[a-zçğıöşü]+)?\b/gi, (_, s) => (s ? `Cadence'${s.replace(/^'/, "")}` : "Cadence"))
    .replace(/\b[Vv]erilo[gk]\s*[-]?\s*[Aa]\b/g, "Verilog-A")
    .replace(/\b[Vv]erilok('?(?:la|ta|tan|da|dan|u|a|un))?\b/gi, (_, s) => (s ? `Verilog'${s.replace(/^'/, "")}` : "Verilog"))
    .replace(/\b[Dd][ei][ck]od[uıe]r('?[a-zçğıöşü]+)?\b/gi, (_, s) => (s ? `Decoder'${s.replace(/^'/, "")}` : "Decoder"))
    .replace(/\b(?:DITR|dit[eı]r)('?[a-zçğıöşü]+)?\b/gi, (_, s) => (s ? `dither'${s.replace(/^'/, "")}` : "dither"))
    .replace(/\bLSP('?[a-zçğıöşü]+)?\b/g, (_, s) => (s ? `LSB'${s.replace(/^'/, "")}` : "LSB"))
    .replace(/\b(?:lead|leyt|leyaut|leavt)\s+sonrası\b/gi, "layout sonrası")
    .replace(/\b(?:leyaut|leavt)\b/gi, "layout")
    .replace(/\bEMS(\s+simülasyon[a-zçğıöşü]*)\b/g, "AMS$1")
    .replace(/\bmodeleme([a-zçğıöşü]*)\b/gi, "modelleme$1")
    .replace(/\bmodeley([a-zçğıöşü]+)\b/gi, "modelley$1")
    .replace(/\bnihayi\b/gi, "nihai")
    .replace(/\bprojiyi\b/gi, "projeyi")
    .replace(/\btasarı\s+mı\?/gi, "tasarımı")
    .replace(/\bblock(lar[a-zçğıöşü]*)\b/gi, "blok$1")
    .replace(/\bbir\s+çoğu\b/gi, "birçoğu");
}

export function appendDictatedText(text) {
  const clean = fixVoiceTechTerms(text).trim();
  if (!clean) return;
  const inp = document.getElementById("promptInput");
  inp.value = inp.value ? `${inp.value.trimEnd()} ${clean}` : clean;
  inp.dispatchEvent(new Event("input"));
  inp.focus();
}

export async function toggleVoiceInput() {
  const btn = document.getElementById("btnVoiceInput");

  // Mode 1: Local faster-whisper (MediaRecorder -> stays open until user clicks again!)
  if (state.whisperAvailable && navigator.mediaDevices && window.MediaRecorder) {
    if (state.voiceActive && state.voiceRecorder) {
      state.voiceActive = false;
      if (btn) {
        btn.classList.remove("voice-recording");
        btn.textContent = "⏳";
      }
      try {
        state.voiceRecorder.stop();
      } catch {
        // ignore
      }
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.voiceStream = stream;
      state.voiceChunks = [];
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "";
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      state.voiceRecorder = recorder;
      state.voiceActive = true;
      if (btn) {
        btn.classList.add("voice-recording");
        btn.textContent = "⏹";
      }

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) state.voiceChunks.push(ev.data);
      };
      recorder.onstop = async () => {
        try {
          if (state.voiceStream) {
            state.voiceStream.getTracks().forEach((t) => t.stop());
            state.voiceStream = null;
          }
          const blob = new Blob(state.voiceChunks, { type: recorder.mimeType || "audio/webm" });
          state.voiceChunks = [];
          if (blob.size > 0) {
            const fd = new FormData();
            fd.append("audio", blob, "dictation.webm");
            fd.append("language", "tr");
            if (state.activeThread?.id) {
              fd.append("thread_id", state.activeThread.id);
            }
            const res = await fetch("/api/voice/transcribe", {
              method: "POST",
              headers: { "X-Relay-Client": "1" },
              body: fd,
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.error || "Ses çözümlenemedi");
            appendDictatedText(data.text || "");
          }
        } catch (err) {
          alert(`Dikte hatası: ${err.message}`);
        } finally {
          state.voiceActive = false;
          state.voiceRecorder = null;
          if (btn) {
            btn.classList.remove("voice-recording");
            btn.textContent = "🎙️";
          }
        }
      };
      recorder.start(500);
      return;
    } catch (err) {
      state.voiceActive = false;
      if (btn) {
        btn.classList.remove("voice-recording");
        btn.textContent = "🎙️";
      }
      alert(`Mikrofon erişimi açılamadı: ${err.message}`);
      return;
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
  state.voiceRecognition = rec;
  state.voiceActive = true;
  if (btn) {
    btn.classList.add("voice-recording");
    btn.textContent = "⏹";
  }

  rec.onresult = (ev) => {
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      if (ev.results[i].isFinal) {
        appendDictatedText(ev.results[i][0]?.transcript || "");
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
