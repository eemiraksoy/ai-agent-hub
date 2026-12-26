from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from server.services.remote_service import RemoteAuthService

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_bridge_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_bridge_status(request: web.Request) -> web.Response:
        # Expose raw bridge token to local host OR authenticated cloud admin
        include_tok = RemoteAuthService.is_direct_local_request(request) or hub.bridge_service.is_cloud_mode()
        return web.json_response(hub.bridge_service.get_status(include_token=include_tok))

    async def api_bridge_rotate_token(request: web.Request) -> web.Response:
        if not hub.bridge_service.is_cloud_mode() and not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "Köprü anahtarı yalnızca ana bilgisayardan sıfırlanabilir."},
                status=403,
            )
        new_tok = hub.bridge_service.rotate_token()
        if hub.bridge_service._worker_ws and not hub.bridge_service._worker_ws.closed:
            await hub.bridge_service._worker_ws.close(code=4001, message=b"token rotated")
        return web.json_response({"ok": True, "bridge_token": new_tok})

    async def ws_pc_bridge(request: web.Request) -> web.StreamResponse:
        auth_hdr = request.headers.get("Authorization", "")
        token = ""
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()
        if not token:
            token = request.query.get("token", "").strip()

        if not hub.bridge_service.verify_token(token):
            return web.json_response({"error": "Geçersiz PC Köprü anahtarı."}, status=401)

        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(request)

        async def _broadcast_status(status: dict) -> None:
            await hub.broadcast({"type": "pc_bridge_status", "bridge": status})

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                    except Exception:
                        continue
                    mtype = payload.get("type")
                    if mtype == "hello":
                        await hub.bridge_service.register_worker(ws, payload, on_status_change=_broadcast_status)
                        await ws.send_str(json.dumps({"type": "hello_ack", "ok": True}))
                        asyncio.create_task(hub.flush_pc_online_tasks())
                    elif mtype == "ping":
                        await ws.send_str(json.dumps({"type": "pong"}))
                    else:
                        await hub.bridge_service.handle_worker_message(payload)
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            await hub.bridge_service.unregister_worker(ws, on_status_change=_broadcast_status)

        return ws

    app.router.add_get("/api/bridge/status", api_bridge_status)
    app.router.add_post("/api/bridge/rotate-token", api_bridge_rotate_token)
    app.router.add_get("/ws/pc-bridge", ws_pc_bridge)
