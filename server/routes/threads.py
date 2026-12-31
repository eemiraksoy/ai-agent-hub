from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from server.handoff import build_local_structured_summary, estimate_tokens
from server.services.archive_importer import import_web_archive_files
from server.services.remote_service import RemoteAuthService
from server.types import VALID_MODES, VALID_PROVIDERS, VALID_STRATEGIES

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


DEFAULT_TEMPLATES = [
    {
        "cmd": "/ozetle",
        "title": "Hızlı Özet",
        "prompt": "Aşağıdaki konuyu veya son cevabı maddeler halinde, ana formülleri ve kritik noktaları kaybetmeden kısa ve net özetle:",
    },
    {
        "cmd": "/sinav-sorusu",
        "title": "Sınav Sorusu Üret",
        "prompt": "Bu konuyla ilgili üniversite sınavı seviyesinde 2 çözümlü klasik soru ve 1 zorlayıcı sınav tuzağı sorusu hazırla:",
    },
    {
        "cmd": "/hata-bul",
        "title": "Hata & Mantık Kontrolü",
        "prompt": "Aşağıdaki çözümü veya kodu adım adım kontrol et; matematiksel, teknik veya mantıksal bir hata varsa göster ve doğrusuyla düzelt:",
    },
    {
        "cmd": "/tek-sayfa-not",
        "title": "Tek Sayfa Ders Notu",
        "prompt": "Bu konuyu tek sayfalık deftere yazılacak ders notu formatında (Sezgi + Ana Formüller + Örnek + Sınav Tuzakları) düzenle:",
    },
]


def register_thread_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_list_threads(request: web.Request) -> web.Response:
        q = request.query.get("q")
        threads = [t.to_dict() for t in hub.db.list_threads(search=q)]
        projects = [p.to_dict() for p in hub.db.list_projects()]
        interrupted_plans = [
            {
                "id": p["id"],
                "thread_id": p["thread_id"],
                "goal": p["goal"],
                "current_phase_idx": p["current_phase_idx"],
                "phase_count": len(p.get("phases") or []),
                "status_note": p.get("status_note") or "",
            }
            for p in hub.db.list_autopilot_plans(status="paused")
            if "yeniden başlatıldı" in (p.get("status_note") or "").lower()
        ]
        return web.json_response(
            {
                "threads": threads,
                "projects": projects,
                "active_thread_ids": list(hub.active_runs.keys()),
                "interrupted_autopilot_plans": interrupted_plans,
            }
        )

    def _is_remote_allowed_project_path(request: web.Request, raw_path: str | None) -> bool:
        if RemoteAuthService.is_direct_local_request(request):
            return True
        clean = str(raw_path or "").strip()
        if not clean:
            return True
        try:
            cand = str(Path(clean).resolve()).lower()
        except Exception:
            return False
        for p in hub.db.list_projects():
            if p.path:
                try:
                    if str(Path(p.path).resolve()).lower() == cand:
                        return True
                except Exception:
                    pass
        return False

    async def api_create_project(request: web.Request) -> web.Response:
        body = await request.json()
        name = str(body.get("name") or "").strip()
        path = str(body.get("path") or "").strip() or None
        if not name:
            return web.json_response({"error": "Proje adı gerekli."}, status=400)
        if path and not _is_remote_allowed_project_path(request, path):
            return web.json_response(
                {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )
        proj = hub.db.upsert_project(name=name, path=path, source="manual")
        return web.json_response({"project": proj.to_dict()}, status=201)

    async def api_sync_local(_request: web.Request) -> web.Response:
        stats = hub.history_scanner.sync_all_into_db(hub.db)
        threads = [t.to_dict() for t in hub.db.list_threads()]
        projects = [p.to_dict() for p in hub.db.list_projects()]
        return web.json_response(
            {
                "stats": stats,
                "threads": threads,
                "projects": projects,
            }
        )

    async def api_import_archive(request: web.Request) -> web.Response:
        reader = await request.multipart()
        files: list[tuple[str, bytes]] = []
        while True:
            field = await reader.next()
            if field is None:
                break
            filename = getattr(field, "filename", None) or "conversations.json"
            raw_bytes = await field.read(decode=False)
            if raw_bytes:
                files.append((filename, raw_bytes))
        if not files:
            return web.json_response({"error": "Dosya seçilmedi."}, status=400)
        try:
            stats = import_web_archive_files(files, hub.db)
        except Exception as exc:
            return web.json_response(
                {"error": f"Yedek dosyası ayrıştırılamadı: {exc}"}, status=400
            )
        return web.json_response({"stats": stats})

    async def api_create_thread(request: web.Request) -> web.Response:
        body = await request.json()
        mode = body.get("mode", "chat")
        if mode not in VALID_MODES:
            mode = "chat"
        provider = body.get("active_provider", "gemini")
        if provider not in VALID_PROVIDERS:
            provider = "gemini"
        strategy = body.get("handoff_strategy", "auto")
        if strategy not in VALID_STRATEGIES:
            strategy = "auto"
        project_path = body.get("project_path")
        project_name = body.get("project_name")
        if project_path and not _is_remote_allowed_project_path(request, str(project_path)):
            return web.json_response(
                {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )
        title = body.get("title") or "Yeni Sohbet"

        thread = hub.db.create_thread(
            title=title,
            mode=mode,
            project_path=project_path,
            project_name=project_name,
            active_provider=provider,
            active_model=body.get("active_model"),
            reasoning_effort=body.get("reasoning_effort"),
            handoff_strategy=strategy,
        )
        if thread.mode == "agent" and thread.project_path:
            hub.diff_service.capture_baseline(thread.id, thread.project_path, force=True)
        return web.json_response({"thread": thread.to_dict()}, status=201)

    async def api_get_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        all_msgs = [m.to_dict() for m in hub.db.list_messages(tid)]
        total_messages = len(all_msgs)
        raw_limit = request.query.get("limit", "").strip()
        raw_before = request.query.get("before_seq", "").strip()
        has_more = False
        messages = all_msgs
        if raw_before.isdigit():
            bseq = int(raw_before)
            messages = [m for m in messages if int(m.get("seq") or 0) < bseq]
        if raw_limit.isdigit():
            lim = max(1, min(500, int(raw_limit)))
            if len(messages) > lim:
                has_more = True
                messages = messages[-lim:]
        run_info = hub.active_runs.get(tid)
        if run_info:
            if run_info.get("multi"):
                sub_runs = run_info.get("sub_runs") or {}
                for m in messages:
                    sub = sub_runs.get(m.get("id"))
                    if sub and not sub.get("done"):
                        lt = "".join(sub.get("text_parts") or [])
                        ltools = list(sub.get("tool_events") or [])
                        if sub.get("text_reset") or (lt and len(lt) >= len(m.get("content") or "")):
                            m["content"] = lt
                        if ltools:
                            m["tool_events"] = ltools
            else:
                amid = run_info.get("assistant_message_id")
                live_text = "".join(run_info.get("text_parts") or [])
                live_tools = list(run_info.get("tool_events") or [])
                for m in messages:
                    if m.get("id") == amid:
                        if run_info.get("text_reset") or (live_text and len(live_text) >= len(m.get("content") or "")):
                            m["content"] = live_text
                        if live_tools:
                            m["tool_events"] = live_tools
                        break
        return web.json_response(
            {
                "thread": thread.to_dict(),
                "messages": messages,
                "total_messages": total_messages,
                "has_more_messages": has_more,
                "is_running": tid in hub.active_runs,
            }
        )

    async def api_patch_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        body = await request.json()
        updates: dict[str, Any] = {}
        if "title" in body and str(body["title"]).strip():
            updates["title"] = str(body["title"]).strip()
        if body.get("mode") in VALID_MODES:
            updates["mode"] = body["mode"]
        if "project_path" in body:
            cand_pp = str(body["project_path"] or "").strip() or None
            if cand_pp and not _is_remote_allowed_project_path(request, cand_pp):
                return web.json_response(
                    {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                    status=403,
                )
            updates["project_path"] = cand_pp
        if "project_name" in body:
            updates["project_name"] = str(body["project_name"] or "").strip() or None
        if body.get("active_provider") in VALID_PROVIDERS:
            updates["active_provider"] = body["active_provider"]
        if "active_model" in body:
            updates["active_model"] = body["active_model"] or None
        if "reasoning_effort" in body:
            updates["reasoning_effort"] = body["reasoning_effort"] or None
        if body.get("handoff_strategy") in VALID_STRATEGIES:
            updates["handoff_strategy"] = body["handoff_strategy"]
        if "rolling_summary" in body:
            updates["rolling_summary"] = body["rolling_summary"]
        if "pinned" in body:
            updates["pinned"] = 1 if body["pinned"] else 0

        thread = hub.db.update_thread(tid, **updates)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        if thread.mode == "agent" and thread.project_path:
            hub.diff_service.capture_baseline(thread.id, thread.project_path)
        return web.json_response({"thread": thread.to_dict()})

    async def api_delete_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        hub.cancel_thread_run(tid)
        hub.diff_service.drop_baseline(tid)
        hub.checkpoint_service.delete_thread_checkpoints(tid)
        deleted = hub.db.delete_thread(tid)
        return web.json_response({"deleted": deleted})

    async def api_fork_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        body = await request.json() if request.can_read_body else {}
        upto_seq = body.get("upto_seq")
        if upto_seq is not None:
            try:
                upto_seq = int(upto_seq)
            except Exception:
                upto_seq = None
        title = body.get("title")
        forked = hub.db.fork_thread(tid, upto_seq=upto_seq, title=title)
        if not forked:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        return web.json_response({"thread": forked.to_dict()}, status=201)

    async def api_delete_message(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        mid = request.match_info["msg_id"]
        deleted = hub.db.delete_message(tid, mid)
        return web.json_response({"deleted": deleted})

    async def api_patch_message(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        mid = request.match_info["msg_id"]
        body = await request.json()
        is_starred = body.get("is_starred") if "is_starred" in body else None
        is_pinned = body.get("is_pinned") if "is_pinned" in body else None
        if is_starred is None and is_pinned is None:
            return web.json_response({"error": "Güncellenecek alan belirtilmedi."}, status=400)
        msg = hub.db.update_message(
            mid,
            is_starred=bool(is_starred) if is_starred is not None else None,
            is_pinned=bool(is_pinned) if is_pinned is not None else None,
        )
        if not msg or msg.thread_id != tid:
            return web.json_response({"error": "Mesaj bulunamadı."}, status=404)
        return web.json_response({"message": msg.to_dict()})

    async def api_patch_project(request: web.Request) -> web.Response:
        pid = request.match_info["id"]
        body = await request.json()
        updates: dict[str, Any] = {}
        if "name" in body and str(body["name"]).strip():
            updates["name"] = str(body["name"]).strip()
        if "path" in body:
            cand_p = str(body["path"] or "").strip() or None
            if cand_p and not _is_remote_allowed_project_path(request, cand_p):
                return web.json_response(
                    {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                    status=403,
                )
            updates["path"] = cand_p
        if "custom_instructions" in body:
            ci = str(body["custom_instructions"] or "").strip()
            updates["custom_instructions"] = ci or None
        proj = hub.db.update_project(pid, **updates)
        if not proj:
            return web.json_response({"error": "Proje bulunamadı."}, status=404)
        return web.json_response({"project": proj.to_dict()})

    async def api_delete_project(request: web.Request) -> web.Response:
        pid = request.match_info["id"]
        deleted = hub.db.delete_project(pid)
        return web.json_response({"deleted": deleted})

    async def api_get_templates(_request: web.Request) -> web.Response:
        saved = hub.db.get_setting("prompt_templates")
        if not isinstance(saved, list) or not saved:
            saved = DEFAULT_TEMPLATES
        return web.json_response({"templates": saved})

    async def api_save_templates(request: web.Request) -> web.Response:
        body = await request.json()
        raw_list = body.get("templates")
        if not isinstance(raw_list, list):
            return web.json_response({"error": "Geçersiz şablon listesi."}, status=400)
        cleaned = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            cmd = str(item.get("cmd") or "").strip().lower()
            if not cmd:
                continue
            if not cmd.startswith("/"):
                cmd = "/" + cmd
            cmd = cmd.split()[0]
            prompt_txt = str(item.get("prompt") or "").strip()
            if not prompt_txt:
                continue
            cleaned.append(
                {
                    "cmd": cmd,
                    "title": str(item.get("title") or cmd).strip(),
                    "prompt": prompt_txt,
                }
            )
        hub.db.set_setting("prompt_templates", cleaned)
        return web.json_response({"templates": cleaned})

    async def api_send_message(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        body = await request.json()
        content = str(body.get("content") or "").strip()
        attachment_ids = body.get("attachment_ids") or []
        if not content and not attachment_ids:
            return web.json_response({"error": "Mesaj veya dosya gerekli."}, status=400)
        if not content and attachment_ids:
            content = "Ekli dosyaları incele ve değerlendir."

        if body.get("project_path") and not _is_remote_allowed_project_path(request, str(body.get("project_path"))):
            return web.json_response(
                {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )

        res = await hub.execute_turn(
            thread_id=tid,
            user_content=content,
            provider=body.get("provider"),
            mode=body.get("mode"),
            project_path=body.get("project_path"),
            handoff_strategy=body.get("handoff_strategy"),
            model=body.get("model"),
            reasoning_effort=body.get("reasoning_effort"),
            attachment_ids=attachment_ids,
            approval_policy=body.get("approval_policy"),
            referenced_thread_ids=body.get("referenced_thread_ids") or [],
        )
        return web.json_response(res)

    async def api_send_multi_message(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        body = await request.json()
        content = str(body.get("content") or "").strip()
        attachment_ids = body.get("attachment_ids") or []
        providers = body.get("providers") or []
        if not content and not attachment_ids:
            return web.json_response({"error": "Mesaj veya dosya gerekli."}, status=400)
        if not content and attachment_ids:
            content = "Ekli dosyaları incele ve değerlendir."
        if not isinstance(providers, list) or not providers:
            return web.json_response({"error": "En az bir yapay zeka seçin."}, status=400)

        if body.get("project_path") and not _is_remote_allowed_project_path(request, str(body.get("project_path"))):
            return web.json_response(
                {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )

        res = await hub.execute_multi_turn(
            thread_id=tid,
            user_content=content,
            providers=[str(p) for p in providers],
            models=body.get("models") if isinstance(body.get("models"), dict) else None,
            efforts=body.get("efforts") if isinstance(body.get("efforts"), dict) else None,
            mode=body.get("mode"),
            project_path=body.get("project_path"),
            handoff_strategy=body.get("handoff_strategy"),
            attachment_ids=attachment_ids,
            approval_policy=body.get("approval_policy"),
            referenced_thread_ids=body.get("referenced_thread_ids") or [],
        )
        return web.json_response(res)

    async def api_list_schedules(request: web.Request) -> web.Response:
        tid = request.query.get("thread_id") or None
        status = request.query.get("status") or None
        items = hub.db.list_scheduled_tasks(thread_id=tid, status=status)
        return web.json_response({"tasks": items})

    async def api_create_schedule(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        body = await request.json()
        content = str(body.get("content") or "").strip()
        attachment_ids = body.get("attachment_ids") or []
        if not content and not attachment_ids:
            return web.json_response({"error": "Zamanlamak için mesaj veya dosya gerekli."}, status=400)
        if not content and attachment_ids:
            content = "Ekli dosyaları incele ve değerlendir."

        trigger_type = "on_pc_online" if str(body.get("trigger_type") or "").strip() == "on_pc_online" else "time"
        scheduled_for = int(body.get("scheduled_for") or 0)
        if trigger_type == "on_pc_online":
            if scheduled_for <= 0:
                import time as _t
                scheduled_for = int(_t.time() * 1000)
        elif scheduled_for <= 0:
            return web.json_response({"error": "Geçerli bir tarih/saat seçin."}, status=400)

        provider = str(body.get("provider") or thread.active_provider or "gemini")
        if provider not in VALID_PROVIDERS:
            provider = "gemini"
        mode = str(body.get("mode") or thread.mode or "chat")
        if mode not in VALID_MODES:
            mode = "chat"

        sched_pp = body.get("project_path") if "project_path" in body else thread.project_path
        if sched_pp and not _is_remote_allowed_project_path(request, str(sched_pp)):
            return web.json_response(
                {"error": "Yeni yerel klasör bağlama işlemi yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )

        task = hub.db.create_scheduled_task(
            thread_id=tid,
            content=content,
            provider=provider,
            scheduled_for=scheduled_for,
            model=body.get("model"),
            reasoning_effort=body.get("reasoning_effort"),
            mode=mode,
            project_path=sched_pp,
            handoff_strategy=str(body.get("handoff_strategy") or thread.handoff_strategy or "auto"),
            attachment_ids=attachment_ids if isinstance(attachment_ids, list) else [],
            approval_policy=str(body.get("approval_policy") or "auto"),
            multi_providers=body.get("multi_providers") if isinstance(body.get("multi_providers"), list) else [],
            multi_models=body.get("multi_models") if isinstance(body.get("multi_models"), dict) else {},
            multi_efforts=body.get("multi_efforts") if isinstance(body.get("multi_efforts"), dict) else {},
            trigger_type=trigger_type,
        )
        await hub.broadcast({"type": "scheduled_task_updated", "task": task})
        return web.json_response({"task": task}, status=201)

    async def api_delete_schedule(request: web.Request) -> web.Response:
        sid = request.match_info["schedule_id"]
        ok = hub.db.delete_scheduled_task(sid)
        if ok:
            await hub.broadcast({"type": "scheduled_task_deleted", "schedule_id": sid})
        return web.json_response({"deleted": ok})

    async def api_resolve_approval(request: web.Request) -> web.Response:
        aid = request.match_info["approval_id"]
        body = await request.json() if request.can_read_body else {}
        decision = "accept" if str(body.get("decision") or "").lower() == "accept" else "decline"
        fut = hub.pending_approvals.get(aid)
        if not fut or fut.done():
            hub._pending_approval_payloads.pop(aid, None)
            return web.json_response(
                {"ok": False, "expired": True, "error": "Onay isteğinin süresi dolmuş veya zaten yanıtlanmış."},
                status=410,
            )
        fut.set_result(decision)
        hub._pending_approval_payloads.pop(aid, None)
        await hub.broadcast(
            {"type": "approval_resolved", "approval_id": aid, "decision": decision}
        )
        return web.json_response({"ok": True, "approval_id": aid, "decision": decision})

    async def api_cancel_run(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        stopped = hub.cancel_thread_run(tid)
        return web.json_response({"cancelled": stopped})

    async def api_build_summary(request: web.Request) -> web.Response:
        """Seçili sohbet için yerel (0 token) veya isteğe bağlı AI destekli bağlam özeti üretir."""
        tid = request.match_info["id"]
        body = await request.json() if request.can_read_body else {}
        use_ai = bool(body.get("use_ai", False))
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        msgs = hub.db.list_messages(tid)
        if not msgs:
            return web.json_response({"summary": "", "thread": thread.to_dict()})

        local_summary = build_local_structured_summary(msgs)
        final_summary = local_summary

        if use_ai:
            provider = body.get("provider") or thread.active_provider
            adapter = hub.adapters.get(provider)
            if adapter and adapter.resolve_binary():
                prompt = (
                    "Aşağıdaki konuşmayı başka bir AI modeline devretmek üzere en fazla 10 maddede, "
                    "alınan teknik kararları, hedefleri ve son durumu koruyarak Türkçe özetle:\n\n"
                    f"{local_summary[:12000]}"
                )
                async def _noop(_ev: dict[str, Any]) -> None:
                    return None
                res = await adapter.run_turn(
                    run_id=f"sum-{uuid.uuid4()}",
                    prompt=prompt,
                    cwd=str(hub.db.chat_sandbox_dir),
                    mode="chat",
                    resume_session_id=None,
                    on_event=_noop,
                    approval_policy="ask",
                )
                if res.text.strip():
                    final_summary = res.text.strip()

        updated = hub.db.update_thread(tid, rolling_summary=final_summary)
        return web.json_response(
            {
                "summary": final_summary,
                "thread": updated.to_dict() if updated else thread.to_dict(),
            }
        )

    async def api_compact_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        body = await request.json() if request.can_read_body else {}
        use_ai = bool(body.get("use_ai", True))
        provider = body.get("provider")
        model = body.get("model")
        focus_note = body.get("focus_note")
        res = await hub.compact_thread(
            thread_id=tid,
            provider=provider,
            use_ai=use_ai,
            focus_note=focus_note,
            model=model,
        )
        status = 200 if res.get("compacted") else 400
        return web.json_response(res, status=status)

    async def api_uncompact_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        if hub.is_thread_busy(tid):
            return web.json_response(
                {"error": "Bu sohbette aktif bir AI yanıtı veya /compact işlemi sürerken sıkıştırma geri alınamaz."},
                status=409,
            )
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        # Remove compact system cards and restore full message history anchor
        for m in hub.db.list_messages(tid):
            if m.role == "system" and (m.handoff_meta or {}).get("type") == "compact":
                hub.db.delete_message(tid, m.id)
        hub.db.clear_all_provider_sessions(tid)
        updated = hub.db.update_thread(tid, compacted_after_seq=0, rolling_summary=None)
        return web.json_response({"uncompacted": True, "thread": updated.to_dict() if updated else None})

    async def api_thread_diff(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        diff_data = hub.diff_service.get_workspace_diff(tid, thread.project_path)
        return web.json_response(diff_data)

    async def api_thread_diff_reset(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        hub.diff_service.reset_baseline(tid, thread.project_path)
        diff_data = hub.diff_service.get_workspace_diff(tid, thread.project_path)
        return web.json_response(diff_data)

    app.router.add_get("/api/threads", api_list_threads)
    app.router.add_post("/api/threads", api_create_thread)
    app.router.add_post("/api/projects", api_create_project)
    app.router.add_patch("/api/projects/{id}", api_patch_project)
    app.router.add_delete("/api/projects/{id}", api_delete_project)
    app.router.add_get("/api/templates", api_get_templates)
    app.router.add_post("/api/templates", api_save_templates)
    app.router.add_post("/api/sync-local", api_sync_local)
    app.router.add_post("/api/import-archive", api_import_archive)
    app.router.add_get("/api/threads/{id}", api_get_thread)
    app.router.add_patch("/api/threads/{id}", api_patch_thread)
    app.router.add_delete("/api/threads/{id}", api_delete_thread)
    app.router.add_post("/api/threads/{id}/fork", api_fork_thread)
    app.router.add_delete("/api/threads/{id}/messages/{msg_id}", api_delete_message)
    app.router.add_patch("/api/threads/{id}/messages/{msg_id}", api_patch_message)
    app.router.add_post("/api/threads/{id}/messages", api_send_message)
    app.router.add_post("/api/threads/{id}/messages/multi", api_send_multi_message)
    app.router.add_get("/api/schedules", api_list_schedules)
    app.router.add_post("/api/threads/{id}/schedules", api_create_schedule)
    app.router.add_delete("/api/schedules/{schedule_id}", api_delete_schedule)
    app.router.add_post("/api/approvals/{approval_id}", api_resolve_approval)
    app.router.add_post("/api/threads/{id}/cancel", api_cancel_run)
    app.router.add_post("/api/threads/{id}/summarize", api_build_summary)
    app.router.add_post("/api/threads/{id}/compact", api_compact_thread)
    app.router.add_post("/api/threads/{id}/uncompact", api_uncompact_thread)
    app.router.add_get("/api/threads/{id}/diff", api_thread_diff)
    app.router.add_post("/api/threads/{id}/diff/reset", api_thread_diff_reset)
