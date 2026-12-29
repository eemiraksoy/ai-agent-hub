from __future__ import annotations

import asyncio
import json
import os
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from server.services.remote_service import RemoteAuthService
from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_ws_and_provider_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)
        hub.ws_clients.add(ws)
        await ws.send_str(
            json.dumps(
                {
                    "type": "connected",
                    "is_local": RemoteAuthService.is_direct_local_request(request),
                    "active_thread_ids": list(hub.active_runs.keys()),
                    "pending_approvals": list(hub._pending_approval_payloads.values()),
                    "bridge": hub.bridge_service.get_status(include_token=False),
                },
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
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "CLI yol ayarları güvenlik gereği yalnızca ana bilgisayardan değiştirilebilir."},
                status=403,
            )
        body = await request.json()
        provider = body.get("provider")
        custom_path = str(body.get("custom_path") or "").strip()
        if provider not in VALID_PROVIDERS:
            return web.json_response({"error": "Geçersiz sağlayıcı."}, status=400)
        hub.db.set_setting(f"bin_{provider}", custom_path)
        health = await hub.check_all_health()
        return web.json_response({"providers": health})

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
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "Güncelleme kaynağı yalnızca ana bilgisayardan değiştirilebilir."},
                status=403,
            )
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

    async def api_update_apply(request: web.Request) -> web.Response:
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "Uygulama güncellemesi yalnızca ana bilgisayardan tetiklenebilir."},
                status=403,
            )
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

    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/api/providers/health", api_providers_health)
    app.router.add_get("/api/quotas", api_quotas)
    app.router.add_post("/api/providers/settings", api_providers_settings)
    app.router.add_get("/api/update/status", api_update_status)
    app.router.add_post("/api/update/config", api_update_config)
    app.router.add_get("/api/update/check", api_update_check)
    app.router.add_post("/api/update/apply", api_update_apply)
