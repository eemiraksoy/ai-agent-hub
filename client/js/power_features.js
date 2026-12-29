import { apiFetch } from "./api.js";
import { escapeHtml, state } from "./state.js";

let _currentArtifactCode = "";
let _currentArtifactTitle = "Canlı Önizleme";
let _artifactMobileMode = false;

export function isMultiSplitEnabled() {
  try {
    const v = localStorage.getItem("relay_multi_split");
    return v === null ? true : v === "1";
  } catch {
    return true;
  }
}

export function toggleMultiSplitEnabled() {
  const next = !isMultiSplitEnabled();
  try {
    localStorage.setItem("relay_multi_split", next ? "1" : "0");
  } catch (_e) {}
  return next;
}

// ------------------------------------------------------------------
// 1. Sandboxed Live HTML / SVG Artifact Preview Drawer (Zero-XSS)
// ------------------------------------------------------------------
function _wrapArtifactDoc(code, lang) {
  const raw = String(code || "").trim();
  if (/^\s*<!doctype\s+html/i.test(raw) || /^\s*<html\b/i.test(raw)) {
    return raw;
  }
  const isSvg = String(lang || "").toLowerCase() === "svg" || raw.startsWith("<svg");
  return `<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  body { margin: 0; padding: 16px; font-family: system-ui, -apple-system, sans-serif; background: #141414; color: #ececec; }
  ${isSvg ? "body { display:flex; align-items:center; justify-content:center; min-height:calc(100vh - 32px); } svg { max-width:100%; height:auto; }" : ""}
</style>
</head>
<body>${raw}</body>
</html>`;
}

export function openArtifactPreview(code, lang = "html") {
  _currentArtifactCode = String(code || "");
  _currentArtifactTitle = lang.toLowerCase() === "svg" ? "SVG Canlı Önizleme" : "HTML / Simülasyon Önizleme";
  const drawer = document.getElementById("artifactPreviewDrawer");
  const titleEl = document.getElementById("artifactPreviewTitle");
  const frame = document.getElementById("artifactPreviewFrame");
  if (!drawer || !frame) return;

  // Close diff/overview drawers to give clean room on narrow screens
  document.getElementById("overviewDrawer")?.classList.add("hidden");
  drawer.classList.remove("hidden");
  if (titleEl) titleEl.textContent = _currentArtifactTitle;

  // Strictly isolated sandbox: allow-scripts ONLY (allow-same-origin intentionally omitted!)
  // Uses dedicated /api/preview/sandbox route with its own sandboxed CSP so inline scripts work
  // inside the opaque-origin iframe without relaxing the main app's strict CSP.
  frame.setAttribute("sandbox", "allow-scripts");
  frame.classList.toggle("mobile-sim", _artifactMobileMode);
  const htmlDoc = _wrapArtifactDoc(_currentArtifactCode, lang);
  frame.onload = () => {
    try {
      frame.contentWindow?.postMessage({ type: "relay_render_artifact", html: htmlDoc }, "*");
    } catch {}
  };
  frame.removeAttribute("srcdoc");
  frame.src = `/api/preview/sandbox?t=${Date.now()}`;
}

export function closeArtifactPreview() {
  const drawer = document.getElementById("artifactPreviewDrawer");
  const frame = document.getElementById("artifactPreviewFrame");
  if (drawer) drawer.classList.add("hidden");
  if (frame) {
    frame.onload = null;
    frame.removeAttribute("srcdoc");
    frame.src = "about:blank";
  }
}

// ------------------------------------------------------------------
// 2. Conversation Fork (🌿 Buradan Dallan)
// ------------------------------------------------------------------
export async function forkThreadFromMessage(msgId, { loadThreads, selectThread }) {
  if (!state.activeThread || !msgId) return;
  const msg = state.messages.find((m) => m.id === msgId);
  if (!msg) return;
  try {
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/fork`, {
      method: "POST",
      body: { upto_seq: msg.seq },
    });
    if (data.thread) {
      await loadThreads();
      await selectThread(data.thread.id);
    }
  } catch (err) {
    alert(`Dallanma hatası: ${err.message}`);
  }
}

// ------------------------------------------------------------------
// 3. Per-Message File Checkpoint Restore (⏪ Dosyaları Geri Al)
// ------------------------------------------------------------------
export async function restoreMessageCheckpoint(msgId, { refreshDiff }) {
  if (!state.activeThread || !msgId) return;
  const tid = state.activeThread.id;
  try {
    const preview = await apiFetch(`/api/threads/${tid}/checkpoints/${msgId}`);
    const files = preview.files || [];
    if (!files.length) {
      alert("Geri alınacak dosya kaydı bulunamadı.");
      return;
    }
    const listText = files
      .slice(0, 12)
      .map((f) => {
        const act =
          f.action === "delete_created"
            ? "[yeni dosyayı sil]"
            : f.action === "skip_uncaptured"
            ? "[geri alınamaz, dokunulmayacak]"
            : "[önceki hale döndür]";
        const warn =
          f.manually_modified && f.action !== "skip_uncaptured"
            ? " ⚠️ (sonradan elle değiştirilmiş!)"
            : "";
        return `• ${f.rel_path} ${act}${warn}`;
      })
      .join("\n");
    const extra = files.length > 12 ? `\n... ve ${files.length - 12} dosya daha` : "";
    const conflictNote =
      preview.conflict_count > 0
        ? `\n\n⚠️ DİKKAT: ${preview.conflict_count} dosya AI işleminden sonra elle değiştirilmiş! Onaylarsanız bu dosyalar da eski haline döner.`
        : "";
    const ok = confirm(
      `Bu adımdaki ${files.length} dosya değişikliği geri alınacak:\n\n${listText}${extra}${conflictNote}\n\nDevam edilsin mi?`
    );
    if (!ok) return;

    const res = await apiFetch(`/api/threads/${tid}/checkpoints/${msgId}/restore`, {
      method: "POST",
      body: { force: preview.conflict_count > 0 },
    });
    if (res.restored) {
      if (refreshDiff) await refreshDiff();
      const skipped = Array.isArray(res.skipped_files) ? res.skipped_files : [];
      const skippedNote = skipped.length
        ? `\n\nℹ️ ${skipped.length} dosya (binary/büyük/yoksayılan) güvenlik gereği dokunulmadan korundu:\n• ${skipped.slice(0, 6).join("\n• ")}`
        : "";
      alert(
        `✓ ${res.total || 0} dosya bu adım öncesindeki haline geri döndürüldü.` +
          (res.deleted_files?.length ? ` (${res.deleted_files.length} yeni dosya kaldırıldı)` : "") +
          skippedNote
      );
    }
  } catch (err) {
    alert(`Geri alma hatası: ${err.message}`);
  }
}

// ------------------------------------------------------------------
// 4. Isolated Git Worktree Bar (Inside Diff Drawer)
// ------------------------------------------------------------------
export async function loadWorktreeStatus(threadId, callbacks = {}) {
  const bar = document.getElementById("worktreeStatusBar");
  if (!bar) return;
  const tid = threadId || state.activeThread?.id;
  if (!tid || !state.selectedProjectPath) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  try {
    const st = await apiFetch(`/api/threads/${tid}/worktree`);
    if (!st.is_git) {
      bar.classList.add("hidden");
      bar.innerHTML = "";
      return;
    }
    bar.classList.remove("hidden");
    if (st.is_worktree) {
      bar.innerHTML = `
        <div class="wt-row">
          <span class="wt-badge active">🌿 İzole: <code>${escapeHtml(st.branch || "")}</code></span>
          <div class="wt-actions">
            <button type="button" id="btnWtMerge" class="btn btn-sm btn-primary" title="Worktree değişikliklerini ana dala birleştir">🔀 Birleştir</button>
            <button type="button" id="btnWtRemove" class="btn btn-sm btn-danger" title="Worktree'yi kaldırıp ana klasöre dön">✕ Kaldır</button>
          </div>
        </div>
      `;
      document.getElementById("btnWtMerge").onclick = async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          const r = await apiFetch(`/api/threads/${tid}/worktree/merge`, { method: "POST", body: {} });
          alert(`✓ ${r.source_branch} → ${r.target_branch} dalına başarıyla birleştirildi!`);
          if (callbacks.refreshDiff) await callbacks.refreshDiff();
        } catch (err) {
          alert(`Birleştirme hatası: ${err.message}`);
        } finally {
          btn.disabled = false;
        }
      };
      document.getElementById("btnWtRemove").onclick = async (e) => {
        if (!confirm("İzole worktree kaldırılıp ana proje klasörüne dönülsün mü?")) return;
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          const r = await apiFetch(`/api/threads/${tid}/worktree/remove`, {
            method: "POST",
            body: { force: false },
          });
          if (r.thread) {
            state.activeThread = r.thread;
            state.selectedProjectPath = r.thread.project_path;
            if (callbacks.onThreadUpdated) callbacks.onThreadUpdated(r.thread);
          }
          await loadWorktreeStatus(tid, callbacks);
          if (callbacks.refreshDiff) await callbacks.refreshDiff();
        } catch (err) {
          if (confirm(`${err.message}\n\nKaydedilmemiş değişiklikler olsa bile zorla kaldırılsın mı?`)) {
            const r2 = await apiFetch(`/api/threads/${tid}/worktree/remove`, {
              method: "POST",
              body: { force: true },
            });
            if (r2.thread) {
              state.activeThread = r2.thread;
              state.selectedProjectPath = r2.thread.project_path;
              if (callbacks.onThreadUpdated) callbacks.onThreadUpdated(r2.thread);
            }
            await loadWorktreeStatus(tid, callbacks);
            if (callbacks.refreshDiff) await callbacks.refreshDiff();
          }
        } finally {
          btn.disabled = false;
        }
      };
    } else {
      bar.innerHTML = `
        <div class="wt-row">
          <span class="wt-badge">🌿 Git Dalı: <code>${escapeHtml(st.branch || "main")}</code></span>
          <button type="button" id="btnWtCreate" class="btn btn-sm" title="Bu sohbet için ana klasörü bozmayan izole Git worktree aç">+ İzole Worktree</button>
        </div>
      `;
      document.getElementById("btnWtCreate").onclick = async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = "Oluşturuluyor...";
        try {
          const r = await apiFetch(`/api/threads/${tid}/worktree`, {
            method: "POST",
            body: { label: state.activeThread?.title || "gorev" },
          });
          if (r.thread) {
            state.activeThread = r.thread;
            state.selectedProjectPath = r.thread.project_path;
            if (callbacks.onThreadUpdated) callbacks.onThreadUpdated(r.thread);
          }
          await loadWorktreeStatus(tid, callbacks);
          if (callbacks.refreshDiff) await callbacks.refreshDiff();
        } catch (err) {
          alert(`Worktree hatası: ${err.message}`);
          btn.disabled = false;
          btn.textContent = "+ İzole Worktree";
        }
      };
    }
  } catch (_e) {
    bar.classList.add("hidden");
  }
}

export function bindPowerFeatureEvents() {
  const btnClose = document.getElementById("btnCloseArtifactPreview");
  if (btnClose) btnClose.onclick = () => closeArtifactPreview();

  const btnReload = document.getElementById("btnReloadArtifactPreview");
  if (btnReload) {
    btnReload.onclick = () => {
      if (_currentArtifactCode) openArtifactPreview(_currentArtifactCode);
    };
  }

  const btnViewport = document.getElementById("btnToggleArtifactViewport");
  if (btnViewport) {
    btnViewport.onclick = () => {
      _artifactMobileMode = !_artifactMobileMode;
      btnViewport.textContent = _artifactMobileMode ? "🖥️ Tam" : "📱 Mobil";
      const frame = document.getElementById("artifactPreviewFrame");
      if (frame) frame.classList.toggle("mobile-sim", _artifactMobileMode);
    };
  }

  const btnDownload = document.getElementById("btnDownloadArtifactPreview");
  if (btnDownload) {
    btnDownload.onclick = () => {
      if (!_currentArtifactCode) return;
      const blob = new Blob([_wrapArtifactDoc(_currentArtifactCode, "html")], {
        type: "text/html;charset=utf-8",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "relay-artifact.html";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    };
  }
}
