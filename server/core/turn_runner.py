from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from server.handoff import build_handoff_prompt
from server.services.attachment_service import build_attachment_prompt_block
from server.services.memory_service import (
    build_shared_memory_context,
    extract_and_strip_memory_tags,
    extract_explicit_user_memories,
)
from server.types import VALID_MODES, VALID_PROVIDERS, VALID_STRATEGIES

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


class TurnRunnerMixin:
    """Single-provider turn execution, streaming, and cancellation for OrchestratorHub."""

    async def execute_turn(
        self,
        thread_id: str,
        user_content: str,
        provider: str,
        mode: str | None = None,
        project_path: str | None = None,
        handoff_strategy: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        attachment_ids: list[str] | None = None,
        approval_policy: str | None = None,
        done_future: asyncio.Future[dict[str, Any]] | None = None,
        referenced_thread_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if thread_id in self.active_runs or thread_id in self.compacting_threads:
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette zaten çalışan bir AI yanıtı veya /compact işlemi var."},
                    ensure_ascii=False,
                ),
                content_type="application/json",
            )

        thread = self.db.get_thread(thread_id)
        if not thread:
            raise web.HTTPNotFound(
                text=json.dumps({"error": "Sohbet bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )

        previous_mode = thread.mode
        previous_model = thread.active_model

        if provider not in VALID_PROVIDERS:
            provider = thread.active_provider

        catalog = self.adapters[provider].get_model_catalog()
        valid_model_ids = {m["id"] for m in catalog.get("models", [])}
        chosen_model = (
            model
            if model in valid_model_ids
            else (
                thread.active_model
                if thread.active_model in valid_model_ids
                else catalog.get("default_model")
            )
        )
        model_entry = next(
            (m for m in catalog.get("models", []) if m["id"] == chosen_model),
            None,
        )
        allowed_efforts = model_entry.get("efforts", []) if model_entry else []
        if not allowed_efforts:
            chosen_effort = None
        elif reasoning_effort in allowed_efforts:
            chosen_effort = reasoning_effort
        elif thread.reasoning_effort in allowed_efforts:
            chosen_effort = thread.reasoning_effort
        else:
            chosen_effort = (
                model_entry.get("default_effort")
                if model_entry
                else catalog.get("default_effort")
            )

        updates: dict[str, Any] = {
            "active_provider": provider,
            "active_model": chosen_model,
            "reasoning_effort": chosen_effort,
        }
        if mode in VALID_MODES:
            updates["mode"] = mode
        if project_path is not None:
            updates["project_path"] = project_path.strip() or None
        if handoff_strategy in VALID_STRATEGIES:
            updates["handoff_strategy"] = handoff_strategy

        thread = self.db.update_thread(thread_id, **updates) or thread

        # If mode switched (chat <-> agent) or model changed on same provider,
        # reset native CLI session so the new mode persona (ChatGPT vs Codex Agent) & model take effect cleanly!
        if thread.mode != previous_mode or (
            previous_model and chosen_model and previous_model != chosen_model
        ):
            self.db.clear_provider_session(thread_id, provider)
        # Also if an imported external Codex session is now in pure Chat mode, don't replay its old Codex Agent session
        if (
            thread.mode == "chat"
            and provider == "codex"
            and thread.source_external_id
            and thread.source_external_id.startswith("codex:")
        ):
            self.db.clear_provider_session(thread_id, "codex")

        prior_messages = self.db.list_messages(thread_id)
        prov_session = self.db.get_provider_session(thread_id, provider)
        attachments = self.attachment_service.get_attachments(attachment_ids or [])

        proj_obj = (
            self.db.get_project_by_name_or_path(thread.project_name, thread.project_path)
            if (thread.project_name or thread.project_path)
            else None
        )
        proj_instructions = proj_obj.custom_instructions if proj_obj else None

        # Persist user + assistant placeholder messages IMMEDIATELY and broadcast turn_started
        # BEFORE heavy disk diff / PDF extraction / handoff building so the UI responds in <20ms!
        user_msg = self.db.add_message(
            thread_id=thread_id,
            role="user",
            content=user_content,
            provider=None,
            attachments=attachments,
        )

        assistant_msg = self.db.add_message(
            thread_id=thread_id,
            role="assistant",
            content="",
            provider=provider,
            model=chosen_model,
            reasoning_effort=chosen_effort,
            handoff_meta=None,
        )

        updated_thread = self.db.get_thread(thread_id)
        run_id = str(uuid.uuid4())
        self.active_runs[thread_id] = {
            "run_id": run_id,
            "provider": provider,
            "assistant_message_id": assistant_msg.id,
        }

        await self.broadcast(
            {
                "type": "turn_started",
                "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
                "user_message": user_msg.to_dict(),
                "assistant_message": assistant_msg.to_dict(),
                "run_id": run_id,
            }
        )

        # Deterministic capture for explicit user memory instructions ("Hafızaya kaydet: ...", "Bundan sonra hep...")
        explicit_saved: list[dict[str, Any]] = []
        if self.db.get_setting("shared_memory_enabled", True):
            for em in extract_explicit_user_memories(user_content, thread.project_name):
                saved_m = self.db.add_memory(
                    content=em["content"],
                    scope=em["scope"],
                    project_name=thread.project_name,
                    category=em["category"],
                    source_provider="user",
                    source_thread_id=thread_id,
                    source_message_id=user_msg.id,
                    auto_extracted=True,
                )
                if saved_m:
                    explicit_saved.append(saved_m)
        if explicit_saved:
            await self.broadcast(
                {"type": "memory_saved", "thread_id": thread_id, "memories": explicit_saved}
            )

        clean_policy = approval_policy if approval_policy in ("ask", "auto", "full") else "auto"
        asyncio.create_task(
            self._run_provider_task(
                run_id=run_id,
                thread_id=thread_id,
                assistant_message_id=assistant_msg.id,
                assistant_seq=assistant_msg.seq,
                provider=provider,
                model=chosen_model,
                reasoning_effort=chosen_effort,
                raw_user_content=user_content,
                attachments=attachments,
                prior_messages=prior_messages,
                provider_session=prov_session,
                project_instructions=proj_instructions,
                approval_policy=clean_policy,
                done_future=done_future,
                referenced_thread_ids=referenced_thread_ids or [],
            )
        )

        return {
            "run_id": run_id,
            "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
            "user_message": user_msg.to_dict(),
            "assistant_message": assistant_msg.to_dict(),
        }

    async def _run_provider_task(
        self,
        run_id: str,
        thread_id: str,
        assistant_message_id: str,
        assistant_seq: int,
        provider: str,
        model: str | None,
        reasoning_effort: str | None,
        raw_user_content: str,
        attachments: list[dict[str, Any]],
        prior_messages: list[Any],
        provider_session: Any,
        project_instructions: str | None = None,
        approval_policy: str = "auto",
        done_future: asyncio.Future[dict[str, Any]] | None = None,
        referenced_thread_ids: list[str] | None = None,
    ) -> None:
        thread = self.db.get_thread(thread_id)
        if not thread:
            self.active_runs.pop(thread_id, None)
            return

        adapter = self.adapters[provider]
        exec_cwd = self.resolve_execution_cwd(thread.mode, thread.project_path)

        accumulated_text: list[str] = []
        accumulated_tools: list[dict[str, Any]] = []
        turn_started_ms = int(time.time() * 1000)
        last_db_flush_ts = time.monotonic()
        last_flushed_len = 0
        team_bridge_token: str | None = None
        if thread_id in self.active_runs:
            self.active_runs[thread_id]["text_parts"] = accumulated_text
            self.active_runs[thread_id]["tool_events"] = accumulated_tools
            self.active_runs[thread_id]["text_len"] = 0

        def _utf16_len(s: str) -> int:
            return len(s.encode("utf-16-le")) // 2

        async def _on_stream_event(ev: dict[str, Any]) -> None:
            nonlocal last_db_flush_ts, last_flushed_len
            etype = ev.get("type")
            if etype == "text_delta":
                delta = str(ev.get("delta") or "")
                if delta:
                    run_info = self.active_runs.get(thread_id)
                    offset = int(run_info.get("text_len", 0)) if run_info else sum(_utf16_len(x) for x in accumulated_text)
                    accumulated_text.append(delta)
                    new_len = offset + _utf16_len(delta)
                    if run_info is not None:
                        run_info["text_len"] = new_len
                    now_m = time.monotonic()
                    if now_m - last_db_flush_ts >= 4.0:
                        last_db_flush_ts = now_m
                        last_flushed_len = new_len
                        try:
                            self.db.update_message(
                                message_id=assistant_message_id,
                                content="".join(accumulated_text),
                            )
                        except Exception:
                            pass
                    await self.broadcast(
                        {
                            "type": "message_delta",
                            "thread_id": thread_id,
                            "message_id": assistant_message_id,
                            "provider": provider,
                            "delta": delta,
                            "offset": offset,
                        }
                    )
            elif etype == "text_reset":
                accumulated_text.clear()
                last_flushed_len = 0
                run_info = self.active_runs.get(thread_id)
                if run_info is not None:
                    run_info["text_len"] = 0
                    run_info["text_reset"] = True
                try:
                    self.db.update_message(message_id=assistant_message_id, content="")
                except Exception:
                    pass
                await self.broadcast(
                    {
                        "type": "message_reset",
                        "thread_id": thread_id,
                        "message_id": assistant_message_id,
                        "provider": provider,
                    }
                )
            elif etype == "tool_event":
                tool = ev.get("tool")
                if tool:
                    cur_len = int((self.active_runs.get(thread_id) or {}).get("text_len", 0))
                    if cur_len > last_flushed_len:
                        last_flushed_len = cur_len
                        last_db_flush_ts = time.monotonic()
                        try:
                            self.db.update_message(
                                message_id=assistant_message_id,
                                content="".join(accumulated_text),
                            )
                        except Exception:
                            pass
                    clean_tool = {k: v for k, v in tool.items() if k != "_raw"}
                    t_item_id = clean_tool.get("item_id")
                    updated_existing = False
                    if tool.get("update_last") and accumulated_tools:
                        if t_item_id:
                            for idx_t in range(len(accumulated_tools) - 1, -1, -1):
                                if accumulated_tools[idx_t].get("item_id") == t_item_id:
                                    accumulated_tools[idx_t] = clean_tool
                                    updated_existing = True
                                    break
                        elif accumulated_tools[-1].get("name") == tool.get("name"):
                            accumulated_tools[-1] = clean_tool
                            updated_existing = True
                    if not updated_existing:
                        accumulated_tools.append(clean_tool)
                    await self.broadcast(
                        {
                            "type": "tool_event",
                            "thread_id": thread_id,
                            "message_id": assistant_message_id,
                            "provider": provider,
                            "tool": clean_tool,
                        }
                    )
            elif etype == "subagent_event":
                if team_bridge_token:
                    node_payload = dict(ev)
                    node_payload.setdefault("provider", provider)
                    node_payload.setdefault("model", model)
                    node_payload.setdefault("effort", reasoning_effort or "medium")
                    await self.upsert_autonomous_team_node(team_bridge_token, node_payload)

        async def _on_approval_request(req: dict[str, Any]) -> str:
            aid = str(req.get("id") or uuid.uuid4())
            req["id"] = aid
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[str] = loop.create_future()
            self.pending_approvals[aid] = fut
            self._thread_approvals.setdefault(thread_id, set()).add(aid)
            ap_payload = {
                "type": "approval_request",
                "thread_id": thread_id,
                "thread_title": thread.title,
                "message_id": assistant_message_id,
                "provider": provider,
                "approval": req,
            }
            self._pending_approval_payloads[aid] = ap_payload
            await self.broadcast(ap_payload)
            try:
                return await asyncio.wait_for(fut, timeout=180.0)
            except Exception:
                return "decline"
            finally:
                self.pending_approvals.pop(aid, None)
                self._pending_approval_payloads.pop(aid, None)
                t_set = self._thread_approvals.get(thread_id)
                if t_set:
                    t_set.discard(aid)

        try:
            # Heavy workspace diff / attachment extraction / handoff compilation runs OFF the
            # asyncio event loop so the UI never freezes after clicking Send!
            def _prepare_turn_context() -> tuple[dict[str, Any], list[str], str, list[str], list[str], Any]:
                b_snap: dict[str, Any] = {}
                ws_changed: list[str] = []
                if thread.mode == "agent" and thread.project_path:
                    self.diff_service.capture_baseline(thread.id, thread.project_path)
                    b_snap = self.diff_service.snapshot_single_turn(thread.project_path)
                    diff_st = self.diff_service.get_workspace_diff(thread.id, thread.project_path)
                    ws_changed = [f["path"] for f in diff_st.get("files", [])]

                att_block, img_paths, ex_dirs = build_attachment_prompt_block(attachments)
                prompt_with_att = (
                    f"{att_block}\n\n{raw_user_content}".strip() if att_block else raw_user_content
                )
                hoff = build_handoff_prompt(
                    thread=thread,
                    prior_messages=prior_messages,
                    current_user_message=prompt_with_att,
                    target_provider=provider,
                    provider_session=provider_session,
                    strategy_override=thread.handoff_strategy,
                    workspace_modified_files=ws_changed,
                    project_instructions=project_instructions,
                )
                # Inject Shared Cross-AI Memory on fresh/switched turns (or when newer memories exist)
                # + @Sohbet references + lightweight FTS5 cross-thread recall
                last_prior_ts = max((m.created_at for m in prior_messages), default=0)
                has_newer_mem = False
                if hoff.used_resume_session_id is not None and last_prior_ts > 0:
                    recent_mems = self.db.list_memories()[:5]
                    has_newer_mem = any(m["updated_at"] > last_prior_ts for m in recent_mems)
                include_profile = (hoff.used_resume_session_id is None) or has_newer_mem
                mem_prefix, mem_meta = build_shared_memory_context(
                    db=self.db,
                    thread=thread,
                    user_message=raw_user_content,
                    referenced_thread_ids=referenced_thread_ids,
                    include_memory_profile=include_profile,
                )
                return b_snap, ws_changed, prompt_with_att, img_paths, ex_dirs, hoff, mem_prefix, mem_meta

            before_snap, workspace_changed, user_content, image_paths, extra_dirs, handoff_used, mem_prefix, mem_meta = (
                await asyncio.to_thread(_prepare_turn_context)
            )

            _consult_script = Path(__file__).resolve().parent.parent / "scripts" / "ask_ai.py"
            _video_preview_script = Path(__file__).resolve().parent.parent / "scripts" / "make_video_preview.py"
            _wants_consult = bool(
                re.search(
                    r"\b(astra|opus|sonnet|fable|haiku|neon|carbon|hydrogen|claude|gemini|codex|chatgpt)\b",
                    raw_user_content or "",
                    re.IGNORECASE,
                )
            )
            _wants_video = bool(
                provider == "gemini"
                and _video_preview_script.is_file()
                and re.search(r"(?:\.(?:mp4|mov|mkv|avi|webm)\b|\b(?:video|videoyu|izle)\b)", raw_user_content or "", re.IGNORECASE)
            )

            def _compose_effective_prompt(hoff_obj: Any, mem_pref: str) -> str:
                eff = f"{mem_pref}\n\n{hoff_obj.final_prompt}" if mem_pref else hoff_obj.final_prompt
                if _wants_video:
                    eff = (
                        "<relay_video_hint>\n"
                        "Büyük (>12 MB) bir videoyu doğrudan ses+görüntü olarak izlemek için önce şu komutla <10 MB sesli MP4 önizleme çıkarıp "
                        "ardından oluşan dosyayı `read_file` ile doğrudan izleyebilirsin:\n"
                        f'python "{_video_preview_script}" "<video_yolu>"\n'
                        "</relay_video_hint>\n\n"
                        + eff
                    )
                if _consult_script.is_file() and (
                    hoff_obj.used_resume_session_id is None or _wants_consult
                ):
                    eff = (
                        "<relay_ai_consult>\n"
                        "Kullanıcı başka bir AI modeline danışmanı veya birden fazla alt agent (Araştırmacı, Denetçi, Kodlayıcı vb.) "
                        "çağırmanı istediğinde şu komutu kullan (kullanıcı istemedikçe ASLA çağırma):\n"
                        f'python "{_consult_script}" <hedef> --role "<Rol Adı>" --effort medium --cwd "{exec_cwd}" "Görev"\n'
                        "Hedefler: astra (gpt-6.3-astra), sol (gpt-6.2-sol), opus (claude-opus-5-6), "
                        "sonnet (claude-sonnet-5-6), fable (claude-fable-5-2), haiku (claude-haiku-5-5), "
                        "neon (gemini-4-neon), carbon (gemini-4-carbon), hydrogen (gemini-4-hydrogen).\n"
                        "`--role` verdiğinde (ör. `--role Araştırmacı`, `--role Denetçi`) bu alt agent'lar kullanıcının "
                        "canlı İş Akışı Şemasında ayrı dallar halinde anlık görünür; paralel işlerde birden fazla komutu "
                        "aynı anda başlatıp sonuçları birleştirerek kullanıcıya sunabilirsin.\n"
                        "</relay_ai_consult>\n\n"
                        + eff
                    )
                if thread.mode == "agent" and approval_policy == "ask":
                    eff = (
                        "<onay_politikasi>\n"
                        "Kullanıcı 'Onay iste' modunu seçti. Dosyaları değiştirmeden, silmeden, "
                        "terminal komutu çalıştırmadan veya internete çıkmadan önce yapacağın işlemleri "
                        "madde madde planlayıp kullanıcıdan onay iste; onay almadan yazma işlemi yapma.\n"
                        "</onay_politikasi>\n\n"
                        + eff
                    )
                return eff

            effective_prompt = _compose_effective_prompt(handoff_used, mem_prefix)

            local_cli_missing = self.bridge_service.is_cloud_mode() and (adapter.resolve_binary() is None)
            use_pc_bridge = self.bridge_service.is_cloud_mode() and (
                thread.mode == "agent" or local_cli_missing
            )
            bridge_atts: list[dict[str, str]] = []
            if use_pc_bridge:
                import base64 as _b64
                from pathlib import Path as _Path

                for p_str in image_paths or []:
                    try:
                        fp = _Path(p_str)
                        if fp.is_file() and fp.stat().st_size <= 8 * 1024 * 1024:
                            bridge_atts.append(
                                {
                                    "name": fp.name,
                                    "b64": _b64.b64encode(fp.read_bytes()).decode("ascii"),
                                    "is_image": True,
                                }
                            )
                    except Exception:
                        pass

            async def _dispatch_turn(prompt_to_send: str, resume_sid: str | None) -> Any:
                if self.active_runs.get(thread_id, {}).get("cancel_requested"):
                    from server.providers.base import AdapterRunResult as _AR
                    return _AR(text="", native_session_id=resume_sid, exit_code=1, cancelled=True)
                if use_pc_bridge:
                    return await self.bridge_service.execute_remote_turn(
                        run_id=run_id,
                        provider=provider,
                        prompt=prompt_to_send,
                        cwd=thread.project_path,
                        mode=thread.mode,
                        resume_session_id=resume_sid,
                        on_event=_on_stream_event,
                        model=model,
                        reasoning_effort=reasoning_effort,
                        approval_policy=approval_policy,
                        approval_callback=_on_approval_request,
                        attachment_files=bridge_atts,
                    )
                return await adapter.run_turn(
                    run_id=run_id,
                    prompt=prompt_to_send,
                    cwd=exec_cwd,
                    mode=thread.mode,
                    resume_session_id=resume_sid,
                    on_event=_on_stream_event,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    image_paths=image_paths,
                    extra_dirs=extra_dirs,
                    approval_policy=approval_policy,
                    approval_callback=_on_approval_request,
                )

            import os as _os
            if not use_pc_bridge:
                team_bridge_token = self.issue_team_bridge_token(
                    thread_id=thread_id,
                    run_id=run_id,
                    provider=provider,
                    model=model,
                    goal=raw_user_content,
                )
                relay_port = _os.environ.get("AI_HUB_PORT", "3090")
                if hasattr(adapter, "set_run_env"):
                    run_env = {
                        "RELAY_TEAM_TOKEN": team_bridge_token,
                        "RELAY_API_URL": f"http://127.0.0.1:{relay_port}",
                    }
                    # Pass other providers' native session IDs for this thread so ask_ai.py
                    # automatically resumes their exact conversation context (e.g. GPT asking
                    # Claude about work Claude just did in the previous message!).
                    for other_p in ("gemini", "claude", "codex"):
                        if other_p == provider:
                            continue
                        try:
                            other_sess = self.db.get_provider_session(thread_id, other_p)
                            if other_sess and other_sess.native_session_id:
                                run_env[f"RELAY_THREAD_SESSION_{other_p.upper()}"] = str(other_sess.native_session_id)
                        except Exception:
                            pass
                    adapter.set_run_env(run_id, run_env)

            result = await _dispatch_turn(effective_prompt, handoff_used.used_resume_session_id)

            # Automatic fallback if --resume session expired or belonged to another folder (works on BOTH local & PC bridge!)
            if (
                handoff_used.used_resume_session_id
                and result.exit_code != 0
                and not result.cancelled
                and not result.text.strip()
            ):
                self.db.clear_provider_session(thread_id, provider)
                accumulated_text.clear()
                accumulated_tools.clear()
                def _rebuild_retry_context() -> tuple[Any, str]:
                    hoff_retry = build_handoff_prompt(
                        thread=thread,
                        prior_messages=prior_messages,
                        current_user_message=user_content,
                        target_provider=provider,
                        provider_session=None,
                        strategy_override=thread.handoff_strategy,
                        workspace_modified_files=workspace_changed,
                        project_instructions=project_instructions,
                        force_no_resume=True,
                    )
                    retry_mem_prefix, _ = build_shared_memory_context(
                        db=self.db,
                        thread=thread,
                        user_message=raw_user_content,
                        referenced_thread_ids=referenced_thread_ids,
                        include_memory_profile=True,
                    )
                    return hoff_retry, retry_mem_prefix

                handoff_used, retry_mem_prefix = await asyncio.to_thread(_rebuild_retry_context)
                retry_effective_prompt = _compose_effective_prompt(handoff_used, retry_mem_prefix)
                result = await _dispatch_turn(retry_effective_prompt, None)

            def _compute_fs_changed_and_checkpoint() -> tuple[list[str], dict[str, Any] | None]:
                if thread.mode == "agent" and thread.project_path:
                    after_s = self.diff_service.snapshot_single_turn(thread.project_path)
                    fs_c = self.diff_service.diff_between_snapshots(before_snap, after_s)
                    combined = list(dict.fromkeys(result.modified_files + fs_c))
                    cp = self.checkpoint_service.save_turn_checkpoint(
                        thread_id=thread_id,
                        message_id=assistant_message_id,
                        project_path=thread.project_path,
                        before_snap=before_snap,
                        after_snap=after_s,
                        modified_files=combined,
                    )
                    return combined, cp
                return list(dict.fromkeys(result.modified_files)), None

            all_modified, checkpoint_info = await asyncio.to_thread(_compute_fs_changed_and_checkpoint)

            final_content = result.text.strip() or "".join(accumulated_text).strip()
            auto_saved_memories: list[dict[str, Any]] = []
            if final_content and not result.cancelled:
                cleaned_reply, extracted_tags = extract_and_strip_memory_tags(final_content)
                if extracted_tags:
                    final_content = cleaned_reply
                    if self.db.get_setting("shared_memory_enabled", True):
                        for item in extracted_tags:
                            saved_m = self.db.add_memory(
                                content=item["content"],
                                scope=item["scope"],
                                project_name=thread.project_name,
                                category=item["category"],
                                source_provider=provider,
                                source_thread_id=thread_id,
                                source_message_id=assistant_message_id,
                                auto_extracted=True,
                            )
                            if saved_m:
                                auto_saved_memories.append(saved_m)

            if result.cancelled:
                final_content = (
                    (final_content + "\n\n*(Durduruldu)*").strip()
                    if final_content
                    else "*(Yanıt kullanıcı tarafından durduruldu.)*"
                )
            elif not final_content and result.error:
                final_content = f"**Hata ({adapter.label}):** {result.error}"
            elif final_content and result.error:
                final_content = f"{final_content}\n\n---\n⚠️ **Yanıt yarım kaldı ({adapter.label}):** {result.error}"

            completed_at_ms = int(time.time() * 1000)
            duration_ms = max(0, completed_at_ms - turn_started_ms)
            final_meta = dict(handoff_used.to_meta() or {})
            final_meta["duration_ms"] = duration_ms
            final_meta["started_at_ms"] = turn_started_ms
            final_meta["completed_at_ms"] = completed_at_ms
            if checkpoint_info:
                final_meta["checkpoint"] = checkpoint_info
            if mem_meta.get("referenced_threads"):
                final_meta["referenced_threads"] = mem_meta["referenced_threads"]
            if mem_meta.get("auto_recalled_threads"):
                final_meta["auto_recalled_threads"] = mem_meta["auto_recalled_threads"]
            if auto_saved_memories:
                final_meta["saved_memories"] = [
                    {"id": m["id"], "scope": m["scope"], "content": m["content"]}
                    for m in auto_saved_memories
                ]

            saved_msg = self.db.update_message(
                message_id=assistant_message_id,
                content=final_content or "*(Boş yanıt)*",
                tool_events=result.tool_events or accumulated_tools,
                modified_files=all_modified,
                handoff_meta=final_meta,
                created_at=completed_at_ms,
            )

            if auto_saved_memories:
                await self.broadcast(
                    {
                        "type": "memory_saved",
                        "thread_id": thread_id,
                        "message_id": assistant_message_id,
                        "provider": provider,
                        "memories": auto_saved_memories,
                    }
                )

            # Save native session ID & sync sequence so next turns use native --resume (0 extra tokens!)
            if result.native_session_id and not result.error and not result.cancelled:
                self.db.upsert_provider_session(
                    thread_id=thread_id,
                    provider=provider,
                    native_session_id=result.native_session_id,
                    last_synced_seq=assistant_seq,
                )

            if team_bridge_token:
                await self.finalize_autonomous_team_for_token(
                    team_bridge_token,
                    final_output=final_content,
                    cancelled=bool(result.cancelled),
                    error=result.error or (f"Hata kodu: {result.exit_code}" if result.exit_code != 0 and not result.cancelled else None),
                )
                team_bridge_token = None

            refreshed_thread = self.db.get_thread(thread_id)
            await self.broadcast(
                {
                    "type": "turn_completed",
                    "thread_id": thread_id,
                    "thread": refreshed_thread.to_dict() if refreshed_thread else None,
                    "message": saved_msg.to_dict() if saved_msg else None,
                    "error": result.error,
                    "cancelled": result.cancelled,
                }
            )
            if done_future and not done_future.done():
                done_future.set_result(
                    {
                        "ok": (result.exit_code == 0 and not result.error and not result.cancelled),
                        "exit_code": result.exit_code,
                        "text": final_content,
                        "error": result.error,
                        "cancelled": result.cancelled,
                        "assistant_message_id": assistant_message_id,
                    }
                )
        except Exception as exc:
            partial_so_far = "".join(accumulated_text).strip()
            if team_bridge_token:
                try:
                    await self.finalize_autonomous_team_for_token(
                        team_bridge_token,
                        final_output=partial_so_far,
                        cancelled=False,
                        error=str(exc),
                    )
                except Exception:
                    pass
                team_bridge_token = None
            err_txt = (
                f"{partial_so_far}\n\n---\n⚠️ **Beklenmeyen Sunucu Hatası:** {exc}"
                if partial_so_far
                else f"**Beklenmeyen Sunucu Hatası:** {exc}"
            )
            saved_msg = self.db.update_message(
                message_id=assistant_message_id,
                content=err_txt,
            )
            await self.broadcast(
                {
                    "type": "turn_completed",
                    "thread_id": thread_id,
                    "message": saved_msg.to_dict() if saved_msg else None,
                    "error": str(exc),
                    "cancelled": False,
                }
            )
            if done_future and not done_future.done():
                done_future.set_result(
                    {
                        "ok": False,
                        "exit_code": 1,
                        "text": err_txt,
                        "error": str(exc),
                        "cancelled": False,
                        "assistant_message_id": assistant_message_id,
                    }
                )
        finally:
            if hasattr(adapter, "_run_extra_env"):
                adapter._run_extra_env.pop(run_id, None)
            if team_bridge_token:
                try:
                    await self.finalize_autonomous_team_for_token(
                        team_bridge_token,
                        final_output="".join(accumulated_text).strip(),
                        cancelled=True,
                    )
                except Exception:
                    pass
            self.active_runs.pop(thread_id, None)

    def cancel_thread_run(self, thread_id: str) -> bool:
        info = self.active_runs.get(thread_id)
        if not info:
            return False
        # Immediately unblock any pending approval prompts so Stop never hangs 3-5 minutes
        self.decline_thread_approvals(thread_id)
        if info.get("team") and info.get("team_run_id"):
            info["cancel_requested"] = True
            for _nid, (prov, sub_rid) in list((info.get("child_runs") or {}).items()):
                try:
                    self.adapters[prov].cancel_run(sub_rid)
                except Exception:
                    pass
            return True
        if info.get("multi"):
            info["cancel_requested"] = True
            any_ok = False
            for sub in (info.get("sub_runs") or {}).values():
                ad = self.adapters.get(sub.get("provider", ""))
                if ad and sub.get("run_id"):
                    any_ok = ad.cancel_run(sub["run_id"]) or any_ok
            return any_ok or bool(info.get("preparing"))
        info["cancel_requested"] = True
        if info["run_id"] in self.bridge_service._pending_runs:
            asyncio.create_task(self.bridge_service.cancel_remote_turn(info["run_id"]))
            return True
        adapter = self.adapters.get(info["provider"])
        if not adapter:
            return True
        return adapter.cancel_run(info["run_id"]) or True
