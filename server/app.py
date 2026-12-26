from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from aiohttp import web

from server.core.hub import OrchestratorHub
from server.db import HubDatabase
from server.routes import register_all_routes
from server.services.remote_service import (
    COOKIE_NAME,
    RemoteAuthService,
    render_pin_login_html,
)

HUB_KEY = web.AppKey("hub", OrchestratorHub)
SCHEDULER_KEY = web.AppKey("scheduler_task", asyncio.Task)
BACKUP_TASK_KEY = web.AppKey("backup_task", asyncio.Task)

_PUBLIC_REMOTE_PATHS = {
    "/api/remote/login",
    "/ws/pc-bridge",
    "/sw.js",
    "/icon.svg",
    "/favicon.ico",
    "/icon-192.png",
    "/icon-512.png",
    "/manifest.json",
}


@web.middleware
async def remote_auth_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    # Direct host PC access (127.0.0.1 / ::1 without proxy headers) is always allowed seamlessly
    if RemoteAuthService.is_direct_local_request(request):
        return await handler(request)

    path = request.path
    if path in _PUBLIC_REMOTE_PATHS:
        return await handler(request)

    hub: OrchestratorHub = request.app[HUB_KEY]
    if not hub.remote_auth.is_enabled() or not hub.remote_auth.has_pin():
        if path.startswith("/api/") or path == "/ws":
            return web.json_response(
                {"error": "Uzaktan erişim kapalı. Ana bilgisayardan Ayarlar > Mobil & Tablet Erişimi'nden açabilirsiniz."},
                status=403,
            )
        return web.Response(
            text=render_pin_login_html(
                "Uzaktan erişim şu an kapalı. Ana bilgisayardaki Relay Ayarları'ndan PIN belirleyip açabilirsiniz."
            ),
            content_type="text/html",
            status=403,
        )

    cookie_val = request.cookies.get(COOKIE_NAME)
    if hub.remote_auth.verify_cookie_token(cookie_val):
        return await handler(request)

    if path.startswith("/api/") or path == "/ws":
        return web.json_response({"error": "PIN girişi gerekli."}, status=401)
    return web.Response(text=render_pin_login_html(), content_type="text/html", status=200)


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
        middlewares=[remote_auth_middleware, no_cache_middleware],
    )
    app[HUB_KEY] = hub

    register_all_routes(app, hub)

    # Static UI & PWA Routes
    client_dir = Path(__file__).resolve().parent.parent / "client"

    async def serve_index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(client_dir / "index.html")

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
        # Safely pause any Autopilot plans that were running when server stopped/restarted
        hub.db.recover_interrupted_autopilot_plans()
        # Take a daily online SQLite backup without blocking startup
        a[BACKUP_TASK_KEY] = asyncio.create_task(asyncio.to_thread(hub.db.backup_database_if_needed))
        a[SCHEDULER_KEY] = asyncio.create_task(hub.run_scheduler_loop())
        if (
            hub.db.get_setting("remote_tunnel_autostart", False)
            and hub.remote_auth.is_enabled()
            and hub.remote_auth.has_pin()
        ):
            port = int(os.environ.get("AI_HUB_PORT", "3090"))
            asyncio.create_task(hub.tunnel_manager.start(port=port))

    async def _on_cleanup(a: web.Application) -> None:
        await hub.tunnel_manager.stop()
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
