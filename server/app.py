from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from aiohttp import WSMsgType, web

from server.db import HubDatabase
from server.handoff import (
    build_handoff_prompt,
    build_local_structured_summary,
    estimate_tokens,
    format_verbatim_messages,
)
from server.providers.base import BaseCLIAdapter
from server.providers.claude_adapter import ClaudeCLIAdapter
from server.providers.codex_adapter import CodexCLIAdapter
from server.providers.gemini_adapter import GeminiCLIAdapter
from server.services.archive_importer import import_web_archive_files
from server.services.attachment_service import (
    AttachmentService,
    build_attachment_prompt_block,
)
from server.services.autopilot_service import (
    LOAD_LEVELS,
    PROVIDER_LABELS,
    apply_cache_friendly_smoothing,
    build_cross_review_prompt,
    build_phase_execution_prompt,
    build_plan_summary,
    build_planner_prompt,
    escalate_model_and_effort,
    extract_json_block,
    format_summary_markdown,
    get_provider_5h_quota,
    pick_available_provider,
    pick_reviewer_provider,
    seconds_until_iso,
    select_model_and_effort,
)
from server.services.diff_service import WorkspaceDiffService
from server.services.history_scanner import ExternalHistoryScanner
from server.services.quota_service import QuotaService
from server.services.update_service import UpdateService
from server.services.voice_service import VoiceService
from server.types import VALID_MODES, VALID_PROVIDERS, VALID_STRATEGIES


class OrchestratorHub:
    def __init__(self, db: HubDatabase | None = None) -> None:
        self.db = db or HubDatabase()
        self.diff_service = WorkspaceDiffService()
        self.history_scanner = ExternalHistoryScanner()
        self.quota_service = QuotaService()
        self.attachment_service = AttachmentService()
        self.update_service = UpdateService()
        self.voice_service = VoiceService(model_size="small")
        self.ws_clients: set[web.WebSocketResponse] = set()
        self.active_runs: dict[str, dict[str, Any]] = {}  # thread_id -> run metadata
        self.active_autopilots: dict[str, dict[str, Any]] = {}  # plan_id -> runner control

        self.adapters: dict[str, BaseCLIAdapter] = {
            "gemini": GeminiCLIAdapter(
                get_custom_path=lambda: self.db.get_setting("bin_gemini")
            ),
            "claude": ClaudeCLIAdapter(
                get_custom_path=lambda: self.db.get_setting("bin_claude")
            ),
            "codex": CodexCLIAdapter(
                get_custom_path=lambda: self.db.get_setting("bin_codex")
            ),
        }
        self.pending_approvals: dict[str, asyncio.Future[str]] = {}

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self.ws_clients:
            return
        raw = json.dumps(payload, ensure_ascii=False)
        stale: list[web.WebSocketResponse] = []
        for ws in list(self.ws_clients):
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_str(raw)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.ws_clients.discard(ws)

    async def check_all_health(self) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            self.adapters["gemini"].check_health(),
            self.adapters["claude"].check_health(),
            self.adapters["codex"].check_health(),
        )
        out = []
        for r in results:
            d = r.to_dict()
            d["custom_path"] = self.db.get_setting(f"bin_{r.provider}", "")
            d["catalog"] = self.adapters[r.provider].get_model_catalog()
            out.append(d)
        return out

    def get_all_catalogs(self) -> dict[str, Any]:
        return {
            p: self.adapters[p].get_model_catalog()
            for p in VALID_PROVIDERS
        }

    def resolve_execution_cwd(self, mode: str, project_path: str | None) -> str:
        if mode == "agent" and project_path:
            p = Path(project_path)
            if p.is_dir():
                return str(p)
        return str(self.db.chat_sandbox_dir)

    async def compact_thread(
        self,
        thread_id: str,
        provider: str | None = None,
        use_ai: bool = True,
        focus_note: str | None = None,
    ) -> dict[str, Any]:
        """
        Gemini / Antigravity benzeri /compact işlemi:
        - Konuşma geçmişini yoğun, yapılandırılmış bir bağlam özetine sıkıştırır.
        - Eski şişmiş CLI oturumlarını (--resume) sıfırlar.
        - Sonraki mesajda sıfırdan temiz oturum + sadece sıkıştırılmış özet ile devam edilmesini sağlar.
        - Sohbete görsel bir sistem kartı (role='system') ekler.
        """
        if thread_id in self.active_runs:
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette aktif bir yanıt sürerken /compact çalıştırılamaz."},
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

        all_msgs = self.db.list_messages(thread_id)
        clean_msgs = [
            m
            for m in all_msgs
            if m.role in ("user", "assistant")
            and m.content.strip()
            and not m.content.strip().startswith("**Hata (")
        ]
        if not clean_msgs:
            return {
                "compacted": False,
                "error": "Sıkıştırılacak yeterli sohbet mesajı bulunmuyor.",
                "thread": thread.to_dict(),
            }

        prev_anchor = int(getattr(thread, "compacted_after_seq", 0) or 0)
        new_since_compact = [m for m in clean_msgs if m.seq > prev_anchor] if prev_anchor > 0 else clean_msgs
        if not new_since_compact:
            return {
                "compacted": False,
                "error": "Sohbet zaten son mesaja kadar sıkıştırılmış durumda.",
                "thread": thread.to_dict(),
            }

        before_tokens = sum(estimate_tokens(m.content) for m in new_since_compact)
        if prev_anchor > 0 and thread.rolling_summary:
            before_tokens += estimate_tokens(thread.rolling_summary)

        # Build recency-first source material (with 2-stage hierarchical compact for huge chats!)
        source_blocks: list[str] = []
        if prev_anchor > 0 and thread.rolling_summary:
            source_blocks.append(
                f"## Önceki Sıkıştırılmış Özet\n{thread.rolling_summary.strip()[:4500]}"
            )
        raw_transcript = format_verbatim_messages(new_since_compact)
        budget_left = max(12000, 21000 - sum(len(b) for b in source_blocks))

        local_fallback = (
            ((thread.rolling_summary or "").strip() + "\n\n" if prev_anchor > 0 and thread.rolling_summary else "")
            + build_local_structured_summary(new_since_compact[-40:])
        ).strip()

        final_summary = local_fallback
        engine_label = "Yerel Hızlı Sıkıştırma (0 Token)"

        # Prefer Gemini (or requested provider) for high-quality /compact summary
        chosen_provider = provider if provider in VALID_PROVIDERS else "gemini"
        if use_ai:
            adapter = self.adapters.get(chosen_provider)
            if not adapter or not adapter.resolve_binary():
                chosen_provider = thread.active_provider
                adapter = self.adapters.get(chosen_provider)
            if adapter and adapter.resolve_binary():
                fast_model = "gemini-4-hydrogen" if chosen_provider == "gemini" else None

                async def _noop(_ev: dict[str, Any]) -> None:
                    return None

                if len(raw_transcript) <= budget_left:
                    source_blocks.append(f"## Tüm Konuşma Mesajları\n{raw_transcript}")
                else:
                    # 2-STAGE HIERARCHICAL COMPACT for huge chats (preserves MUCH more detail!)
                    recent_budget = 14800
                    recent_msgs = []
                    recent_chars = 0
                    for m in reversed(new_since_compact):
                        chunk = format_verbatim_messages([m])
                        if recent_msgs and recent_chars + len(chunk) > recent_budget:
                            break
                        if not recent_msgs and len(chunk) > recent_budget:
                            recent_msgs.append(m)
                            recent_chars = recent_budget
                            break
                        recent_msgs.append(m)
                        recent_chars += len(chunk)
                    recent_msgs.reverse()
                    recent_count = len(recent_msgs)
                    older_msgs = (
                        new_since_compact[:-recent_count]
                        if recent_count < len(new_since_compact)
                        else []
                    )

                    # Stage 1: Deep AI synthesis of older + middle milestones
                    older_digest = ""
                    if older_msgs:
                        target_samples = min(len(older_msgs), 55)
                        step = len(older_msgs) / target_samples
                        sampled = [
                            older_msgs[min(len(older_msgs) - 1, int(i * step))]
                            for i in range(target_samples)
                        ]
                        sampled_text = build_local_structured_summary(sampled)
                        if len(sampled_text) > 19500:
                            sampled_text = sampled_text[:3000] + "\n...\n" + sampled_text[-16000:]
                        stage1_prompt = (
                            "SİSTEM GÖREVİ (1. AŞAMA — GEÇMİŞ ARŞİV ÖZETLEME; SOHBETE CEVAP VERME!):\n"
                            "Aşağıdaki eski/orta aşama sohbet kayıtlarından tüm önemli teknik kararları, "
                            "incelenen makaleleri/kaynakları, formülleri, sayısal parametreleri, devre/kod/dosya adlarını "
                            "ve elenen/seçilen alternatifleri kronolojik maddeler halinde yoğun ama kapsamlı (800-1400 kelime) özetle.\n"
                            "Kullanıcıya soru sorma, sadece teknik özet yaz.\n\n"
                            f"<eski_gecmis>\n{sampled_text}\n</eski_gecmis>\n\n"
                            "HATIRLATMA: Sadece teknik geçmiş özetini yaz, sohbete cevap verme."
                        )
                        try:
                            s1 = await adapter.run_turn(
                                run_id=f"compact-s1-{uuid.uuid4()}",
                                prompt=stage1_prompt,
                                cwd=str(self.db.chat_sandbox_dir),
                                mode="chat",
                                resume_session_id=None,
                                on_event=_noop,
                                model=fast_model,
                                reasoning_effort="medium" if chosen_provider == "gemini" else None,
                            )
                            if s1.text.strip():
                                older_digest = s1.text.strip()[:6500]
                        except Exception:
                            older_digest = sampled_text[-5500:]

                    if older_digest:
                        source_blocks.append(
                            f"## Önceki & Orta Aşamaların Detaylı Özeti (1. Aşama)\n{older_digest}"
                        )

                    recent_verbatim = format_verbatim_messages(recent_msgs)
                    if len(recent_verbatim) > recent_budget:
                        recent_verbatim = recent_verbatim[-recent_budget:]
                    source_blocks.append(
                        f"## EN GÜNCEL MESAJLAR (Son {recent_count} mesaj — EN YÜKSEK ÖNCELİK)\n{recent_verbatim}"
                    )

                source_text = "\n\n".join(source_blocks)
                focus_instruction = (
                    f"\n- Kullanıcının özel odak talimatı: {focus_note.strip()}"
                    if focus_note and focus_note.strip()
                    else ""
                )
                compact_prompt = (
                    "SİSTEM GÖREVİ (/compact GENİŞ TEKNİK DEVİR ÖZETİ — SOHBETE DEVAM ETME!):\n"
                    "Aşağıdaki <konusma_gecmisi> bir sohbetin arşividir. Kullanıcıya soru sorma, selam verme, sohbete cevap verme!\n"
                    "Yalnızca başka bir yapay zekanın bu sohbeti kaldığı yerden HİÇBİR KRİTİK TEKNİK AYRINTI KAYBETMEDEN "
                    "devralabilmesi için **GENİŞ, DERİN VE YAPILANDIRILMIŞ TEKNİK DEVİR ÖZETİ** yaz.\n"
                    "KURALLAR:\n"
                    "- Yüzeysel/kısa geçme! Önemli tüm sayısal değerleri, frekans/süre/bit/tolerans hesaplarını, "
                    "formülleri (LaTeX), devre topolojilerini, PDK/kütüphane/hücre/dosya adlarını, referans makaleleri, "
                    "neden X yerine Y seçildiğini ve son açık soruyu eksiksiz koru.\n"
                    "- EN GÜNCEL MESAJLAR bölümüne en yüksek ağırlığı ver; önceki aşamaları da 4. başlıkta bütünlüklü aktar.\n"
                    "- Hedef uzunluk: Uzun teknik sohbetlerde 1800-3500 token (doyurucu, eksiksiz, gereksiz tekrarsız).\n"
                    "- Yanıtı doğrudan şu 5 Markdown başlığıyla Türkçe yaz:\n"
                    "  ### 1) Güncel Aktif Konu & Hedef Spesifikasyonlar\n"
                    "  ### 2) Kesinleşen Mimari, Formüller & Teknik Parametreler\n"
                    "  ### 3) Tartışılan Alternatifler, Alınan Kararlar & Gerekçeleri\n"
                    "  ### 4) Önceki Aşamaların & Kaynakların Kronolojik Özeti\n"
                    "  ### 5) Tam Kaldığımız Yer, Açık Sorular & Sonraki Adım"
                    f"{focus_instruction}\n\n"
                    f"<konusma_gecmisi>\n{source_text}\n</konusma_gecmisi>\n\n"
                    "HATIRLATMA: Yukarıdaki sohbete cevap verme veya kullanıcıya soru sorma; YALNIZCA istenen 5 başlık altında "
                    "geniş, kapsamlı ve teknik açıdan eksiksiz devir özetini yaz."
                )

                try:
                    res = await adapter.run_turn(
                        run_id=f"compact-{uuid.uuid4()}",
                        prompt=compact_prompt,
                        cwd=str(self.db.chat_sandbox_dir),
                        mode="chat",
                        resume_session_id=None,
                        on_event=_noop,
                        model=fast_model,
                        reasoning_effort="medium" if chosen_provider == "gemini" else None,
                    )
                    if res.text.strip():
                        final_summary = res.text.strip()
                        prov_names = {"gemini": "Gemini", "claude": "Claude", "codex": "ChatGPT"}
                        engine_label = f"{prov_names.get(chosen_provider, chosen_provider)} (/compact)"
                except Exception:
                    # Fallback silently to local structured summary
                    pass

        after_tokens = estimate_tokens(final_summary)
        saved_pct = (
            max(0, min(99, round((1 - (after_tokens / before_tokens)) * 100)))
            if before_tokens > 0
            else 0
        )

        # Save compact summary, clear ALL old native CLI sessions, and append visible system divider
        compact_meta = {
            "type": "compact",
            "engine": engine_label,
            "compacted_messages": len(new_since_compact),
            "before_tokens": before_tokens,
            "after_tokens": after_tokens,
            "saved_pct": saved_pct,
            "focus_note": focus_note.strip() if focus_note and focus_note.strip() else None,
        }
        sys_msg = self.db.add_message(
            thread_id=thread_id,
            role="system",
            content=final_summary,
            provider=chosen_provider if use_ai else None,
            handoff_meta=compact_meta,
        )
        updated_thread = self.db.update_thread(
            thread_id,
            rolling_summary=final_summary,
            compacted_after_seq=sys_msg.seq,
        )
        self.db.clear_all_provider_sessions(thread_id)

        payload = {
            "compacted": True,
            "summary": final_summary,
            "meta": compact_meta,
            "system_message": sys_msg.to_dict(),
            "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
        }
        await self.broadcast({"type": "thread_compacted", **payload})
        return payload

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
    ) -> dict[str, Any]:
        if thread_id in self.active_runs:
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette zaten çalışan bir AI yanıtı var."},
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
        if thread_id in self.active_runs:
            self.active_runs[thread_id]["text_parts"] = accumulated_text
            self.active_runs[thread_id]["tool_events"] = accumulated_tools
            self.active_runs[thread_id]["text_len"] = 0

        async def _on_stream_event(ev: dict[str, Any]) -> None:
            etype = ev.get("type")
            if etype == "text_delta":
                delta = str(ev.get("delta") or "")
                if delta:
                    run_info = self.active_runs.get(thread_id)
                    offset = int(run_info.get("text_len", 0)) if run_info else sum(len(x) for x in accumulated_text)
                    accumulated_text.append(delta)
                    if run_info is not None:
                        run_info["text_len"] = offset + len(delta)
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
                run_info = self.active_runs.get(thread_id)
                if run_info is not None:
                    run_info["text_len"] = 0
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
                    accumulated_tools.append(tool)
                    await self.broadcast(
                        {
                            "type": "tool_event",
                            "thread_id": thread_id,
                            "message_id": assistant_message_id,
                            "provider": provider,
                            "tool": tool,
                        }
                    )

        async def _on_approval_request(req: dict[str, Any]) -> str:
            aid = str(req.get("id") or uuid.uuid4())
            req["id"] = aid
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[str] = loop.create_future()
            self.pending_approvals[aid] = fut
            await self.broadcast(
                {
                    "type": "approval_request",
                    "thread_id": thread_id,
                    "thread_title": thread.title,
                    "message_id": assistant_message_id,
                    "provider": provider,
                    "approval": req,
                }
            )
            try:
                return await asyncio.wait_for(fut, timeout=180.0)
            except Exception:
                return "decline"
            finally:
                self.pending_approvals.pop(aid, None)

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
                return b_snap, ws_changed, prompt_with_att, img_paths, ex_dirs, hoff

            before_snap, workspace_changed, user_content, image_paths, extra_dirs, handoff_used = (
                await asyncio.to_thread(_prepare_turn_context)
            )

            effective_prompt = handoff_used.final_prompt
            if thread.mode == "agent" and approval_policy == "ask":
                effective_prompt = (
                    "<onay_politikasi>\n"
                    "Kullanıcı 'Onay iste' modunu seçti. Dosyaları değiştirmeden, silmeden, "
                    "terminal komutu çalıştırmadan veya internete çıkmadan önce yapacağın işlemleri "
                    "madde madde planlayıp kullanıcıdan onay iste; onay almadan yazma işlemi yapma.\n"
                    "</onay_politikasi>\n\n"
                    + effective_prompt
                )

            result = await adapter.run_turn(
                run_id=run_id,
                prompt=effective_prompt,
                cwd=exec_cwd,
                mode=thread.mode,
                resume_session_id=handoff_used.used_resume_session_id,
                on_event=_on_stream_event,
                model=model,
                reasoning_effort=reasoning_effort,
                image_paths=image_paths,
                extra_dirs=extra_dirs,
                approval_policy=approval_policy,
                approval_callback=_on_approval_request,
            )

            # Automatic fallback if --resume session expired or belonged to another folder
            if (
                handoff_used.used_resume_session_id
                and result.exit_code != 0
                and not result.cancelled
                and not result.text.strip()
            ):
                self.db.clear_provider_session(thread_id, provider)
                accumulated_text.clear()
                accumulated_tools.clear()
                handoff_used = await asyncio.to_thread(
                    build_handoff_prompt,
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
                result = await adapter.run_turn(
                    run_id=run_id,
                    prompt=handoff_used.final_prompt,
                    cwd=exec_cwd,
                    mode=thread.mode,
                    resume_session_id=None,
                    on_event=_on_stream_event,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    image_paths=image_paths,
                    extra_dirs=extra_dirs,
                    approval_policy=approval_policy,
                    approval_callback=_on_approval_request,
                )

            def _compute_fs_changed() -> list[str]:
                if thread.mode == "agent" and thread.project_path:
                    after_s = self.diff_service.snapshot_single_turn(thread.project_path)
                    return self.diff_service.diff_between_snapshots(before_snap, after_s)
                return []

            fs_changed = await asyncio.to_thread(_compute_fs_changed)
            all_modified = list(dict.fromkeys(result.modified_files + fs_changed))

            final_content = result.text.strip() or "".join(accumulated_text).strip()
            if result.cancelled:
                final_content = (
                    (final_content + "\n\n*(Durduruldu)*").strip()
                    if final_content
                    else "*(Yanıt kullanıcı tarafından durduruldu.)*"
                )
            elif not final_content and result.error:
                final_content = f"**Hata ({adapter.label}):** {result.error}"

            completed_at_ms = int(time.time() * 1000)
            duration_ms = max(0, completed_at_ms - turn_started_ms)
            final_meta = dict(handoff_used.to_meta() or {})
            final_meta["duration_ms"] = duration_ms
            final_meta["started_at_ms"] = turn_started_ms
            final_meta["completed_at_ms"] = completed_at_ms

            saved_msg = self.db.update_message(
                message_id=assistant_message_id,
                content=final_content or "*(Boş yanıt)*",
                tool_events=result.tool_events or accumulated_tools,
                modified_files=all_modified,
                handoff_meta=final_meta,
                created_at=completed_at_ms,
            )

            # Save native session ID & sync sequence so next turns use native --resume (0 extra tokens!)
            if result.native_session_id and not result.error and not result.cancelled:
                self.db.upsert_provider_session(
                    thread_id=thread_id,
                    provider=provider,
                    native_session_id=result.native_session_id,
                    last_synced_seq=assistant_seq,
                )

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
            err_txt = f"**Beklenmeyen Sunucu Hatası:** {exc}"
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
            self.active_runs.pop(thread_id, None)

    def cancel_thread_run(self, thread_id: str) -> bool:
        info = self.active_runs.get(thread_id)
        if not info:
            return False
        if info.get("multi"):
            any_ok = False
            for sub in (info.get("sub_runs") or {}).values():
                ad = self.adapters.get(sub.get("provider", ""))
                if ad and sub.get("run_id"):
                    any_ok = ad.cancel_run(sub["run_id"]) or any_ok
            return any_ok
        adapter = self.adapters.get(info["provider"])
        if not adapter:
            return False
        return adapter.cancel_run(info["run_id"])

    def _resolve_model_and_effort(
        self,
        provider: str,
        requested_model: str | None = None,
        requested_effort: str | None = None,
    ) -> tuple[str | None, str | None]:
        catalog = self.adapters[provider].get_model_catalog()
        models = catalog.get("models", []) or []
        valid_ids = {m["id"] for m in models if isinstance(m, dict) and m.get("id")}
        chosen_model = (
            requested_model if requested_model in valid_ids else catalog.get("default_model")
        )
        m_entry = next((m for m in models if m.get("id") == chosen_model), None)
        allowed = m_entry.get("efforts", []) if m_entry else []
        if not allowed:
            chosen_effort = None
        elif requested_effort in allowed:
            chosen_effort = requested_effort
        else:
            chosen_effort = (
                m_entry.get("default_effort") if m_entry else catalog.get("default_effort")
            )
        return chosen_model, chosen_effort

    # ------------------------------------------------------------------
    # Multi-Send (Paralel Çoklu AI Gönderimi)
    # ------------------------------------------------------------------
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
    ) -> dict[str, Any]:
        thread = self.db.get_thread(thread_id)
        if not thread:
            raise web.HTTPNotFound(
                text=json.dumps({"error": "Sohbet bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )
        if thread_id in self.active_runs:
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette zaten devam eden bir AI yanıtı var."},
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
                }
            )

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

            run_box = self.active_runs.get(thread_id, {})
            sub = (run_box.get("sub_runs") or {}).get(a_msg.id, {})
            accumulated_text: list[str] = sub.get("text_parts", [])
            accumulated_tools: list[dict[str, Any]] = sub.get("tool_events", [])

            async def _on_ev(ev: dict[str, Any]) -> None:
                etype = ev.get("type")
                if etype == "text_delta":
                    delta = str(ev.get("delta") or "")
                    if delta:
                        offset = int(sub.get("text_len", 0))
                        accumulated_text.append(delta)
                        sub["text_len"] = offset + len(delta)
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
                        accumulated_tools.append(tool)
                        await self.broadcast(
                            {
                                "type": "tool_event",
                                "thread_id": thread_id,
                                "message_id": a_msg.id,
                                "provider": prov,
                                "tool": tool,
                            }
                        )

            async def _on_approval(req: dict[str, Any]) -> str:
                aid = str(req.get("id") or uuid.uuid4())
                req["id"] = aid
                loop = asyncio.get_running_loop()
                fut: asyncio.Future[str] = loop.create_future()
                self.pending_approvals[aid] = fut
                await self.broadcast(
                    {
                        "type": "approval_request",
                        "thread_id": thread_id,
                        "thread_title": thread.title,
                        "provider": prov,
                        "approval": req,
                    }
                )
                try:
                    return await asyncio.wait_for(fut, timeout=300.0)
                except Exception:
                    return "decline"
                finally:
                    self.pending_approvals.pop(aid, None)

            try:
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
                outcomes.append(
                    {
                        "provider": prov,
                        "ok": (result.exit_code == 0 and not result.error and not result.cancelled),
                        "error": result.error,
                        "cancelled": result.cancelled,
                    }
                )
                final_content = result.text.strip() or "".join(accumulated_text).strip()
                if result.cancelled:
                    final_content = (
                        (final_content + "\n\n*(Durduruldu)*").strip()
                        if final_content
                        else "*(Yanıt kullanıcı tarafından durduruldu.)*"
                    )
                elif not final_content and result.error:
                    final_content = f"**Hata ({adapter.label}):** {result.error}"

                completed_at_ms = int(time.time() * 1000)
                final_meta = dict(handoff.to_meta() or {})
                final_meta["multi_send"] = True
                final_meta["duration_ms"] = max(0, completed_at_ms - turn_started_ms)
                final_meta["started_at_ms"] = turn_started_ms
                final_meta["completed_at_ms"] = completed_at_ms

                saved_msg = self.db.update_message(
                    message_id=a_msg.id,
                    content=final_content or "*(Boş yanıt)*",
                    tool_events=result.tool_events or accumulated_tools,
                    modified_files=result.modified_files,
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
                err_txt = f"**Beklenmeyen Sunucu Hatası:** {exc}"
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
            await asyncio.gather(*[_run_one(s) for s in tasks_spec])
        finally:
            # Clear native provider sessions after multi-send so whichever AI the user
            # continues with next automatically receives ALL other AIs' replies in context!
            self.db.clear_all_provider_sessions(thread_id)
            self.active_runs.pop(thread_id, None)
            refreshed = self.db.get_thread(thread_id)
            await self.broadcast(
                {
                    "type": "multi_turn_finished",
                    "thread_id": thread_id,
                    "thread": refreshed.to_dict() if refreshed else None,
                }
            )
            if done_future and not done_future.done():
                all_cancelled = bool(outcomes) and all(o.get("cancelled") for o in outcomes)
                any_ok = any(o.get("ok") for o in outcomes)
                errors = [f"{o['provider']}: {o['error']}" for o in outcomes if o.get("error")]
                done_future.set_result(
                    {
                        "ok": any_ok and not errors,
                        "error": "; ".join(errors) if errors else None,
                        "cancelled": all_cancelled,
                    }
                )

    # ------------------------------------------------------------------
    # Scheduled Tasks Background Runner (Zamanlamalı Görevler)
    # ------------------------------------------------------------------
    async def run_scheduler_loop(self) -> None:
        while True:
            try:
                now_ms = int(time.time() * 1000)
                pending = self.db.list_scheduled_tasks(status="pending")
                for task in pending:
                    if task["scheduled_for"] <= now_ms:
                        tid = task["thread_id"]
                        if tid in self.active_runs:
                            continue
                        updated = self.db.update_scheduled_task(
                            task["id"],
                            status="running",
                            executed_at=now_ms,
                        )
                        if updated:
                            await self.broadcast(
                                {"type": "scheduled_task_updated", "task": updated}
                            )
                        asyncio.create_task(self._fire_scheduled_task(task))
            except asyncio.CancelledError:
                return
            except Exception:
                pass
            await asyncio.sleep(4.0)

    async def _fire_scheduled_task(self, task: dict[str, Any]) -> None:
        tid = task["thread_id"]
        loop = asyncio.get_running_loop()
        done_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        try:
            multi_provs = task.get("multi_providers") or []
            if len(multi_provs) >= 2:
                await self.execute_multi_turn(
                    thread_id=tid,
                    user_content=task["content"],
                    providers=multi_provs,
                    models=task.get("multi_models") or {},
                    efforts=task.get("multi_efforts") or {},
                    mode=task.get("mode"),
                    project_path=task.get("project_path"),
                    handoff_strategy=task.get("handoff_strategy"),
                    attachment_ids=task.get("attachment_ids") or [],
                    approval_policy=task.get("approval_policy"),
                    done_future=done_fut,
                )
            else:
                await self.execute_turn(
                    thread_id=tid,
                    user_content=task["content"],
                    provider=task["provider"],
                    mode=task.get("mode"),
                    project_path=task.get("project_path"),
                    handoff_strategy=task.get("handoff_strategy"),
                    model=task.get("model"),
                    reasoning_effort=task.get("reasoning_effort"),
                    attachment_ids=task.get("attachment_ids") or [],
                    approval_policy=task.get("approval_policy"),
                    done_future=done_fut,
                )

            # Wait for the ACTUAL AI turn to finish instead of marking completed immediately!
            turn_res = await done_fut
            if turn_res.get("cancelled"):
                final_task = self.db.update_scheduled_task(
                    task["id"], status="cancelled", error="Kullanıcı tarafından durduruldu."
                )
            elif turn_res.get("ok"):
                final_task = self.db.update_scheduled_task(
                    task["id"], status="completed", error=None
                )
            else:
                final_task = self.db.update_scheduled_task(
                    task["id"],
                    status="failed",
                    error=str(turn_res.get("error") or "AI yanıtı başarısız oldu."),
                )
            if final_task:
                await self.broadcast({"type": "scheduled_task_updated", "task": final_task})
        except Exception as exc:
            failed = self.db.update_scheduled_task(
                task["id"], status="failed", error=str(exc)
            )
            if failed:
                await self.broadcast({"type": "scheduled_task_updated", "task": failed})

    # ------------------------------------------------------------------
    # Autopilot Engine (Planla ve Faz Faz Yürüt)
    # ------------------------------------------------------------------
    async def _get_installed_providers(self) -> set[str]:
        installed: set[str] = set()
        for pid, adapter in self.adapters.items():
            try:
                if adapter.resolve_binary():
                    installed.add(pid)
            except Exception:
                pass
        return installed

    def _normalize_phases_from_ai(
        self,
        raw_phases: list[dict[str, Any]],
        primary_provider: str,
        provider_order: list[str],
        quotas_payload: dict[str, Any],
        quota_threshold: int,
        installed: set[str],
        enable_cross_review: bool,
    ) -> list[dict[str, Any]]:
        catalogs = self.get_all_catalogs()
        phases: list[dict[str, Any]] = []
        for idx, rp in enumerate(raw_phases[:6], start=1):
            if not isinstance(rp, dict):
                continue
            title = str(rp.get("title") or f"Faz {idx}").strip()
            load = str(rp.get("load") or "medium").lower().strip()
            if load not in LOAD_LEVELS:
                load = "medium"
            desc = str(rp.get("description") or "").strip()
            delivs_raw = rp.get("deliverables") or []
            if isinstance(delivs_raw, str):
                delivs = [delivs_raw.strip()] if delivs_raw.strip() else []
            else:
                delivs = [str(d).strip() for d in delivs_raw if str(d).strip()]
            criteria = str(rp.get("acceptance_criteria") or "").strip()
            model_id, effort = select_model_and_effort(
                primary_provider, load, catalogs[primary_provider], is_review=False
            )
            phases.append(
                {
                    "id": str(uuid.uuid4())[:8],
                    "index": idx,
                    "title": title,
                    "load": load,
                    "description": desc,
                    "deliverables": delivs,
                    "acceptance_criteria": criteria,
                    "provider": primary_provider,
                    "model": model_id,
                    "reasoning_effort": effort,
                    "is_review": False,
                    "is_rework": False,
                    "status": "pending",
                    "duration_sec": None,
                    "quota_before_pct": None,
                    "quota_after_pct": None,
                    "quota_used_pct": None,
                    "assistant_message_id": None,
                    "result_excerpt": "",
                    "escalated": False,
                }
            )

        if not phases:
            model_id, effort = select_model_and_effort(
                primary_provider, "heavy", catalogs[primary_provider], is_review=False
            )
            phases = [
                {
                    "id": str(uuid.uuid4())[:8],
                    "index": 1,
                    "title": "Analiz ve Uygulama",
                    "load": "heavy",
                    "description": "Ana hedefi analiz et, gerekli işlemleri/kodları eksiksiz uygula ve çıktıları kaydet.",
                    "deliverables": ["Ana hedefe ait tüm doğrulanmış çıktılar"],
                    "acceptance_criteria": "Tüm çıktılar eksiksiz ve doğrulanmış olmalı.",
                    "provider": primary_provider,
                    "model": model_id,
                    "reasoning_effort": effort,
                    "is_review": False,
                    "is_rework": False,
                    "status": "pending",
                    "duration_sec": None,
                    "quota_before_pct": None,
                    "quota_after_pct": None,
                    "quota_used_pct": None,
                    "assistant_message_id": None,
                    "result_excerpt": "",
                    "escalated": False,
                }
            ]

        phases = apply_cache_friendly_smoothing(phases, catalogs)

        if enable_cross_review:
            exec_provs = {p["provider"] for p in phases}
            rev_prov, is_diff = pick_reviewer_provider(
                provider_order, exec_provs, quotas_payload, quota_threshold, installed
            )
            if not rev_prov:
                rev_prov = primary_provider
            rev_model, rev_effort = select_model_and_effort(
                rev_prov, "heavy", catalogs[rev_prov], is_review=True
            )
            diff_note = (
                "Farklı yapay zeka ile bağımsız son denetim"
                if is_diff
                else "Mevcut en güçlü model ile son denetim"
            )
            phases.append(
                {
                    "id": str(uuid.uuid4())[:8],
                    "index": len(phases) + 1,
                    "title": "Çapraz AI Son Kontrol & Denetim",
                    "load": "heavy",
                    "description": f"{diff_note}: Önceki tüm fazların çıktılarını, eksiklerini ve doğruluğunu denetle; eksik varsa ilgili faza düzeltme görevi ver.",
                    "deliverables": [
                        "Tüm faz çıktılarının denetim raporu",
                        "PASS veya NEEDS_FIX yapısal kararı",
                    ],
                    "acceptance_criteria": "Ana hedefteki hiçbir çıktı/ekran görüntüsü/bölüm eksik kalmamış olmalı.",
                    "provider": rev_prov,
                    "model": rev_model,
                    "reasoning_effort": rev_effort,
                    "is_review": True,
                    "is_rework": False,
                    "status": "pending",
                    "duration_sec": None,
                    "quota_before_pct": None,
                    "quota_after_pct": None,
                    "quota_used_pct": None,
                    "assistant_message_id": None,
                    "result_excerpt": "",
                    "escalated": False,
                }
            )

        return phases

    async def generate_autopilot_plan(
        self,
        thread_id: str,
        goal: str,
        provider_order: list[str] | None = None,
        quota_threshold: int = 10,
        quota_policy: str = "handoff",
        enable_cross_review: bool = True,
        approval_policy: str = "auto",
        revision_note: str | None = None,
        existing_plan_id: str | None = None,
        planner_provider: str | None = None,
        planner_model: str | None = None,
        planner_effort: str | None = None,
        attachment_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        thread = self.db.get_thread(thread_id)
        if not thread:
            raise web.HTTPNotFound(
                text=json.dumps({"error": "Sohbet bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )

        clean_order = [p for p in (provider_order or ["codex", "gemini", "claude"]) if p in VALID_PROVIDERS]
        if not clean_order:
            clean_order = ["codex", "gemini", "claude"]

        installed = await self._get_installed_providers()
        quotas = await self.quota_service.get_all_quotas(force=False)
        primary = pick_available_provider(clean_order, quotas, quota_threshold, installed)
        if not primary:
            # Fallback to first installed provider even if quota is low (user can still review plan)
            primary = next((p for p in clean_order if p in installed), None)
        if not primary:
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "Kurulu bir AI sağlayıcısı bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )

        prev_phases = None
        existing_attachments: list[dict[str, Any]] = []
        if existing_plan_id:
            old_p = self.db.get_autopilot_plan(existing_plan_id)
            if old_p:
                prev_phases = old_p.get("phases")
                existing_attachments = old_p.get("attachments") or []

        if attachment_ids:
            attachments = self.attachment_service.get_attachments(attachment_ids)
        else:
            attachments = existing_attachments

        att_block = ""
        image_paths: list[str] = []
        extra_dirs: list[str] = []
        if attachments:
            att_block, image_paths, extra_dirs = await asyncio.to_thread(
                build_attachment_prompt_block, attachments
            )

        planner_prompt = build_planner_prompt(
            goal=goal,
            mode=thread.mode,
            project_path=thread.project_path,
            revision_note=revision_note,
            previous_phases=prev_phases,
            attachments_block=att_block or None,
        )
        catalogs = self.get_all_catalogs()
        eff_planner_prov = (
            planner_provider
            if (planner_provider in VALID_PROVIDERS and planner_provider in installed)
            else primary
        )
        default_plan_model, default_plan_effort = select_model_and_effort(
            eff_planner_prov, "medium", catalogs[eff_planner_prov], is_review=False
        )
        valid_planner_models = {m["id"] for m in catalogs[eff_planner_prov].get("models") or []}
        plan_model = planner_model if planner_model in valid_planner_models else default_plan_model
        pm_obj = next(
            (m for m in catalogs[eff_planner_prov].get("models") or [] if m["id"] == plan_model),
            None,
        )
        allowed_pe = pm_obj.get("efforts") or [] if pm_obj else []
        if not allowed_pe:
            plan_effort = None
        elif planner_effort in allowed_pe:
            plan_effort = planner_effort
        else:
            plan_effort = default_plan_effort

        async def _noop(_ev: dict[str, Any]) -> None:
            return None

        raw_phases: list[dict[str, Any]] = []
        eff_lbl = f" • {plan_effort}" if plan_effort else ""
        att_lbl = f" ({len(attachments)} ekli dosya incelendi)" if attachments else ""
        status_note = f"Plan {PROVIDER_LABELS.get(eff_planner_prov, eff_planner_prov)} ({plan_model}{eff_lbl}) tarafından hazırlandı{att_lbl}. Onayınızı bekliyor."
        plan_cwd = self.resolve_execution_cwd(thread.mode, thread.project_path)
        try:
            res = await self.adapters[eff_planner_prov].run_turn(
                run_id=f"plan-{uuid.uuid4()}",
                prompt=planner_prompt,
                cwd=plan_cwd,
                mode=thread.mode,
                resume_session_id=None,
                on_event=_noop,
                model=plan_model,
                reasoning_effort=plan_effort,
                image_paths=image_paths or None,
                extra_dirs=extra_dirs or None,
            )
            parsed = extract_json_block(res.text or "")
            if parsed and isinstance(parsed.get("phases"), list) and parsed["phases"]:
                raw_phases = parsed["phases"]
        except Exception as exc:
            status_note = f"Planlayıcı taslak şablonla oluşturuldu ({exc}). Adımları düzenleyebilirsiniz."

        phases = self._normalize_phases_from_ai(
            raw_phases=raw_phases,
            primary_provider=primary,
            provider_order=clean_order,
            quotas_payload=quotas,
            quota_threshold=quota_threshold,
            installed=installed,
            enable_cross_review=enable_cross_review,
        )

        if existing_plan_id:
            plan = self.db.update_autopilot_plan(
                existing_plan_id,
                goal=goal,
                provider_order=clean_order,
                quota_threshold=quota_threshold,
                quota_policy=quota_policy,
                enable_cross_review=enable_cross_review,
                approval_policy=approval_policy,
                phases=phases,
                current_phase_idx=0,
                status="awaiting_approval",
                status_note=status_note,
                wait_until_iso=None,
                attachments=attachments,
            )
        else:
            plan = self.db.create_autopilot_plan(
                thread_id=thread_id,
                goal=goal,
                provider_order=clean_order,
                phases=phases,
                quota_threshold=quota_threshold,
                quota_policy=quota_policy,
                enable_cross_review=enable_cross_review,
                approval_policy=approval_policy,
                status="awaiting_approval",
                status_note=status_note,
                attachments=attachments,
            )
        assert plan is not None
        await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
        return plan

    async def start_autopilot_plan(self, plan_id: str) -> dict[str, Any]:
        plan = self.db.get_autopilot_plan(plan_id)
        if not plan:
            raise web.HTTPNotFound(
                text=json.dumps({"error": "Plan bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )
        if plan_id in self.active_autopilots:
            return plan

        ctrl = {"paused": False, "cancelled": False, "skip_requested": False}
        self.active_autopilots[plan_id] = ctrl
        updated = self.db.update_autopilot_plan(
            plan_id,
            status="running",
            status_note="Otopilot yürütme başladı...",
            wait_until_iso=None,
        )
        assert updated is not None
        await self.broadcast({"type": "autopilot_plan_updated", "plan": updated})
        asyncio.create_task(self._run_autopilot_loop(plan_id, ctrl))
        return updated

    async def pause_autopilot_plan(self, plan_id: str) -> dict[str, Any] | None:
        plan = self.db.get_autopilot_plan(plan_id)
        if not plan:
            return None
        ctrl = self.active_autopilots.get(plan_id)
        if ctrl:
            ctrl["paused"] = True
        updated = self.db.update_autopilot_plan(
            plan_id,
            status="paused",
            status_note="Kullanıcı tarafından duraklatıldı. İstediğiniz zaman kaldığı yerden devam edebilirsiniz.",
            wait_until_iso=None,
        )
        if updated:
            await self.broadcast({"type": "autopilot_plan_updated", "plan": updated})
        return updated

    async def skip_autopilot_phase(self, plan_id: str) -> dict[str, Any] | None:
        plan = self.db.get_autopilot_plan(plan_id)
        if not plan:
            return None
        ctrl = self.active_autopilots.get(plan_id)
        if ctrl:
            ctrl["skip_requested"] = True
            self.cancel_thread_run(plan["thread_id"])
            return plan
        # If paused/idle, mark next pending phase skipped directly
        phases = plan.get("phases") or []
        for p in phases:
            if p.get("status") in ("pending", "failed", "running"):
                p["status"] = "skipped"
                break
        updated = self.db.update_autopilot_plan(
            plan_id,
            phases=phases,
            status_note="Faz atlandı.",
        )
        if updated:
            await self.broadcast({"type": "autopilot_plan_updated", "plan": updated})
        return updated

    async def cancel_autopilot_plan(self, plan_id: str) -> dict[str, Any] | None:
        plan = self.db.get_autopilot_plan(plan_id)
        if not plan:
            return None
        ctrl = self.active_autopilots.get(plan_id)
        if ctrl:
            ctrl["cancelled"] = True
        self.cancel_thread_run(plan["thread_id"])
        updated = self.db.update_autopilot_plan(
            plan_id,
            status="cancelled",
            status_note="Otopilot planı iptal edildi.",
            wait_until_iso=None,
        )
        if updated:
            await self.broadcast({"type": "autopilot_plan_updated", "plan": updated})
        return updated

    async def _run_autopilot_loop(self, plan_id: str, ctrl: dict[str, Any]) -> None:
        try:
            catalogs = self.get_all_catalogs()
            installed = await self._get_installed_providers()

            while True:
                if ctrl.get("cancelled"):
                    return
                if ctrl.get("paused"):
                    plan = self.db.update_autopilot_plan(
                        plan_id,
                        status="paused",
                        status_note="Duraklatıldı — Devam Et ile kaldığı fazdan sürdürebilirsiniz.",
                    )
                    if plan:
                        await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                    return

                plan = self.db.get_autopilot_plan(plan_id)
                if not plan:
                    return
                phases: list[dict[str, Any]] = plan.get("phases") or []
                next_idx = next(
                    (i for i, p in enumerate(phases) if p.get("status") in ("pending", "running")),
                    None,
                )
                if next_idx is None:
                    # All phases completed or skipped!
                    summary = build_plan_summary(plan)
                    plan = self.db.update_autopilot_plan(
                        plan_id,
                        status="completed",
                        status_note="Tüm fazlar başarıyla tamamlandı!",
                        summary=summary,
                        wait_until_iso=None,
                    )
                    assert plan is not None
                    md_summary = format_summary_markdown(plan, summary)
                    sys_msg = self.db.add_message(
                        thread_id=plan["thread_id"],
                        role="system",
                        content=md_summary,
                        provider=None,
                        handoff_meta={"type": "autopilot_summary", "plan_id": plan_id, "summary": summary},
                    )
                    await self.broadcast(
                        {
                            "type": "autopilot_completed",
                            "plan": plan,
                            "summary": summary,
                            "system_message": sys_msg.to_dict(),
                        }
                    )
                    return

                phase = phases[next_idx]
                ctrl["skip_requested"] = False
                provider = str(phase.get("provider") or plan["provider_order"][0])
                threshold = int(plan.get("quota_threshold", 10))
                quota_policy = str(plan.get("quota_policy") or "handoff")

                # 1) %10 Quota Gate before starting phase
                plan = self.db.update_autopilot_plan(
                    plan_id,
                    status="running",
                    current_phase_idx=next_idx,
                    status_note=f"📊 Faz {phase['index']}/{len(phases)} için {PROVIDER_LABELS.get(provider, provider)} kotası kontrol ediliyor...",
                ) or plan
                await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})

                try:
                    quotas = await asyncio.wait_for(
                        self.quota_service.get_all_quotas(force=True),
                        timeout=12.0,
                    )
                except Exception:
                    quotas = await self.quota_service.get_all_quotas(force=False)
                rem_pct, reset_at = get_provider_5h_quota(quotas, provider)

                if rem_pct is not None and rem_pct <= threshold:
                    switched = False
                    if quota_policy == "handoff":
                        # If review phase, still try to stay different from executor if possible
                        excl = {provider}
                        alt = pick_available_provider(
                            plan["provider_order"], quotas, threshold, installed, exclude=excl
                        )
                        if alt:
                            alt_model, alt_effort = select_model_and_effort(
                                alt,
                                phase.get("load", "medium"),
                                catalogs[alt],
                                is_review=bool(phase.get("is_review")),
                            )
                            old_lbl = PROVIDER_LABELS.get(provider, provider)
                            new_lbl = PROVIDER_LABELS.get(alt, alt)
                            phase["provider"] = alt
                            phase["model"] = alt_model
                            phase["reasoning_effort"] = alt_effort
                            provider = alt
                            rem_pct, reset_at = get_provider_5h_quota(quotas, provider)
                            switched = True
                            plan = self.db.update_autopilot_plan(
                                plan_id,
                                phases=phases,
                                status_note=f"⚡ {old_lbl} kotası %{threshold} sınırına indi → otomatik {new_lbl} ({alt_model}) devraldı.",
                            ) or plan
                            await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})

                    if not switched:
                        wait_secs = seconds_until_iso(reset_at, default_wait=300)
                        plan = self.db.update_autopilot_plan(
                            plan_id,
                            status="waiting_quota",
                            wait_until_iso=reset_at,
                            status_note=f"⏳ {PROVIDER_LABELS.get(provider, provider)} kotası %{rem_pct} (≤%{threshold}). Yenilenmesi bekleniyor...",
                        ) or plan
                        await self.broadcast({"type": "autopilot_waiting_quota", "plan": plan})

                        slept = 0
                        while slept < wait_secs:
                            if ctrl.get("cancelled") or ctrl.get("paused"):
                                break
                            await asyncio.sleep(min(15, wait_secs - slept))
                            slept += 15
                            q_check = await self.quota_service.get_all_quotas(force=True)
                            r_now, _ = get_provider_5h_quota(q_check, provider)
                            if r_now is not None and r_now > threshold:
                                break
                        continue

                # 2) Mark phase running & capture quota_before_pct
                phase["status"] = "running"
                phase["quota_before_pct"] = rem_pct
                t_start = time.time()
                eff_tag = f" • {phase.get('reasoning_effort')}" if phase.get("reasoning_effort") else ""
                plan = self.db.update_autopilot_plan(
                    plan_id,
                    status="running",
                    current_phase_idx=next_idx,
                    phases=phases,
                    wait_until_iso=None,
                    status_note=f"🧠 Faz {phase['index']}/{len(phases)} çalışıyor: {phase['title']} — {PROVIDER_LABELS.get(provider, provider)} ({phase.get('model','')}{eff_tag}) düşünüyor...",
                ) or plan
                await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})

                completed_phases = [p for p in phases[:next_idx] if p.get("status") == "completed"]
                if phase.get("is_review"):
                    prompt_text = build_cross_review_prompt(plan, completed_phases)
                else:
                    prompt_text = build_phase_execution_prompt(
                        plan,
                        phase,
                        completed_phases,
                        is_rework=bool(phase.get("is_rework")),
                    )

                # Wait if another manual turn is somehow active
                while plan["thread_id"] in self.active_runs and not ctrl.get("cancelled"):
                    await asyncio.sleep(0.5)

                loop = asyncio.get_running_loop()
                done_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
                phase_att_ids: list[str] | None = None
                if next_idx == 0 and plan.get("attachments"):
                    phase_att_ids = [
                        str(a["id"])
                        for a in plan["attachments"]
                        if isinstance(a, dict) and a.get("id")
                    ] or None
                try:
                    await self.execute_turn(
                        thread_id=plan["thread_id"],
                        user_content=prompt_text,
                        provider=provider,
                        model=phase.get("model"),
                        reasoning_effort=phase.get("reasoning_effort"),
                        attachment_ids=phase_att_ids,
                        approval_policy=plan.get("approval_policy", "auto"),
                        done_future=done_fut,
                    )
                    turn_res = await done_fut
                except Exception as exc:
                    turn_res = {"ok": False, "exit_code": 1, "text": "", "error": str(exc), "cancelled": False}

                elapsed = round(time.time() - t_start, 1)

                # Capture quota_after_pct & delta
                try:
                    quotas_after = await asyncio.wait_for(
                        self.quota_service.get_all_quotas(force=True),
                        timeout=12.0,
                    )
                except Exception:
                    quotas_after = await self.quota_service.get_all_quotas(force=False)
                after_pct, _ = get_provider_5h_quota(quotas_after, provider)
                used_pct = (
                    max(0, int(rem_pct) - int(after_pct))
                    if (rem_pct is not None and after_pct is not None)
                    else None
                )
                phase["duration_sec"] = elapsed
                phase["quota_after_pct"] = after_pct
                phase["quota_used_pct"] = used_pct
                phase["assistant_message_id"] = turn_res.get("assistant_message_id")
                phase["result_excerpt"] = str(turn_res.get("text") or "")[:1500]

                if ctrl.get("cancelled"):
                    return
                if ctrl.get("skip_requested"):
                    phase["status"] = "skipped"
                    plan = self.db.update_autopilot_plan(
                        plan_id, phases=phases, status_note=f"Faz {phase['index']} atlandı."
                    ) or plan
                    await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                    continue

                # 3) Handle failure with Auto-Escalation (1 automatic retry)
                if not turn_res.get("ok"):
                    if not phase.get("escalated"):
                        new_m, new_e, changed = escalate_model_and_effort(
                            provider,
                            str(phase.get("model") or ""),
                            phase.get("reasoning_effort"),
                            catalogs[provider],
                        )
                        phase["escalated"] = True
                        if changed:
                            phase["model"] = new_m
                            phase["reasoning_effort"] = new_e
                            phase["status"] = "pending"
                            note = f"⚠️ Faz {phase['index']} hata verdi → otomatik seviye yükseltildi ({new_m} • {new_e or 'varsayılan'}) ve tekrar deneniyor..."
                        else:
                            alt = pick_available_provider(
                                plan["provider_order"], quotas_after, threshold, installed, exclude={provider}
                            )
                            if alt:
                                alt_m, alt_e = select_model_and_effort(
                                    alt, "heavy", catalogs[alt], is_review=bool(phase.get("is_review"))
                                )
                                phase["provider"] = alt
                                phase["model"] = alt_m
                                phase["reasoning_effort"] = alt_e
                                phase["status"] = "pending"
                                note = f"⚠️ Faz {phase['index']} hata verdi → sıradaki AI'a ({PROVIDER_LABELS.get(alt, alt)}) yükseltilip tekrar deneniyor..."
                            else:
                                phase["status"] = "failed"
                                plan = self.db.update_autopilot_plan(
                                    plan_id,
                                    status="paused",
                                    phases=phases,
                                    status_note=f"❌ Faz {phase['index']} başarısız oldu: {turn_res.get('error') or 'Bilinmeyen hata'}. İnceleyip Devam Et veya Atla diyebilirsiniz.",
                                ) or plan
                                await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                                return
                        plan = self.db.update_autopilot_plan(
                            plan_id, phases=phases, status_note=note
                        ) or plan
                        await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                        continue
                    else:
                        phase["status"] = "failed"
                        plan = self.db.update_autopilot_plan(
                            plan_id,
                            status="paused",
                            phases=phases,
                            status_note=f"❌ Faz {phase['index']} yükseltilmiş denemede de başarısız oldu: {turn_res.get('error') or 'Hata'}.",
                        ) or plan
                        await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                        return

                # 4) Mark phase completed
                phase["status"] = "completed"

                # 5) Cross-AI Review Verdict & Automatic Rework Loop (4-state: PASS / NEEDS_FIX / UNVERIFIED / FAILED)
                if phase.get("is_review"):
                    from server.services.autopilot_service import parse_review_verdict

                    verdict, verdict_obj = parse_review_verdict(str(turn_res.get("text") or ""))
                    rework_count = int(plan.get("rework_count") or 0)
                    phase["review_verdict"] = verdict
                    missing_list = (verdict_obj or {}).get("missing_items") or []
                    if isinstance(missing_list, list) and missing_list:
                        phase["missing_items"] = [str(m) for m in missing_list]

                    if verdict == "NEEDS_FIX" and rework_count < 2:
                        target_num = (verdict_obj or {}).get("target_phase_index")
                        missing = missing_list
                        fix_instr = str((verdict_obj or {}).get("fix_instructions") or "").strip()

                        # Find original phase that needs fixing
                        non_rev = [p for p in phases if not p.get("is_review") and not p.get("is_rework")]
                        target_phase = next(
                            (p for p in non_rev if p.get("index") == target_num),
                            non_rev[-1] if non_rev else None,
                        )
                        orig_prov = str(target_phase["provider"]) if target_phase else plan["provider_order"][0]
                        orig_model = (
                            str(target_phase.get("model") or "")
                            if target_phase
                            else select_model_and_effort(orig_prov, "heavy", catalogs[orig_prov])[0]
                        )
                        orig_effort = (
                            target_phase.get("reasoning_effort")
                            if target_phase
                            else select_model_and_effort(orig_prov, "heavy", catalogs[orig_prov])[1]
                        )

                        # Check if original provider still has quota > threshold
                        orig_rem, _ = get_provider_5h_quota(quotas_after, orig_prov)
                        if orig_rem is not None and orig_rem <= threshold:
                            alt_fix = pick_available_provider(
                                plan["provider_order"], quotas_after, threshold, installed, exclude={orig_prov}
                            )
                            if alt_fix:
                                orig_prov = alt_fix
                                orig_model, orig_effort = select_model_and_effort(
                                    alt_fix, "heavy", catalogs[alt_fix]
                                )

                        rework_phase = {
                            "id": str(uuid.uuid4())[:8],
                            "index": len(phases),  # will be re-indexed below
                            "title": f"Düzeltme (Faz {target_phase['index'] if target_phase else '?'} Eksikleri)",
                            "load": "heavy",
                            "description": fix_instr or "Denetçi AI tarafından belirtilen eksikleri tamamla.",
                            "deliverables": [str(m) for m in missing] if isinstance(missing, list) else [],
                            "acceptance_criteria": "Denetçi AI'ın belirttiği tüm eksikler eksiksiz giderilmiş olmalı.",
                            "provider": orig_prov,
                            "model": orig_model,
                            "reasoning_effort": orig_effort,
                            "is_review": False,
                            "is_rework": True,
                            "status": "pending",
                            "duration_sec": None,
                            "quota_before_pct": None,
                            "quota_after_pct": None,
                            "quota_used_pct": None,
                            "assistant_message_id": None,
                            "result_excerpt": "",
                            "escalated": False,
                        }

                        # Reset review phase to pending and insert rework right before it
                        phase["status"] = "pending"
                        phases.insert(next_idx, rework_phase)
                        for idx_i, p_item in enumerate(phases, start=1):
                            p_item["index"] = idx_i

                        plan = self.db.update_autopilot_plan(
                            plan_id,
                            phases=phases,
                            rework_count=rework_count + 1,
                            status_note=f"🔍 Kontrolcü eksik tespit etti → {PROVIDER_LABELS.get(orig_prov, orig_prov)} ({orig_model}) düzeltme yapıyor...",
                        ) or plan
                        await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                        continue

                    if verdict in ("UNVERIFIED", "FAILED", "NEEDS_FIX"):
                        # Never silently treat unverified, failed, or unresolved NEEDS_FIX as a clean PASS!
                        phase["status"] = "failed"
                        if verdict == "UNVERIFIED":
                            warn_note = (
                                "⚠️ Son kontrolcü geçerli bir PASS/NEEDS_FIX karar JSON'u döndürmedi (UNVERIFIED). "
                                "Çıktıları inceleyip dilerseniz fazı tekrar çalıştırabilir veya atlayabilirsiniz."
                            )
                        elif verdict == "NEEDS_FIX":
                            rem_items = ", ".join(str(x) for x in missing_list[:4]) if missing_list else "Denetim raporuna bakın"
                            warn_note = (
                                f"⚠️ 2 düzeltme turu sonrası denetçi hâlâ eksik bildirdi (NEEDS_FIX): {rem_items}. "
                                "İnceleyip elle müdahale edebilir veya Devam Et diyebilirsiniz."
                            )
                        else:
                            fail_sum = str((verdict_obj or {}).get("summary") or "Denetim başarısız (FAILED).")
                            warn_note = f"❌ Son denetim başarısız (FAILED): {fail_sum}"

                        plan = self.db.update_autopilot_plan(
                            plan_id,
                            status="paused",
                            phases=phases,
                            status_note=warn_note,
                        ) or plan
                        await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                        return

                plan = self.db.update_autopilot_plan(
                    plan_id,
                    phases=phases,
                    status_note=f"✅ Faz {phase['index']} tamamlandı ({elapsed} sn"
                    + (f", -%{used_pct} kota" if used_pct is not None else "")
                    + ").",
                ) or plan
                await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})

        except Exception as exc:
            err_plan = self.db.update_autopilot_plan(
                plan_id,
                status="paused",
                status_note=f"❌ Otopilot çalışma hatası: {exc}. İnceleyip tekrar başlatabilirsiniz.",
            )
            if err_plan:
                await self.broadcast({"type": "autopilot_plan_updated", "plan": err_plan})
        finally:
            self.active_autopilots.pop(plan_id, None)


HUB_KEY = web.AppKey("hub", OrchestratorHub)
SCHEDULER_KEY = web.AppKey("scheduler_task", asyncio.Task)
BACKUP_TASK_KEY = web.AppKey("backup_task", asyncio.Task)


@web.middleware
async def no_cache_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    resp = await handler(request)
    if not isinstance(resp, web.WebSocketResponse):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


def create_app(db: HubDatabase | None = None) -> web.Application:
    hub = OrchestratorHub(db=db)
    app = web.Application(
        client_max_size=128 * 1024 * 1024,
        middlewares=[no_cache_middleware],
    )
    app[HUB_KEY] = hub

    client_dir = Path(__file__).resolve().parent.parent / "client"

    # ------------------------------------------------------------------
    # WebSocket Endpoint
    # ------------------------------------------------------------------
    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)
        hub.ws_clients.add(ws)
        await ws.send_str(
            json.dumps(
                {"type": "connected", "active_thread_ids": list(hub.active_runs.keys())},
                ensure_ascii=False,
            )
        )
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    if msg.data == "ping":
                        await ws.send_str(json.dumps({"type": "pong"}))
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            hub.ws_clients.discard(ws)
        return ws

    # ------------------------------------------------------------------
    # Providers Health & Binary Config
    # ------------------------------------------------------------------
    async def api_providers_health(_request: web.Request) -> web.Response:
        health = await hub.check_all_health()
        return web.json_response(
            {"providers": health, "catalogs": hub.get_all_catalogs()}
        )

    async def api_quotas(request: web.Request) -> web.Response:
        force = request.query.get("force") in ("1", "true", "yes")
        data = await hub.quota_service.get_all_quotas(force=force)
        return web.json_response(data)

    async def api_providers_settings(request: web.Request) -> web.Response:
        body = await request.json()
        provider = body.get("provider")
        custom_path = str(body.get("custom_path") or "").strip()
        if provider not in VALID_PROVIDERS:
            return web.json_response({"error": "Geçersiz sağlayıcı."}, status=400)
        hub.db.set_setting(f"bin_{provider}", custom_path)
        health = await hub.check_all_health()
        return web.json_response({"providers": health})

    # ------------------------------------------------------------------
    # Threads CRUD & Summarization
    # ------------------------------------------------------------------
    async def api_list_threads(request: web.Request) -> web.Response:
        q = request.query.get("q")
        threads = [t.to_dict() for t in hub.db.list_threads(search=q)]
        projects = [p.to_dict() for p in hub.db.list_projects()]
        return web.json_response(
            {
                "threads": threads,
                "projects": projects,
                "active_thread_ids": list(hub.active_runs.keys()),
            }
        )

    async def api_create_project(request: web.Request) -> web.Response:
        body = await request.json()
        name = str(body.get("name") or "").strip()
        path = str(body.get("path") or "").strip() or None
        if not name:
            return web.json_response({"error": "Proje adı gerekli."}, status=400)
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
        messages = [m.to_dict() for m in hub.db.list_messages(tid)]
        run_info = hub.active_runs.get(tid)
        if run_info:
            if run_info.get("multi"):
                sub_runs = run_info.get("sub_runs") or {}
                for m in messages:
                    sub = sub_runs.get(m.get("id"))
                    if sub:
                        lt = "".join(sub.get("text_parts") or [])
                        ltools = list(sub.get("tool_events") or [])
                        if lt and not m.get("content"):
                            m["content"] = lt
                        if ltools and not m.get("tool_events"):
                            m["tool_events"] = ltools
            else:
                amid = run_info.get("assistant_message_id")
                live_text = "".join(run_info.get("text_parts") or [])
                live_tools = list(run_info.get("tool_events") or [])
                for m in messages:
                    if m.get("id") == amid:
                        if live_text and not m.get("content"):
                            m["content"] = live_text
                        if live_tools and not m.get("tool_events"):
                            m["tool_events"] = live_tools
                        break
        return web.json_response(
            {
                "thread": thread.to_dict(),
                "messages": messages,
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
            updates["project_path"] = str(body["project_path"] or "").strip() or None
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
        deleted = hub.db.delete_thread(tid)
        return web.json_response({"deleted": deleted})

    async def api_delete_message(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        mid = request.match_info["msg_id"]
        deleted = hub.db.delete_message(tid, mid)
        return web.json_response({"deleted": deleted})

    async def api_patch_project(request: web.Request) -> web.Response:
        pid = request.match_info["id"]
        body = await request.json()
        updates: dict[str, Any] = {}
        if "name" in body and str(body["name"]).strip():
            updates["name"] = str(body["name"]).strip()
        if "path" in body:
            updates["path"] = str(body["path"] or "").strip() or None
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
        )
        return web.json_response(res)

    # ------------------------------------------------------------------
    # Scheduled Tasks API (Zamanlamalı Görevler)
    # ------------------------------------------------------------------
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

        scheduled_for = int(body.get("scheduled_for") or 0)
        if scheduled_for <= 0:
            return web.json_response({"error": "Geçerli bir tarih/saat seçin."}, status=400)

        provider = str(body.get("provider") or thread.active_provider or "gemini")
        if provider not in VALID_PROVIDERS:
            provider = "gemini"
        mode = str(body.get("mode") or thread.mode or "chat")
        if mode not in VALID_MODES:
            mode = "chat"

        task = hub.db.create_scheduled_task(
            thread_id=tid,
            content=content,
            provider=provider,
            scheduled_for=scheduled_for,
            model=body.get("model"),
            reasoning_effort=body.get("reasoning_effort"),
            mode=mode,
            project_path=body.get("project_path") if "project_path" in body else thread.project_path,
            handoff_strategy=str(body.get("handoff_strategy") or thread.handoff_strategy or "auto"),
            attachment_ids=attachment_ids if isinstance(attachment_ids, list) else [],
            approval_policy=str(body.get("approval_policy") or "auto"),
            multi_providers=body.get("multi_providers") if isinstance(body.get("multi_providers"), list) else [],
            multi_models=body.get("multi_models") if isinstance(body.get("multi_models"), dict) else {},
            multi_efforts=body.get("multi_efforts") if isinstance(body.get("multi_efforts"), dict) else {},
        )
        await hub.broadcast({"type": "scheduled_task_updated", "task": task})
        return web.json_response({"task": task}, status=201)

    async def api_delete_schedule(request: web.Request) -> web.Response:
        sid = request.match_info["schedule_id"]
        ok = hub.db.delete_scheduled_task(sid)
        if ok:
            await hub.broadcast({"type": "scheduled_task_deleted", "schedule_id": sid})
        return web.json_response({"deleted": ok})

    # ------------------------------------------------------------------
    # Auto-Update (GitHub Public & Private Token Support)
    # ------------------------------------------------------------------
    async def api_update_status(_request: web.Request) -> web.Response:
        manifest = hub.update_service.get_local_manifest()
        repo = hub.db.get_setting("update_repo") or manifest.get("repo") or "eemiraksoy/ai-agent-hub"
        branch = hub.db.get_setting("update_branch") or manifest.get("branch") or "main"
        has_token = bool((hub.db.get_setting("update_token") or "").strip())
        return web.json_response(
            {
                "version": manifest.get("version", "1.0.0"),
                "notes": manifest.get("notes", ""),
                "repo": repo,
                "branch": branch,
                "has_token": has_token,
            }
        )

    async def api_update_config(request: web.Request) -> web.Response:
        body = await request.json()
        if "repo" in body:
            hub.db.set_setting("update_repo", str(body.get("repo") or "").strip())
        if "branch" in body:
            hub.db.set_setting("update_branch", str(body.get("branch") or "main").strip() or "main")
        if "token" in body and body.get("token") is not None:
            tok = str(body.get("token") or "").strip()
            hub.db.set_setting("update_token", tok)
        return await api_update_status(request)

    async def api_update_check(_request: web.Request) -> web.Response:
        repo = hub.db.get_setting("update_repo")
        branch = hub.db.get_setting("update_branch")
        token = hub.db.get_setting("update_token")
        res = await hub.update_service.check_for_updates(
            repo_override=repo, branch_override=branch, token=token
        )
        return web.json_response(res)

    async def api_update_apply(_request: web.Request) -> web.Response:
        repo = hub.db.get_setting("update_repo")
        branch = hub.db.get_setting("update_branch")
        token = hub.db.get_setting("update_token")
        try:
            res = await hub.update_service.apply_update(
                repo_override=repo, branch_override=branch, token=token
            )
        except Exception as exc:
            return web.json_response({"updated": False, "error": str(exc)}, status=500)

        # Schedule clean restart right after sending HTTP response
        async def _restart_soon() -> None:
            await asyncio.sleep(0.6)
            try:
                hub.update_service.trigger_self_restart()
            finally:
                os._exit(0)

        asyncio.create_task(_restart_soon())
        return web.json_response(res)

    # ------------------------------------------------------------------
    # File Uploads & MarkItDown / Docling Converter Plugins
    # ------------------------------------------------------------------
    async def api_plugins_status(_request: web.Request) -> web.Response:
        return web.json_response({"plugins": hub.attachment_service.get_plugin_status()})

    async def api_upload_files(request: web.Request) -> web.Response:
        converter = request.query.get("converter", "raw").strip().lower()
        reader = await request.multipart()
        uploaded: list[dict[str, Any]] = []
        while True:
            field = await reader.next()
            if field is None:
                break
            if field.name == "converter":
                converter = (await field.text()).strip().lower()
                continue
            filename = getattr(field, "filename", None) or "dosya"
            raw_bytes = await field.read(decode=False)
            meta = hub.attachment_service.save_upload(filename, raw_bytes)
            if converter in ("markitdown", "docling") and meta.get("convertible"):
                try:
                    meta = await hub.attachment_service.convert_to_markdown(meta["id"], converter)
                except Exception as exc:
                    meta["error"] = str(exc)
            uploaded.append(meta)
        if not uploaded:
            return web.json_response({"error": "Yüklenecek dosya bulunamadı."}, status=400)
        return web.json_response({"attachments": uploaded}, status=201)

    async def api_convert_upload(request: web.Request) -> web.Response:
        uid = request.match_info["id"]
        body = await request.json()
        engine = str(body.get("engine") or "markitdown").strip().lower()
        if engine == "raw":
            meta = hub.attachment_service.revert_to_raw(uid)
            if not meta:
                return web.json_response({"error": "Dosya bulunamadı."}, status=404)
            return web.json_response({"attachment": meta})
        try:
            meta = await hub.attachment_service.convert_to_markdown(uid, engine)
            return web.json_response({"attachment": meta})
        except FileNotFoundError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"error": f"Dönüştürme hatası ({engine}): {exc}"}, status=500)

    async def api_upload_markdown(request: web.Request) -> web.Response:
        uid = request.match_info["id"]
        md = hub.attachment_service.get_markdown_content(uid)
        if md is None:
            return web.json_response({"error": "Markdown çıktısı bulunamadı."}, status=404)
        return web.json_response({"markdown": md})

    async def api_upload_file_serve(request: web.Request) -> web.StreamResponse:
        uid = request.match_info["id"]
        meta = hub.attachment_service.get_attachment(uid)
        if not meta or not Path(meta["path"]).is_file():
            return web.json_response({"error": "Dosya bulunamadı."}, status=404)
        return web.FileResponse(Path(meta["path"]))

    async def api_resolve_approval(request: web.Request) -> web.Response:
        aid = request.match_info["approval_id"]
        body = await request.json() if request.can_read_body else {}
        decision = "accept" if str(body.get("decision") or "").lower() == "accept" else "decline"
        fut = hub.pending_approvals.get(aid)
        if fut and not fut.done():
            fut.set_result(decision)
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
        focus_note = body.get("focus_note")
        res = await hub.compact_thread(
            thread_id=tid,
            provider=provider,
            use_ai=use_ai,
            focus_note=focus_note,
        )
        status = 200 if res.get("compacted") else 400
        return web.json_response(res, status=status)

    async def api_uncompact_thread(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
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

    # ------------------------------------------------------------------
    # Workspace Diff & Folder Browser (for Agent Mode)
    # ------------------------------------------------------------------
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

    async def api_fs_list(request: web.Request) -> web.Response:
        raw_path = request.query.get("path", "").strip()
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

        # Strip optional #L10-L20 line anchors
        if "#" in raw_path:
            raw_path = raw_path.split("#", 1)[0]

        target = Path(raw_path)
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

        resolved_target = target.resolve()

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

    # ------------------------------------------------------------------
    # Local Voice Transcription (faster-whisper)
    # ------------------------------------------------------------------
    async def api_voice_status(_request: web.Request) -> web.Response:
        return web.json_response(hub.voice_service.get_status())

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
        while True:
            field = await reader.next()
            if field is None:
                break
            if field.name == "language":
                language = (await field.text()).strip().lower() or "tr"
            elif field.name == "audio":
                fname = getattr(field, "filename", None) or "recording.webm"
                suffix = Path(fname).suffix or ".webm"
                audio_bytes = await field.read(decode=False)

        if not audio_bytes:
            return web.json_response({"error": "Ses verisi alınamadı."}, status=400)

        try:
            res = await hub.voice_service.transcribe(audio_bytes, suffix=suffix, language=language)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": f"Ses çözümleme hatası: {exc}"}, status=500)

    # ------------------------------------------------------------------
    # External CLI History Sync (~/.codex, ~/.gemini, ~/.claude)
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Autopilot (Planla ve Faz Faz Yürüt) API
    # ------------------------------------------------------------------
    async def api_autopilot_get(request: web.Request) -> web.Response:
        thread_id = request.match_info["id"]
        plan = hub.db.get_latest_autopilot_plan(thread_id)
        if plan and plan["status"] == "running" and plan["id"] not in hub.active_autopilots:
            # Server restarted while plan was running -> surface as resumable paused plan
            plan = hub.db.update_autopilot_plan(
                plan["id"],
                status="paused",
                status_note="Önceki oturum kesintiye uğradı — 'Devam Et' ile kaldığı fazdan sürdürebilirsiniz.",
            )
        return web.json_response({"plan": plan})

    async def api_autopilot_plan(request: web.Request) -> web.Response:
        thread_id = request.match_info["id"]
        body = await request.json()
        goal = str(body.get("goal") or "").strip()
        att_ids = body.get("attachment_ids") or []
        if not isinstance(att_ids, list):
            att_ids = []
        if not goal and not att_ids:
            return web.json_response({"error": "Planlamak için bir hedef yazın veya dosya ekleyin."}, status=400)
        if not goal and att_ids:
            goal = "Ekli dosyaları inceleyerek kapsamlı bir uygulama planı oluştur ve uygula."
        plan = await hub.generate_autopilot_plan(
            thread_id=thread_id,
            goal=goal,
            provider_order=body.get("provider_order"),
            quota_threshold=int(body.get("quota_threshold", 10)),
            quota_policy=str(body.get("quota_policy") or "handoff"),
            enable_cross_review=bool(body.get("enable_cross_review", True)),
            approval_policy=str(body.get("approval_policy") or "auto"),
            planner_provider=body.get("planner_provider") or None,
            planner_model=body.get("planner_model") or None,
            planner_effort=body.get("planner_effort") or None,
            attachment_ids=[str(x) for x in att_ids if x],
        )
        return web.json_response({"plan": plan}, status=201)

    async def api_autopilot_patch(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        existing = hub.db.get_autopilot_plan(plan_id)
        if not existing:
            return web.json_response({"error": "Plan bulunamadı."}, status=404)
        body = await request.json()
        allowed_fields = {}
        for k in (
            "goal",
            "provider_order",
            "quota_threshold",
            "quota_policy",
            "enable_cross_review",
            "approval_policy",
            "phases",
        ):
            if k in body:
                allowed_fields[k] = body[k]
        # Re-index phases cleanly if edited
        if "phases" in allowed_fields and isinstance(allowed_fields["phases"], list):
            for idx_i, p in enumerate(allowed_fields["phases"], start=1):
                if isinstance(p, dict):
                    p["index"] = idx_i
        updated = hub.db.update_autopilot_plan(plan_id, **allowed_fields)
        if updated:
            await hub.broadcast({"type": "autopilot_plan_updated", "plan": updated})
        return web.json_response({"plan": updated})

    async def api_autopilot_revise(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        existing = hub.db.get_autopilot_plan(plan_id)
        if not existing:
            return web.json_response({"error": "Plan bulunamadı."}, status=404)
        body = await request.json()
        note = str(body.get("revision_note") or "").strip()
        if not note:
            return web.json_response({"error": "Revizyon notu boş olamaz."}, status=400)
        plan = await hub.generate_autopilot_plan(
            thread_id=existing["thread_id"],
            goal=existing["goal"],
            provider_order=existing["provider_order"],
            quota_threshold=existing["quota_threshold"],
            quota_policy=existing["quota_policy"],
            enable_cross_review=existing["enable_cross_review"],
            approval_policy=existing["approval_policy"],
            revision_note=note,
            existing_plan_id=plan_id,
            planner_provider=body.get("planner_provider") or None,
            planner_model=body.get("planner_model") or None,
            planner_effort=body.get("planner_effort") or None,
        )
        return web.json_response({"plan": plan})

    async def api_autopilot_start(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        plan = await hub.start_autopilot_plan(plan_id)
        return web.json_response({"plan": plan})

    async def api_autopilot_pause(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        plan = await hub.pause_autopilot_plan(plan_id)
        if not plan:
            return web.json_response({"error": "Plan bulunamadı."}, status=404)
        return web.json_response({"plan": plan})

    async def api_autopilot_skip(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        plan = await hub.skip_autopilot_phase(plan_id)
        if not plan:
            return web.json_response({"error": "Plan bulunamadı."}, status=404)
        return web.json_response({"plan": plan})

    async def api_autopilot_cancel(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        plan = await hub.cancel_autopilot_plan(plan_id)
        if not plan:
            return web.json_response({"error": "Plan bulunamadı."}, status=404)
        return web.json_response({"plan": plan})

    async def api_autopilot_delete(request: web.Request) -> web.Response:
        plan_id = request.match_info["plan_id"]
        await hub.cancel_autopilot_plan(plan_id)
        ok = hub.db.delete_autopilot_plan(plan_id)
        return web.json_response({"deleted": ok})

    # ------------------------------------------------------------------
    # Static UI & PWA Routes
    # ------------------------------------------------------------------
    async def serve_index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(client_dir / "index.html")

    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/api/providers/health", api_providers_health)
    app.router.add_get("/api/quotas", api_quotas)
    app.router.add_get("/api/update/status", api_update_status)
    app.router.add_post("/api/update/config", api_update_config)
    app.router.add_get("/api/update/check", api_update_check)
    app.router.add_post("/api/update/apply", api_update_apply)
    app.router.add_get("/api/plugins/status", api_plugins_status)
    app.router.add_post("/api/uploads", api_upload_files)
    app.router.add_post("/api/uploads/{id}/convert", api_convert_upload)
    app.router.add_get("/api/uploads/{id}/markdown", api_upload_markdown)
    app.router.add_get("/api/uploads/{id}/file", api_upload_file_serve)
    app.router.add_post("/api/providers/settings", api_providers_settings)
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
    app.router.add_delete("/api/threads/{id}/messages/{msg_id}", api_delete_message)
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
    app.router.add_get("/api/fs/list", api_fs_list)
    app.router.add_post("/api/fs/mkdir", api_fs_mkdir)
    app.router.add_post("/api/fs/open", api_fs_open)
    app.router.add_get("/api/voice/status", api_voice_status)
    app.router.add_post("/api/voice/transcribe", api_voice_transcribe)
    app.router.add_get("/api/external-sessions", api_external_list)
    app.router.add_get("/api/external-sessions/{external_id}", api_external_detail)
    app.router.add_post("/api/external-sessions/import", api_external_import)

    app.router.add_get("/api/threads/{id}/autopilot", api_autopilot_get)
    app.router.add_post("/api/threads/{id}/autopilot/plan", api_autopilot_plan)
    app.router.add_patch("/api/autopilot/{plan_id}", api_autopilot_patch)
    app.router.add_post("/api/autopilot/{plan_id}/revise", api_autopilot_revise)
    app.router.add_post("/api/autopilot/{plan_id}/start", api_autopilot_start)
    app.router.add_post("/api/autopilot/{plan_id}/pause", api_autopilot_pause)
    app.router.add_post("/api/autopilot/{plan_id}/skip", api_autopilot_skip)
    app.router.add_post("/api/autopilot/{plan_id}/cancel", api_autopilot_cancel)
    app.router.add_delete("/api/autopilot/{plan_id}", api_autopilot_delete)

    app.router.add_get("/", serve_index)
    if client_dir.exists():
        app.router.add_static("/", client_dir, show_index=False)

    async def _on_startup(a: web.Application) -> None:
        # Mark any scheduled tasks interrupted by a previous crash/restart as failed
        for stale in hub.db.list_scheduled_tasks(status="running"):
            hub.db.update_scheduled_task(
                stale["id"],
                status="failed",
                error="Sunucu yeniden başlatıldığı için yarım kaldı.",
            )
        # Take a daily online SQLite backup without blocking startup
        a[BACKUP_TASK_KEY] = asyncio.create_task(asyncio.to_thread(hub.db.backup_database_if_needed))
        a[SCHEDULER_KEY] = asyncio.create_task(hub.run_scheduler_loop())

    async def _on_cleanup(a: web.Application) -> None:
        bt = a.get(BACKUP_TASK_KEY)
        if bt:
            try:
                await bt
            except (asyncio.CancelledError, Exception):
                pass
        t = a.get(SCHEDULER_KEY)
        if t:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)

    return app
