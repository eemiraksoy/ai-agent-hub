from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import web

from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_autopilot_routes(app: web.Application, hub: OrchestratorHub) -> None:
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

    app.router.add_get("/api/threads/{id}/autopilot", api_autopilot_get)
    app.router.add_post("/api/threads/{id}/autopilot/plan", api_autopilot_plan)
    app.router.add_patch("/api/autopilot/{plan_id}", api_autopilot_patch)
    app.router.add_post("/api/autopilot/{plan_id}/revise", api_autopilot_revise)
    app.router.add_post("/api/autopilot/{plan_id}/start", api_autopilot_start)
    app.router.add_post("/api/autopilot/{plan_id}/pause", api_autopilot_pause)
    app.router.add_post("/api/autopilot/{plan_id}/skip", api_autopilot_skip)
    app.router.add_post("/api/autopilot/{plan_id}/cancel", api_autopilot_cancel)
    app.router.add_delete("/api/autopilot/{plan_id}", api_autopilot_delete)
