from __future__ import annotations

import asyncio
import json
import time
import uuid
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


class MultiRunnerMixin:
    """Parallel multi-provider send (Multi-Send) engine for OrchestratorHub."""

    async def execute_multi_turn(
        self,
        thread_id: str,
        user_content: str,
        providers: list[str],
        models: dict[str, str] | None = None,
        efforts: dict[str, str | None] | None = None,
        mode: str | None = None,
        project_path: str | None = None,
        handoff_strategy: str | None = None,
        attachment_ids: list[str] | None = None,
        approval_policy: str | None = None,
        done_future: asyncio.Future[dict[str, Any]] | None = None,
        referenced_thread_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        thread = self.db.get_thread(thread_id)
        if not thread:
            raise web.HTTPNotFound(
                text=json.dumps({"error": "Sohbet bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )
        if self.is_thread_busy(thread_id):
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette zaten devam eden bir AI yanıtı veya /compact işlemi var."},
                    ensure_ascii=False,
                ),
                content_type="application/json",
            )

        clean_providers: list[str] = []
        for p in providers:
            if p in VALID_PROVIDERS and p not in clean_providers:
                clean_providers.append(p)
        if not clean_providers:
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "En az bir geçerli AI seçin."}, ensure_ascii=False),
                content_type="application/json",
            )

        # Reserve active_runs BEFORE the first await to eliminate race windows with /compact or duplicate sends!
        self.active_runs[thread_id] = {
            "multi": True,
            "preparing": True,
            "sub_runs": {},
        }
        try:
            return await self._prepare_and_launch_multi_turn(
                thread_id=thread_id,
                thread=thread,
                user_content=user_content,
                clean_providers=clean_providers,
                models=models,
                efforts=efforts,
                mode=mode,
                project_path=project_path,
                handoff_strategy=handoff_strategy,
                attachment_ids=attachment_ids,
                approval_policy=approval_policy,
                done_future=done_future,
                referenced_thread_ids=referenced_thread_ids,
            )
        except BaseException:
            self.active_runs.pop(thread_id, None)
            raise

    async def _prepare_and_launch_multi_turn(
        self,
        *,
        thread_id: str,
        thread: Any,
        user_content: str,
        clean_providers: list[str],
        models: dict[str, str] | None,
        efforts: dict[str, str | None] | None,
        mode: str | None,
        project_path: str | None,
        handoff_strategy: str | None,
        attachment_ids: list[str] | None,
        approval_policy: str | None,
        done_future: asyncio.Future[dict[str, Any]] | None,
        referenced_thread_ids: list[str] | None,
    ) -> dict[str, Any]:

        updates: dict[str, Any] = {}
        if mode in VALID_MODES:
            updates["mode"] = mode
        if project_path is not None:
            updates["project_path"] = project_path.strip() or None
        if handoff_strategy in VALID_STRATEGIES:
            updates["handoff_strategy"] = handoff_strategy
        if thread.title == "Yeni Sohbet" and user_content.strip():
            clean_title = " ".join(user_content.strip().split())[:52]
            updates["title"] = clean_title
        if updates:
            thread = self.db.update_thread(thread_id, **updates) or thread

        prior_messages = self.db.list_messages(thread_id)
        workspace_changed: list[str] = []
        if thread.mode == "agent" and thread.project_path:
            def _multi_ws_diff() -> list[str]:
                self.diff_service.capture_baseline(thread.id, thread.project_path)
                diff_state = self.diff_service.get_workspace_diff(thread.id, thread.project_path)
                return [f["path"] for f in diff_state.get("files", [])]
            workspace_changed = await asyncio.to_thread(_multi_ws_diff)

        attachments = self.attachment_service.get_attachments(attachment_ids or [])
        att_block, image_paths, extra_dirs = await asyncio.to_thread(
            build_attachment_prompt_block, attachments
        )
        prompt_with_attachments = (
            f"{att_block}\n\n{user_content}".strip() if att_block else user_content
        )

        proj_obj = (
            self.db.get_project_by_name_or_path(thread.project_name, thread.project_path)
            if (thread.project_name or thread.project_path)
            else None
        )
        proj_instructions = proj_obj.custom_instructions if proj_obj else None

        user_msg = self.db.add_message(
            thread_id=thread_id,
            role="user",
            content=user_content,
            provider=None,
            attachments=attachments,
        )

        mem_prefix, _mem_meta = await asyncio.to_thread(
            build_shared_memory_context,
            self.db,
            thread,
            user_content,
            referenced_thread_ids or [],
            True,
        )
        if self.db.get_setting("shared_memory_enabled", True):
            for em in extract_explicit_user_memories(user_content, thread.project_name):
                self.db.add_memory(
                    content=em["content"],
                    scope=em["scope"],
                    project_name=thread.project_name,
                    category=em["category"],
                    source_provider="user",
                    source_thread_id=thread_id,
                    source_message_id=user_msg.id,
                    auto_extracted=True,
                )

        models_map = models or {}
        efforts_map = efforts or {}
        assistant_msgs: list[dict[str, Any]] = []
        sub_runs: dict[str, dict[str, Any]] = {}
        tasks_to_spawn: list[dict[str, Any]] = []

        for prov in clean_providers:
            chosen_m, chosen_e = self._resolve_model_and_effort(
                prov, models_map.get(prov), efforts_map.get(prov)
            )
            prov_session = self.db.get_provider_session(thread_id, prov)
            handoff = build_handoff_prompt(
                thread=thread,
                prior_messages=prior_messages,
                current_user_message=prompt_with_attachments,
                target_provider=prov,
                provider_session=prov_session,
                strategy_override=thread.handoff_strategy,
                workspace_modified_files=workspace_changed,
                project_instructions=proj_instructions,
            )
            if mem_prefix:
                handoff.final_prompt = f"{mem_prefix}\n\n{handoff.final_prompt}"
            a_meta = dict(handoff.to_meta() or {})
            a_meta["multi_send"] = True
            a_msg = self.db.add_message(
                thread_id=thread_id,
                role="assistant",
                content="",
                provider=prov,
                model=chosen_m,
                reasoning_effort=chosen_e,
                handoff_meta=a_meta,
            )
            rid = str(uuid.uuid4())
            sub_runs[a_msg.id] = {
                "run_id": rid,
                "provider": prov,
                "assistant_message_id": a_msg.id,
                "text_parts": [],
                "tool_events": [],
                "text_len": 0,
                "done": False,
            }
            assistant_msgs.append(a_msg.to_dict())
            tasks_to_spawn.append(
                {
                    "run_id": rid,
                    "provider": prov,
                    "model": chosen_m,
                    "effort": chosen_e,
                    "assistant_msg": a_msg,
                    "handoff": handoff,
                    "retry_ctx": {
                        "prior_messages": prior_messages,
                        "user_content": prompt_with_attachments,
                        "workspace_changed": workspace_changed,
                        "project_instructions": proj_instructions,
                        "mem_prefix": mem_prefix,
                    },
                }
            )

        if self.active_runs.get(thread_id, {}).get("cancel_requested"):
            # Mark any placeholder assistant messages as cancelled and notify UI cleanly
            for spec in tasks_to_spawn:
                am = spec["assistant_msg"]
                self.db.update_message(
                    message_id=am.id,
                    content="*(Yanıt kullanıcı tarafından durduruldu.)*",
                )
            self.active_runs.pop(thread_id, None)
            refreshed = self.db.get_thread(thread_id)
            await self.broadcast(
                {
                    "type": "multi_turn_finished",
                    "thread_id": thread_id,
                    "thread": refreshed.to_dict() if refreshed else thread.to_dict(),
                    "cancelled": True,
                }
            )
            if done_future and not done_future.done():
                done_future.set_result({"ok": False, "error": None, "cancelled": True})
            return {
                "thread": refreshed.to_dict() if refreshed else thread.to_dict(),
                "user_message": user_msg.to_dict(),
                "assistant_messages": assistant_msgs,
                "cancelled": True,
            }

        updated_thread = self.db.get_thread(thread_id)
        self.active_runs[thread_id] = {
            "multi": True,
            "sub_runs": sub_runs,
        }

        await self.broadcast(
            {
                "type": "multi_turn_started",
                "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
                "user_message": user_msg.to_dict(),
                "assistant_messages": assistant_msgs,
            }
        )

        clean_policy = approval_policy if approval_policy in ("ask", "auto", "full") else "auto"
        asyncio.create_task(
            self._run_multi_coordinator(
                thread_id=thread_id,
                tasks_spec=tasks_to_spawn,
                image_paths=image_paths,
                extra_dirs=extra_dirs,
                approval_policy=clean_policy,
                done_future=done_future,
            )
        )

        return {
            "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
            "user_message": user_msg.to_dict(),
            "assistant_messages": assistant_msgs,
        }

    async def _run_multi_coordinator(
        self,
        thread_id: str,
        tasks_spec: list[dict[str, Any]],
        image_paths: list[str] | None,
        extra_dirs: list[str] | None,
        approval_policy: str,
        done_future: asyncio.Future[dict[str, Any]] | None = None,
    ) -> None:
        thread = self.db.get_thread(thread_id)
        if not thread:
            self.active_runs.pop(thread_id, None)
            if done_future and not done_future.done():
                done_future.set_result({"ok": False, "error": "Sohbet bulunamadı.", "cancelled": False})
            return
        exec_cwd = self.resolve_execution_cwd(thread.mode, thread.project_path)
        outcomes: list[dict[str, Any]] = []

        async def _run_one(spec: dict[str, Any]) -> None:
            prov = spec["provider"]
            run_id = spec["run_id"]
            a_msg = spec["assistant_msg"]
            handoff = spec["handoff"]
            adapter = self.adapters[prov]
            turn_started_ms = int(time.time() * 1000)
            last_db_flush_ts = time.monotonic()

            run_box = self.active_runs.get(thread_id, {})
            sub = (run_box.get("sub_runs") or {}).get(a_msg.id, {})
            accumulated_text: list[str] = sub.get("text_parts", [])
            accumulated_tools: list[dict[str, Any]] = sub.get("tool_events", [])

            async def _on_ev(ev: dict[str, Any]) -> None:
                nonlocal last_db_flush_ts
                etype = ev.get("type")
                if etype == "text_delta":
                    delta = str(ev.get("delta") or "")
                    if delta:
                        offset = int(sub.get("text_len", 0))
                        accumulated_text.append(delta)
                        sub["text_len"] = offset + (len(delta.encode("utf-16-le")) // 2)
                        now_m = time.monotonic()
                        if now_m - last_db_flush_ts >= 4.0:
                            last_db_flush_ts = now_m
                            try:
                                self.db.update_message(
                                    message_id=a_msg.id,
                                    content="".join(accumulated_text),
                                )
                            except Exception:
                                pass
                        await self.broadcast(
                            {
                                "type": "message_delta",
                                "thread_id": thread_id,
                                "message_id": a_msg.id,
                                "provider": prov,
                                "delta": delta,
                                "offset": offset,
                            }
                        )
                elif etype == "text_reset":
                    accumulated_text.clear()
                    sub["text_len"] = 0
                    sub["text_reset"] = True
                    try:
                        self.db.update_message(message_id=a_msg.id, content="")
                    except Exception:
                        pass
                    await self.broadcast(
                        {
                            "type": "message_reset",
                            "thread_id": thread_id,
                            "message_id": a_msg.id,
                            "provider": prov,
                        }
                    )
                elif etype == "tool_event":
                    tool = ev.get("tool")
                    if tool:
                        clean_tool = {k: v for k, v in tool.items() if k != "_raw"}
                        t_iid = clean_tool.get("item_id")
                        upd_ok = False
                        if tool.get("update_last") and accumulated_tools:
                            if t_iid:
                                for ti in range(len(accumulated_tools) - 1, -1, -1):
                                    if accumulated_tools[ti].get("item_id") == t_iid:
                                        accumulated_tools[ti] = clean_tool
                                        upd_ok = True
                                        break
                            elif accumulated_tools[-1].get("name") == tool.get("name"):
                                accumulated_tools[-1] = clean_tool
                                upd_ok = True
                        if not upd_ok:
                            accumulated_tools.append(clean_tool)
                        await self.broadcast(
                            {
                                "type": "tool_event",
                                "thread_id": thread_id,
                                "message_id": a_msg.id,
                                "provider": prov,
                                "tool": clean_tool,
                            }
                        )

            async def _on_approval(req: dict[str, Any]) -> str:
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
                    "provider": prov,
                    "approval": req,
                }
                self._pending_approval_payloads[aid] = ap_payload
                await self.broadcast(ap_payload)
                try:
                    return await asyncio.wait_for(fut, timeout=300.0)
                except Exception:
                    return "decline"
                finally:
                    self.pending_approvals.pop(aid, None)
                    self._pending_approval_payloads.pop(aid, None)
                    t_set = self._thread_approvals.get(thread_id)
                    if t_set:
                        t_set.discard(aid)

            try:
                before_snap_one: dict[str, str] | None = None
                if thread.mode == "agent" and thread.project_path:
                    before_snap_one = await asyncio.to_thread(
                        self.diff_service.snapshot_single_turn, thread.project_path
                    )
                result = await adapter.run_turn(
                    run_id=run_id,
                    prompt=handoff.final_prompt,
                    cwd=exec_cwd,
                    mode=thread.mode,
                    resume_session_id=handoff.used_resume_session_id,
                    on_event=_on_ev,
                    model=spec["model"],
                    reasoning_effort=spec["effort"],
                    image_paths=image_paths,
                    extra_dirs=extra_dirs,
                    approval_policy=approval_policy,
                    approval_callback=_on_approval,
                )
                # Automatic expired-session fallback retry for multi-send
                if (
                    handoff.used_resume_session_id
                    and result.exit_code != 0
                    and not result.cancelled
                    and not result.text.strip()
                ):
                    self.db.clear_provider_session(thread_id, prov)
                    accumulated_text.clear()
                    accumulated_tools.clear()
                    rctx = spec.get("retry_ctx") or {}
                    retry_hoff = await asyncio.to_thread(
                        build_handoff_prompt,
                        thread=thread,
                        prior_messages=rctx.get("prior_messages") or [],
                        current_user_message=rctx.get("user_content") or "",
                        target_provider=prov,
                        provider_session=None,
                        strategy_override=thread.handoff_strategy,
                        workspace_modified_files=rctx.get("workspace_changed") or [],
                        project_instructions=rctx.get("project_instructions"),
                        force_no_resume=True,
                    )
                    handoff = retry_hoff
                    retry_mem = str(rctx.get("mem_prefix") or "")
                    retry_prompt = (
                        f"{retry_mem}\n\n{retry_hoff.final_prompt}" if retry_mem else retry_hoff.final_prompt
                    )
                    result = await adapter.run_turn(
                        run_id=run_id,
                        prompt=retry_prompt,
                        cwd=exec_cwd,
                        mode=thread.mode,
                        resume_session_id=None,
                        on_event=_on_ev,
                        model=spec["model"],
                        reasoning_effort=spec["effort"],
                        image_paths=image_paths,
                        extra_dirs=extra_dirs,
                        approval_policy=approval_policy,
                        approval_callback=_on_approval,
                    )
                outcomes.append(
                    {
                        "provider": prov,
                        "ok": (result.exit_code == 0 and not result.error and not result.cancelled),
                        "error": result.error,
                        "cancelled": result.cancelled,
                    }
                )
                final_content = result.text.strip() or "".join(accumulated_text).strip()
                auto_saved_mems: list[dict[str, Any]] = []
                if final_content and not result.cancelled:
                    cleaned_reply, extracted_tags = extract_and_strip_memory_tags(final_content)
                    if extracted_tags:
                        final_content = cleaned_reply
                        if self.db.get_setting("shared_memory_enabled", True):
                            for item in extracted_tags:
                                sm = self.db.add_memory(
                                    content=item["content"],
                                    scope=item["scope"],
                                    project_name=thread.project_name,
                                    category=item["category"],
                                    source_provider=prov,
                                    source_thread_id=thread_id,
                                    source_message_id=a_msg.id,
                                    auto_extracted=True,
                                )
                                if sm:
                                    auto_saved_mems.append(sm)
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
                final_meta = dict(handoff.to_meta() or {})
                final_meta["multi_send"] = True
                final_meta["duration_ms"] = max(0, completed_at_ms - turn_started_ms)
                final_meta["started_at_ms"] = turn_started_ms
                final_meta["completed_at_ms"] = completed_at_ms
                if auto_saved_mems:
                    final_meta["saved_memories"] = [
                        {"id": m["id"], "scope": m["scope"], "content": m["content"]}
                        for m in auto_saved_mems
                    ]

                cp_info_one: dict[str, Any] | None = None
                all_mod_one = list(result.modified_files or [])
                if thread.mode == "agent" and thread.project_path and before_snap_one is not None:
                    def _cp_one() -> tuple[list[str], dict[str, Any] | None]:
                        after_s = self.diff_service.snapshot_single_turn(thread.project_path)
                        fs_c = self.diff_service.diff_between_snapshots(before_snap_one, after_s)
                        comb = list(dict.fromkeys(all_mod_one + fs_c))
                        cp = self.checkpoint_service.save_turn_checkpoint(
                            thread_id=thread_id,
                            message_id=a_msg.id,
                            project_path=thread.project_path,
                            before_snap=before_snap_one,
                            after_snap=after_s,
                            modified_files=comb,
                        )
                        return comb, cp
                    all_mod_one, cp_info_one = await asyncio.to_thread(_cp_one)
                if cp_info_one:
                    final_meta["checkpoint"] = cp_info_one

                saved_msg = self.db.update_message(
                    message_id=a_msg.id,
                    content=final_content or "*(Boş yanıt)*",
                    tool_events=result.tool_events or accumulated_tools,
                    modified_files=all_mod_one,
                    handoff_meta=final_meta,
                    created_at=completed_at_ms,
                )
                sub["done"] = True
                refreshed = self.db.get_thread(thread_id)
                still_running = any(
                    not s.get("done")
                    for s in (self.active_runs.get(thread_id, {}).get("sub_runs") or {}).values()
                )
                await self.broadcast(
                    {
                        "type": "turn_completed",
                        "thread_id": thread_id,
                        "thread": refreshed.to_dict() if refreshed else None,
                        "message": saved_msg.to_dict() if saved_msg else None,
                        "error": result.error,
                        "cancelled": result.cancelled,
                        "multi_still_running": still_running,
                    }
                )
            except Exception as exc:
                sub["done"] = True
                outcomes.append({"provider": prov, "ok": False, "error": str(exc), "cancelled": False})
                partial_so_far = "".join(accumulated_text).strip()
                err_txt = (
                    f"{partial_so_far}\n\n---\n⚠️ **Beklenmeyen Sunucu Hatası:** {exc}"
                    if partial_so_far
                    else f"**Beklenmeyen Sunucu Hatası:** {exc}"
                )
                saved_msg = self.db.update_message(message_id=a_msg.id, content=err_txt)
                still_running = any(
                    not s.get("done")
                    for s in (self.active_runs.get(thread_id, {}).get("sub_runs") or {}).values()
                )
                await self.broadcast(
                    {
                        "type": "turn_completed",
                        "thread_id": thread_id,
                        "message": saved_msg.to_dict() if saved_msg else None,
                        "error": str(exc),
                        "cancelled": False,
                        "multi_still_running": still_running,
                    }
                )

        try:
            # Y8: In Agent mode with a real project folder, run multi-send sequentially so
            # providers never stomp on each other's disk writes and each gets a clean checkpoint!
            if thread.mode == "agent" and thread.project_path and len(tasks_spec) >= 2:
                for idx_s, s in enumerate(tasks_spec):
                    if self.active_runs.get(thread_id, {}).get("cancel_requested"):
                        # Mark all unstarted remaining providers as cancelled so DB has no blank messages!
                        for rem in tasks_spec[idx_s:]:
                            rem_msg = rem["assistant_msg"]
                            self.db.update_message(
                                message_id=rem_msg.id,
                                content="*(Yanıt kullanıcı tarafından durduruldu.)*",
                            )
                            rem_sub = (self.active_runs.get(thread_id, {}).get("sub_runs") or {}).get(rem_msg.id)
                            if rem_sub:
                                rem_sub["done"] = True
                            outcomes.append(
                                {"provider": rem["provider"], "ok": False, "error": None, "cancelled": True}
                            )
                        break
                    await _run_one(s)
            else:
                await asyncio.gather(*[_run_one(s) for s in tasks_spec])
        finally:
            # Clear native provider sessions after multi-send so whichever AI the user
            # continues with next automatically receives ALL other AIs' replies in context!
            any_cancelled = any(o.get("cancelled") for o in outcomes) or bool(
                self.active_runs.get(thread_id, {}).get("cancel_requested")
            )
            self.db.clear_all_provider_sessions(thread_id)
            self.active_runs.pop(thread_id, None)
            refreshed = self.db.get_thread(thread_id)
            await self.broadcast(
                {
                    "type": "multi_turn_finished",
                    "thread_id": thread_id,
                    "thread": refreshed.to_dict() if refreshed else None,
                    "cancelled": any_cancelled,
                }
            )
            if done_future and not done_future.done():
                all_cancelled = bool(outcomes) and all(o.get("cancelled") for o in outcomes)
                any_ok = any(o.get("ok") for o in outcomes)
                errors = [f"{o['provider']}: {o['error']}" for o in outcomes if o.get("error")]
                done_future.set_result(
                    {
                        "ok": any_ok and not errors and not any_cancelled,
                        "error": "; ".join(errors) if errors else None,
                        "cancelled": all_cancelled or any_cancelled,
                    }
                )
