from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_checkpoint_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_checkpoint_preview(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        mid = request.match_info["msg_id"]
        data = await asyncio.to_thread(hub.checkpoint_service.preview_restore, tid, mid)
        if not data:
            return web.json_response({"error": "Kontrol noktası bulunamadı."}, status=404)
        return web.json_response(data)

    async def api_checkpoint_restore(request: web.Request) -> web.Response:
        tid = request.match_info["id"]
        mid = request.match_info["msg_id"]
        body = await request.json() if request.can_read_body else {}
        force = bool(body.get("force", False))
        try:
            res = await asyncio.to_thread(
                hub.checkpoint_service.restore_checkpoint, tid, mid, force=force
            )
        except FileNotFoundError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"error": f"Geri alma hatası: {exc}"}, status=500)

        if res.get("restored"):
            await hub.broadcast(
                {
                    "type": "checkpoint_restored",
                    "thread_id": tid,
                    "message_id": mid,
                    "restored_files": res.get("restored_files", []),
                    "deleted_files": res.get("deleted_files", []),
                }
            )
        return web.json_response(res, status=200 if not res.get("needs_force") else 409)

    app.router.add_get("/api/threads/{id}/checkpoints/{msg_id}", api_checkpoint_preview)
    app.router.add_post("/api/threads/{id}/checkpoints/{msg_id}/restore", api_checkpoint_restore)
