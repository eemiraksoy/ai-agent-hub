from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import TYPE_CHECKING, Any

from aiohttp import web

from server.services.attachment_service import build_attachment_prompt_block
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
    parse_review_verdict,
    pick_available_provider,
    pick_reviewer_provider,
    seconds_until_iso,
    select_model_and_effort,
)
from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


class AutopilotRunnerMixin:
    """Autopilot planning, phase execution, quota rotation, and cross-AI review for OrchestratorHub."""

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
                approval_policy="ask",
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
            # Y7: If user clicked Pause then Resume before the active phase finished,
            # clear the pending pause flag and restore "running" status!
            ctrl_existing = self.active_autopilots[plan_id]
            if ctrl_existing.get("paused"):
                ctrl_existing["paused"] = False
                resumed = self.db.update_autopilot_plan(
                    plan_id,
                    status="running",
                    status_note="Duraklatma iptal edildi — yürütmeye devam ediliyor...",
                    wait_until_iso=None,
                )
                if resumed:
                    await self.broadcast({"type": "autopilot_plan_updated", "plan": resumed})
                    return resumed
            return plan

        # Y6: When resuming after a failed phase, re-queue failed phases as pending so Resume retries them
        phases_list: list[dict[str, Any]] = list(plan.get("phases") or [])
        requeued_failed = False
        for ph in phases_list:
            if ph.get("status") == "failed":
                ph["status"] = "pending"
                ph["escalated"] = False
                requeued_failed = True

        ctrl = {"paused": False, "cancelled": False, "skip_requested": False}
        self.active_autopilots[plan_id] = ctrl
        update_kw: dict[str, Any] = {
            "status": "running",
            "status_note": "Başarısız faz tekrar kuyruğa alındı — Otopilot devam ediyor..." if requeued_failed else "Otopilot yürütme başladı...",
            "wait_until_iso": None,
        }
        if requeued_failed:
            update_kw["phases"] = phases_list
        updated = self.db.update_autopilot_plan(plan_id, **update_kw)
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
                    # Y6: Never report "all succeeded" if any phase ended in failed status
                    failed_phases = [p for p in phases if p.get("status") == "failed"]
                    summary = build_plan_summary(plan)
                    if failed_phases:
                        plan = self.db.update_autopilot_plan(
                            plan_id,
                            status="failed",
                            status_note=f"❌ {len(failed_phases)} faz başarısız oldu. İnceleyip Devam Et ile tekrar deneyebilir veya Atla diyebilirsiniz.",
                            summary=summary,
                            wait_until_iso=None,
                        )
                        if plan:
                            await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                        return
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

                if ctrl.get("cancelled"):
                    return
                if ctrl.get("paused"):
                    plan = self.db.update_autopilot_plan(
                        plan_id,
                        status="paused",
                        status_note="Duraklatıldı — Devam Et ile kaldığı fazdan sürdürebilirsiniz.",
                    ) or plan
                    await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                    return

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

                # Wait if another manual turn or /compact is active
                while self.is_thread_busy(plan["thread_id"]) and not ctrl.get("cancelled") and not ctrl.get("paused"):
                    await asyncio.sleep(0.5)

                if ctrl.get("cancelled"):
                    return
                if ctrl.get("paused"):
                    phase["status"] = "pending"
                    plan = self.db.update_autopilot_plan(
                        plan_id,
                        status="paused",
                        phases=phases,
                        status_note="Duraklatıldı — Devam Et ile kaldığı fazdan sürdürebilirsiniz.",
                    ) or plan
                    await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                    return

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

                # Y5: User explicitly stopped the active turn -> pause cleanly, NEVER escalate!
                if turn_res.get("cancelled"):
                    phase["status"] = "pending"
                    plan = self.db.update_autopilot_plan(
                        plan_id,
                        status="paused",
                        phases=phases,
                        status_note=f"⏸️ Faz {phase['index']} kullanıcı tarafından durduruldu. Devam Et ile kaldığı yerden sürdürebilirsiniz.",
                    ) or plan
                    await self.broadcast({"type": "autopilot_plan_updated", "plan": plan})
                    return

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
