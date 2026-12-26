from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aiohttp import web

from server.core.hub import OrchestratorHub
from server.db import HubDatabase
from server.routes import register_all_routes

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
