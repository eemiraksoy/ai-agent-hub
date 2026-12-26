from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_worktree_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_worktree_status(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        st = await asyncio.to_thread(hub.worktree_service.get_status, thread.project_path)
        return web.json_response(st)

    async def api_worktree_create(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread or not thread.project_path:
            return web.json_response({"error": "Önce bir Git proje klasörü seçin."}, status=400)
        body = await request.json() if request.can_read_body else {}
        label = str(body.get("label") or thread.title or "gorev")
        try:
            res = await asyncio.to_thread(hub.worktree_service.create_worktree, thread.project_path, label)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)

        updated = hub.db.update_thread(tid, project_path=res["worktree_path"], mode="agent")
        hub.db.clear_all_provider_sessions(tid)
        hub.diff_service.capture_baseline(tid, res["worktree_path"], force=True)
        return web.json_response(
            {"thread": updated.to_dict() if updated else None, **res},
            status=201,
        )

    async def api_worktree_merge(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread or not thread.project_path:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        body = await request.json() if request.can_read_body else {}
        msg = body.get("commit_message")
        try:
            res = await asyncio.to_thread(hub.worktree_service.merge_worktree, thread.project_path, msg)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=409)
        return web.json_response(res)

    async def api_worktree_remove(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        thread = hub.db.get_thread(tid)
        if not thread or not thread.project_path:
            return web.json_response({"error": "Sohbet bulunamadı."}, status=404)
        body = await request.json() if request.can_read_body else {}
        force = bool(body.get("force", False))
        try:
            res = await asyncio.to_thread(hub.worktree_service.remove_worktree, thread.project_path, force=force)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)

        updated = hub.db.update_thread(tid, project_path=res["main_repo"])
        hub.db.clear_all_provider_sessions(tid)
        hub.diff_service.capture_baseline(tid, res["main_repo"], force=True)
        return web.json_response({"thread": updated.to_dict() if updated else None, **res})

    app.router.add_get("/api/threads/{id}/worktree", api_worktree_status)
    app.router.add_post("/api/threads/{id}/worktree", api_worktree_create)
    app.router.add_post("/api/threads/{id}/worktree/merge", api_worktree_merge)
    app.router.add_post("/api/threads/{id}/worktree/remove", api_worktree_remove)
