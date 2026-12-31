from __future__ import annotations

import json
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_team_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_team_presets(_request: web.Request) -> web.Response:
        return web.json_response({"presets": hub.get_team_presets()})

    async def api_list_thread_team_runs(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        runs = hub.db.list_team_runs(tid, limit=20)
        # Overlay live in-memory nodes for any currently active team run
        for r in runs:
            live = hub.active_team_runs.get(r["id"])
            if live:
                r["nodes"] = live.get("nodes", r["nodes"])
                r["edges"] = live.get("edges", r["edges"])
        return web.json_response({"team_runs": runs})

    async def api_start_team_run(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        body = await request.json()
        res = await hub.start_team_run(
            thread_id=tid,
            goal=str(body.get("goal") or ""),
            workers=body.get("workers") if isinstance(body.get("workers"), list) else [],
            coordinator_provider=str(body.get("coordinator_provider") or "claude"),
            coordinator_model=body.get("coordinator_model"),
            coordinator_effort=body.get("coordinator_effort"),
            approval_policy=str(body.get("approval_policy") or "auto"),
            attachment_ids=body.get("attachment_ids") if isinstance(body.get("attachment_ids"), list) else None,
            title=body.get("title"),
        )
        return web.json_response(res, status=201)

    async def api_cancel_team_run(request: web.Request) -> web.Response:
        rid = request.match_info["run_id"]
        ok = await hub.cancel_team_run(rid)
        return web.json_response({"ok": ok})

    async def api_team_live_node(request: web.Request) -> web.Response:
        token = (request.headers.get("X-Relay-Team-Token") or "").strip()
        if not token:
            return web.json_response({"error": "Missing team token"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)
        updated = await hub.upsert_autonomous_team_node(token, body if isinstance(body, dict) else {})
        if not updated:
            return web.json_response({"error": "Invalid or expired team token"}, status=401)
        return web.json_response({"ok": True, "team_run_id": updated["id"]})

    app.router.add_get("/api/team/presets", api_team_presets)
    app.router.add_get("/api/threads/{id}/team-runs", api_list_thread_team_runs)
    app.router.add_post("/api/threads/{id}/team", api_start_team_run)
    app.router.add_post("/api/team-runs/{run_id}/cancel", api_cancel_team_run)
    app.router.add_post("/api/team/live-node", api_team_live_node)
