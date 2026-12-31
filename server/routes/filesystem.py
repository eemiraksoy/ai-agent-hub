from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from aiohttp import web

from server.services.remote_service import RemoteAuthService
from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_filesystem_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_fs_list(request: web.Request) -> web.Response:
        raw_path = request.query.get("path", "").strip()
        if hub.bridge_service.is_cloud_mode():
            if not hub.bridge_service.is_pc_online():
                return web.json_response(
                    {"error": "Windows PC şu an çevrimdışı. PC klasörlerini görmek için PC açık olmalıdır."},
                    status=503,
                )
            remote_data = await hub.bridge_service.request_remote_fs_list(raw_path)
            if remote_data is None:
                return web.json_response({"error": "PC klasör listesi alınamadı."}, status=504)
            return web.json_response(remote_data)
        home = Path(os.path.expanduser("~"))
        shortcuts = [
            {"label": "Ana Klasör", "path": str(home)},
            {"label": "Masaüstü", "path": str(home / "Desktop")},
            {"label": "Belgeler", "path": str(home / "Documents")},
            {
                "label": "Antigravity Scratch",
                "path": str(home / ".gemini" / "antigravity" / "scratch"),
            },
        ]
        shortcuts = [s for s in shortcuts if Path(s["path"]).is_dir()]

        target = Path(raw_path) if raw_path else home
        if not target.is_dir():
            target = home

        subdirs: list[dict[str, str]] = []
        try:
            for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                if entry.is_dir() and not entry.name.startswith("$"):
                    subdirs.append({"name": entry.name, "path": str(entry)})
        except Exception:
            pass

        parent = str(target.parent) if target.parent != target else None
        return web.json_response(
            {
                "current": str(target),
                "parent": parent,
                "shortcuts": shortcuts,
                "directories": subdirs[:200],
            }
        )

    async def api_fs_mkdir(request: web.Request) -> web.Response:
        body = await request.json()
        parent = Path(str(body.get("parent") or ""))
        name = str(body.get("name") or "").strip()
        if not parent.is_dir() or not name or any(c in name for c in r'\/:*?"<>|'):
            return web.json_response({"error": "Geçersiz klasör adı veya dizin."}, status=400)
        new_dir = parent / name
        new_dir.mkdir(parents=True, exist_ok=True)
        return web.json_response({"path": str(new_dir)})

    async def api_fs_open(request: web.Request) -> web.Response:
        """Yerel dosya/klasör linkine tıklandığında Windows Gezgini'nde doğru klasörü açar ve dosyayı seçer."""
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "Yerel dosya/program açma işlemi yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )
        import html as _html
        import re as _re
        import subprocess
        import sys

        body = await request.json()
        raw_path = _html.unescape(str(body.get("path") or "").strip())
        action = str(body.get("action") or "reveal").strip().lower()

        # Strip optional surrounding angle brackets or quotes
        if (raw_path.startswith("<") and raw_path.endswith(">")) or (
            raw_path.startswith('"') and raw_path.endswith('"')
        ):
            raw_path = raw_path[1:-1].strip()

        if raw_path.lower().startswith("file:///"):
            raw_path = unquote(raw_path[8:])
        elif raw_path.lower().startswith("file://"):
            raw_path = unquote(raw_path[7:])
        else:
            raw_path = unquote(raw_path)

        # Normalize leading slash before Windows drive letter (e.g. /C:/Users/...)
        raw_path = _re.sub(r"^/+([A-Za-z]:)", r"\1", raw_path)

        # Strip optional #L10-L20 line anchors (only line anchors, preserving real '#' in filenames!)
        raw_path = _re.sub(r"#L\d+(?:-L?\d+)?$", "", raw_path, flags=_re.IGNORECASE)
        # Strip trailing :line or :line:col (without touching Windows drive letter C:)
        raw_path = _re.sub(r"(?<=[^\\/:]):\d+(?::\d+)?$", "", raw_path)

        # Block UNC network paths (including mixed-slash /\server\... and \/server/...) BEFORE any filesystem stat!
        if raw_path.replace("/", "\\").startswith("\\\\"):
            return web.json_response(
                {"error": "Ağ (UNC) yolları güvenlik gereği doğrudan açılamaz."},
                status=403,
            )

        target = Path(raw_path)
        if not target.is_absolute():
            # Only trust server-authorized bases (thread's DB project_path & chat_sandbox),
            # never arbitrary client-supplied project_path, and enforce directory boundary!
            candidate_bases: list[Path] = []
            req_tid = str(body.get("thread_id") or "").strip()
            if req_tid:
                th = hub.db.get_thread(req_tid)
                if th and th.project_path:
                    candidate_bases.append(Path(th.project_path))
                if th:
                    candidate_bases.append(Path(hub.resolve_execution_cwd(th.mode, th.project_path)))
            candidate_bases.append(Path(hub.resolve_execution_cwd("chat", None)))

            def _find_nested_relative(resolved_base: Path, rel_path: Path) -> Path | None:
                # Reject parent traversal or hidden segments in the requested relative path
                rel_parts = [p for p in rel_path.parts if p not in ("", ".")]
                if not rel_parts or any(p == ".." or p.startswith(".") for p in rel_parts):
                    return None
                target_tail = tuple(p.lower() for p in rel_parts)
                skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}
                best: tuple[float, Path] | None = None
                scanned = 0
                base_depth = len(resolved_base.parts)
                for root_s, dirs, files in os.walk(str(resolved_base)):
                    root_p = Path(root_s)
                    depth = len(root_p.parts) - base_depth
                    dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
                    if depth >= 4:
                        dirs[:] = []
                    for name in files + dirs:
                        scanned += 1
                        if scanned > 2500:
                            return best[1] if best else None
                        if name.lower() != target_tail[-1]:
                            continue
                        cand = (root_p / name).resolve()
                        if not cand.is_relative_to(resolved_base):
                            continue
                        rel_cand_parts = tuple(p.lower() for p in cand.relative_to(resolved_base).parts)
                        if len(rel_cand_parts) >= len(target_tail) and rel_cand_parts[-len(target_tail):] == target_tail:
                            try:
                                mtime = cand.stat().st_mtime
                            except Exception:
                                mtime = 0.0
                            if best is None or mtime > best[0]:
                                best = (mtime, cand)
                return best[1] if best else None

            matched_target: Path | None = None
            raw_norm_fwd = raw_path.replace("\\", "/")
            sandbox_prefix = "data/chat_sandbox/"
            sandbox_stripped = (
                Path(raw_norm_fwd[len(sandbox_prefix):])
                if raw_norm_fwd.lower().startswith(sandbox_prefix)
                else None
            )
            for base in candidate_bases:
                try:
                    resolved_base = base.resolve()
                    rel_candidates = [target]
                    if sandbox_stripped is not None and resolved_base.name.lower() == "chat_sandbox":
                        rel_candidates.append(sandbox_stripped)
                    for rel_c in rel_candidates:
                        cand = (resolved_base / rel_c).resolve()
                        if not cand.is_relative_to(resolved_base):
                            continue
                        if cand.exists():
                            matched_target = cand
                            break
                    if matched_target is not None:
                        break
                except Exception:
                    continue
            # Fallback: search subfolders (up to depth 4) when AI omits parent folder (e.g. "output/fetih_v2.mp4" inside "chat_sandbox/fetih_1453/")
            if matched_target is None:
                for base in candidate_bases:
                    try:
                        resolved_base = base.resolve()
                        if not resolved_base.is_dir():
                            continue
                        found = await asyncio.to_thread(
                            _find_nested_relative,
                            resolved_base,
                            sandbox_stripped if (sandbox_stripped and resolved_base.name.lower() == "chat_sandbox") else target,
                        )
                        if found is not None:
                            matched_target = found
                            break
                    except Exception:
                        continue
            if matched_target is None:
                return web.json_response(
                    {"error": f"Göreli dosya yolu proje/çalışma klasöründe bulunamadı: {raw_path}"},
                    status=404,
                )
            target = matched_target
        # Strip optional trailing :line or :line:col (e.g. file.py:42) if path doesn't exist verbatim
        if not target.exists():
            stripped = _re.sub(r":\d+(?::\d+)?$", "", raw_path)
            if stripped != raw_path and Path(stripped).exists():
                target = Path(stripped)

        if not target.exists():
            return web.json_response(
                {"error": f"Dosya veya klasör bulunamadı: {raw_path}"},
                status=404,
            )

        # Allowlist of safe non-executable document/media/data extensions for direct "open";
        # ALL other files (.py, .bat, .exe, .jar, .url, .msc, .cpl, .chm, etc.) safely reveal in Explorer!
        _SAFE_DIRECT_OPEN_EXTS = {
            ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff",
            ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp", ".rtf",
            ".html", ".htm", ".xml",
            ".csv", ".txt", ".md", ".log", ".json", ".yaml", ".yml", ".toml", ".tex", ".bib",
            ".srt", ".vtt", ".ass",
            ".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".mp4", ".mov", ".mkv", ".avi", ".webm",
            ".zip", ".rar", ".7z", ".tar", ".gz",
            ".gds", ".oas", ".s1p", ".s2p", ".s3p", ".s4p",
        }
        resolved_target = target.resolve()
        if action == "open" and resolved_target.is_file() and resolved_target.suffix.lower() not in _SAFE_DIRECT_OPEN_EXTS:
            action = "reveal"

        def _open_or_reveal_sync(t: Path, act: str) -> None:
            if sys.platform == "win32":
                win_path = os.path.normpath(str(t))
                if act == "open":
                    os.startfile(win_path)  # type: ignore[attr-defined]
                    return
                if t.is_file():
                    # Native Windows Shell32 API: works reliably for ALL file types,
                    # paths with spaces, Turkish characters, OneDrive folders, etc.
                    # (Avoids Python's Popen list-quoting bug `"/select,C:\..."` which
                    # makes explorer.exe fall back to Documents!)
                    try:
                        import ctypes

                        ole32 = ctypes.windll.ole32
                        shell32 = ctypes.windll.shell32
                        shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
                        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
                        shell32.SHOpenFolderAndSelectItems.argtypes = [
                            ctypes.c_void_p,
                            ctypes.c_uint,
                            ctypes.c_void_p,
                            ctypes.c_ulong,
                        ]
                        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
                        shell32.ILFree.argtypes = [ctypes.c_void_p]

                        ole32.CoInitialize(None)
                        try:
                            pidl = shell32.ILCreateFromPathW(win_path)
                            if pidl:
                                try:
                                    hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                                    if hr == 0:
                                        return
                                finally:
                                    shell32.ILFree(pidl)
                        finally:
                            ole32.CoUninitialize()
                    except Exception:
                        pass
                    # Fallback: pass raw command string so `/select,` stays OUTSIDE quotes
                    subprocess.Popen(f'explorer.exe /select,"{win_path}"')
                else:
                    os.startfile(win_path)  # type: ignore[attr-defined]
            else:
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.Popen([opener, str(t if act == "open" else t.parent)])

        try:
            await asyncio.to_thread(_open_or_reveal_sync, resolved_target, action)
            return web.json_response(
                {"opened": True, "path": str(resolved_target), "action": action}
            )
        except Exception as exc:
            return web.json_response({"error": f"Açılamadı: {exc}"}, status=500)

    async def api_voice_status(_request: web.Request) -> web.Response:
        return web.json_response(hub.voice_service.get_status())

    async def api_voice_dictionary_get(_request: web.Request) -> web.Response:
        return web.json_response(hub.voice_service.get_dictionary())

    async def api_voice_dictionary_put(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Geçersiz JSON."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Geçersiz istek gövdesi."}, status=400)
        terms = body.get("terms")
        if terms is None:
            terms = hub.voice_service.get_dictionary()["terms"]
        model = body.get("model")
        try:
            saved = await asyncio.to_thread(hub.voice_service.save_dictionary, terms, model)
            return web.json_response(saved)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"error": f"Sözlük kaydedilemedi: {exc}"}, status=500)

    async def api_voice_preview(request: web.Request) -> web.Response:
        if not hub.voice_service.is_available():
            return web.json_response({"text": "", "skipped": True})
        language = (request.query.get("language") or "tr").strip().lower()
        thread_id = (request.query.get("thread_id") or "").strip()
        try:
            pcm_bytes = await request.read()
        except Exception:
            return web.json_response({"text": "", "skipped": True})
        if not pcm_bytes or len(pcm_bytes) > 640_000:
            # Cap at ~20s of 16kHz Int16 PCM (640 KB)
            pcm_bytes = pcm_bytes[-640_000:] if pcm_bytes else b""
        context_terms = ""
        if thread_id:
            try:
                th = hub.db.get_thread(thread_id)
                if th:
                    context_terms = " ".join(p for p in (th.title or "", th.project_name or "") if p)
            except Exception:
                pass
        try:
            res = await hub.voice_service.transcribe_preview_pcm16(
                pcm_bytes, language=language, context_terms=context_terms
            )
            return web.json_response(res)
        except Exception:
            return web.json_response({"text": "", "skipped": True})

    async def api_voice_polish(request: web.Request) -> web.Response:
        """Strictly opt-in CLI-based dictation polish with numeric/unit/negation safety guard."""
        from server.services.voice_service import validate_polished_text

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Geçersiz JSON."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Geçersiz istek gövdesi."}, status=400)
        text = str(body.get("text") or "").strip()
        if not text:
            return web.json_response({"error": "Düzeltilecek metin boş."}, status=400)
        if len(text) > 12000:
            return web.json_response({"error": "Metin çok uzun (en fazla 12000 karakter)."}, status=400)

        # Pick fastest available local CLI subscription (zero paid APIs)
        candidates = [
            ("gemini", "gemini-4-hydrogen", "low"),
            ("claude", "claude-haiku-5-5", "low"),
            ("codex", "gpt-6.2-sol", "low"),
        ]
        chosen = None
        for pid, model_id, eff in candidates:
            ad = hub.adapters.get(pid)
            if ad and ad.resolve_binary():
                chosen = (pid, ad, model_id, eff)
                break
        if not chosen:
            return web.json_response({"error": "Yerel AI CLI bulunamadı."}, status=503)

        pid, adapter, model_id, eff = chosen
        dict_terms = [t["term"] for t in hub.voice_service.get_dictionary().get("terms", [])[:25]]
        terms_hint = ", ".join(dict_terms)
        # Prefix with SİSTEM GÖREVİ so Claude adapter skips verbose teacher persona instructions
        prompt = (
            "SİSTEM GÖREVİ: Aşağıdaki sesli dikte metninin SADECE imla, noktalama ve teknik terim yazımını düzelt.\n"
            "KATI KURALLAR:\n"
            "1. Soruya cevap VERME, yorum EKLEME, özetleme YAPMA.\n"
            "2. HİÇBİR sayıyı, işareti, ölçü birimini (kHz, MHz, dBm, cycle vb.), teknik terimi veya olumsuzluk ifadesini değiştirme.\n"
            "3. Sadece düzeltilmiş metni doğrudan yaz (kod bloğu veya açıklama ekleme).\n"
            + (f"Teknik terim ipucu: {terms_hint}\n" if terms_hint else "")
            + f"\nMetin:\n{text}"
        )

        async def _noop_cb(_ev: dict) -> None:
            return None

        try:
            res = await asyncio.wait_for(
                adapter.run_turn(
                    run_id=f"voice-polish-{int(asyncio.get_running_loop().time() * 1000)}",
                    prompt=prompt,
                    cwd=str(hub.resolve_execution_cwd("chat", None)),
                    mode="chat",
                    resume_session_id=None,
                    on_event=_noop_cb,
                    model=model_id,
                    reasoning_effort=eff,
                    approval_policy="ask",
                ),
                timeout=30.0,
            )
        except asyncio.TimeoutError:
            return web.json_response({"error": "30 saniyede yanıt gelmedi."}, status=504)
        except Exception as exc:
            return web.json_response({"error": f"Düzeltme hatası: {exc}"}, status=500)

        polished = (res.text or "").strip()
        if res.error or not polished:
            return web.json_response({"error": res.error or "Boş yanıt döndü."}, status=502)

        ok, reason = validate_polished_text(text, polished, terms=dict_terms)
        if not ok:
            return web.json_response(
                {"ok": False, "rejected": True, "reason": reason, "text": text, "provider": pid}
            )
        return web.json_response({"ok": True, "rejected": False, "text": polished, "provider": pid})

    async def api_voice_transcribe(request: web.Request) -> web.Response:
        if not hub.voice_service.is_available():
            return web.json_response(
                {"error": "Yerel Whisper (faster-whisper) kurulu değil."},
                status=503,
            )
        reader = await request.multipart()
        audio_bytes = b""
        suffix = ".webm"
        language = "tr"
        thread_id = ""
        while True:
            field = await reader.next()
            if field is None:
                break
            if field.name == "language":
                language = (await field.text()).strip().lower() or "tr"
            elif field.name == "thread_id":
                thread_id = (await field.text()).strip()
            elif field.name == "audio":
                fname = getattr(field, "filename", None) or "recording.webm"
                suffix = Path(fname).suffix or ".webm"
                audio_bytes = await field.read(decode=False)

        if not audio_bytes:
            return web.json_response({"error": "Ses verisi alınamadı."}, status=400)

        context_terms = ""
        if thread_id:
            try:
                th = hub.db.get_thread(thread_id)
                if th:
                    context_terms = " ".join(p for p in (th.title or "", th.project_name or "") if p)
            except Exception:
                pass

        try:
            res = await hub.voice_service.transcribe(
                audio_bytes, suffix=suffix, language=language, context_terms=context_terms
            )
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": f"Ses çözümleme hatası: {exc}"}, status=500)

    async def api_external_list(request: web.Request) -> web.Response:
        prov = request.query.get("provider") or None
        items = [s.to_dict() for s in hub.history_scanner.scan_all(provider_filter=prov)]
        return web.json_response({"sessions": items})

    async def api_external_detail(request: web.Request) -> web.Response:
        ext_id = unquote(request.match_info["external_id"])
        detail = hub.history_scanner.get_external_session_detail(ext_id)
        if not detail:
            return web.json_response({"error": "Dış oturum bulunamadı."}, status=404)
        return web.json_response({"session": detail})

    async def api_external_import(request: web.Request) -> web.Response:
        body = await request.json()
        ext_id = str(body.get("external_id") or "")
        target_provider = body.get("active_provider")
        detail = hub.history_scanner.get_external_session_detail(ext_id)
        if not detail:
            return web.json_response({"error": "Dış oturum bulunamadı."}, status=404)

        existing = hub.db.get_thread_by_external_id(ext_id)
        if existing:
            if target_provider in VALID_PROVIDERS:
                existing = hub.db.update_thread(existing.id, active_provider=target_provider) or existing
            return web.json_response({"thread": existing.to_dict(), "already_imported": True})

        cwd = detail.get("cwd")
        has_valid_cwd = bool(cwd and Path(cwd).is_dir())
        mode = "agent" if has_valid_cwd else "chat"
        active_prov = (
            target_provider
            if target_provider in VALID_PROVIDERS
            else detail["provider"]
        )

        thread = hub.db.create_thread(
            title=detail["title"],
            mode=mode,
            project_path=cwd if has_valid_cwd else None,
            active_provider=active_prov,
            handoff_strategy="auto",
            source_external_id=ext_id,
        )

        last_msg = None
        for m in detail["messages"]:
            last_msg = hub.db.add_message(
                thread_id=thread.id,
                role=m["role"],
                content=m["content"],
                provider=m.get("provider"),
                created_at=m.get("created_at"),
            )

        # Register native session ID for original provider so continuing with same AI uses native --resume!
        if last_msg and detail.get("native_session_id"):
            hub.db.upsert_provider_session(
                thread_id=thread.id,
                provider=detail["provider"],
                native_session_id=detail["native_session_id"],
                last_synced_seq=last_msg.seq,
            )

        refreshed = hub.db.get_thread(thread.id)
        return web.json_response(
            {
                "thread": refreshed.to_dict() if refreshed else thread.to_dict(),
                "already_imported": False,
            },
            status=201,
        )

    async def api_thread_file_preview(request: web.Request) -> web.StreamResponse:
        """
        Mobil/tablet (uzaktan PIN oturumlu) veya yerel istemciden, YALNIZCA ilgili sohbetin
        yetkili proje/çalışma klasöründeki güvenli belge/PDF/görsellerin önizleme veya indirilmesini sağlar.
        """
        import html as _html
        import mimetypes as _mt
        import re as _re

        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)

        raw_path = _html.unescape(str(request.query.get("path") or "").strip())
        if not raw_path:
            return web.json_response({"error": "Dosya yolu gerekli."}, status=400)
        if (raw_path.startswith("<") and raw_path.endswith(">")) or (
            raw_path.startswith('"') and raw_path.endswith('"')
        ):
            raw_path = raw_path[1:-1].strip()
        if raw_path.lower().startswith("file:///"):
            raw_path = unquote(raw_path[8:])
        elif raw_path.lower().startswith("file://"):
            raw_path = unquote(raw_path[7:])
        else:
            raw_path = unquote(raw_path)
        raw_path = _re.sub(r"^/+([A-Za-z]:)", r"\1", raw_path)
        raw_path = _re.sub(r"#L\d+(?:-L?\d+)?$", "", raw_path, flags=_re.IGNORECASE)
        raw_path = _re.sub(r"(?<=[^\\/:]):\d+(?::\d+)?$", "", raw_path)

        if raw_path.replace("/", "\\").startswith("\\\\"):
            return web.json_response({"error": "Ağ yolları engellendi."}, status=403)

        authorized_bases: list[Path] = []
        if thread.project_path:
            authorized_bases.append(Path(thread.project_path).resolve())
        authorized_bases.append(Path(hub.resolve_execution_cwd(thread.mode, thread.project_path)).resolve())
        authorized_bases.append(Path(hub.resolve_execution_cwd("chat", None)).resolve())

        req_p = Path(raw_path)
        matched: Path | None = None
        matched_base: Path | None = None
        if req_p.is_absolute():
            try:
                cand = req_p.resolve()
                if cand.is_file():
                    matching_bases = [b for b in authorized_bases if cand.is_relative_to(b)]
                    if matching_bases:
                        # Choose the deepest (most specific) matching base
                        matched_base = max(matching_bases, key=lambda b: len(b.parts))
                        matched = cand
            except Exception:
                matched = None
        else:
            for base in authorized_bases:
                try:
                    cand = (base / req_p).resolve()
                    if cand.is_file() and cand.is_relative_to(base):
                        matched = cand
                        matched_base = base
                        break
                except Exception:
                    continue

        if matched is None or matched_base is None:
            return web.json_response(
                {"error": "Dosya bu sohbetin yetkili klasöründe bulunamadı veya erişim izni yok."},
                status=403,
            )

        # Block hidden dotfiles/dirs at ANY depth inside the authorized base (e.g. .git/a/b/c.txt),
        # while still allowing legitimate files if the project's own root dir starts with '.'!
        rel_parts = matched.relative_to(matched_base).parts
        if any(part.startswith(".") for part in rel_parts):
            return web.json_response({"error": "Gizli sistem dosyaları paylaşılamaz."}, status=403)

        _SAFE_INLINE_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
        _SAFE_ATTACH_EXTS = {
            ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp",
            ".rtf", ".csv", ".txt", ".md", ".tex", ".bib", ".zip", ".rar", ".7z", ".tar", ".gz",
            ".bmp", ".tif", ".tiff", ".mp3", ".wav", ".mp4",
            ".svg", ".gds", ".oas", ".s1p", ".s2p", ".s3p", ".s4p",
        }
        ext = matched.suffix.lower()
        if ext not in _SAFE_INLINE_EXTS and ext not in _SAFE_ATTACH_EXTS:
            return web.json_response(
                {"error": f"Bu dosya türü ({ext or 'uzantısız'}) mobil önizleme için izinli değil."},
                status=403,
            )

        try:
            if matched.stat().st_size > 50 * 1024 * 1024:
                return web.json_response({"error": "Dosya boyutu 50 MB sınırını aşıyor."}, status=413)
        except Exception:
            return web.json_response({"error": "Dosya okunamadı."}, status=404)

        from urllib.parse import quote as _quote

        ctype, _ = _mt.guess_type(str(matched))
        disp = "inline" if ext in _SAFE_INLINE_EXTS else "attachment"
        safe_fn = _re.sub(r'[^A-Za-z0-9_.\- ]', "_", matched.name)
        utf8_fn = _quote(matched.name)
        resp = web.FileResponse(path=matched)
        if ext == ".pdf":
            resp.headers["Content-Type"] = "application/pdf"
        elif ctype:
            resp.headers["Content-Type"] = ctype
        resp.headers["Content-Disposition"] = f"{disp}; filename=\"{safe_fn}\"; filename*=UTF-8''{utf8_fn}"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        # Do NOT attach sandbox CSP on PDFs (blocks Chrome's built-in PDF viewer!)
        if ext != ".pdf":
            resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox;"
        return resp

    app.router.add_get("/api/fs/list", api_fs_list)
    app.router.add_post("/api/fs/mkdir", api_fs_mkdir)
    app.router.add_post("/api/fs/open", api_fs_open)
    app.router.add_get("/api/threads/{id}/file", api_thread_file_preview)
    app.router.add_get("/api/voice/status", api_voice_status)
    app.router.add_get("/api/voice/dictionary", api_voice_dictionary_get)
    app.router.add_put("/api/voice/dictionary", api_voice_dictionary_put)
    app.router.add_post("/api/voice/preview", api_voice_preview)
    app.router.add_post("/api/voice/polish", api_voice_polish)
    app.router.add_post("/api/voice/transcribe", api_voice_transcribe)
    app.router.add_get("/api/external-sessions", api_external_list)
    app.router.add_get("/api/external-sessions/{external_id}", api_external_detail)
    app.router.add_post("/api/external-sessions/import", api_external_import)
