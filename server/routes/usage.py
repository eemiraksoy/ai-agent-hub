from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_usage_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_usage_summary(request: web.Request) -> web.Response:
        range_key = request.query.get("range", "30d")
        provider_filter = request.query.get("provider", "all")
        force = request.query.get("force", "0") in ("1", "true", "yes")
        try:
            summary = await asyncio.to_thread(
                hub.usage_service.get_summary,
                range_key=range_key,
                provider_filter=provider_filter,
                force_rescan=force,
            )
            return web.json_response(summary)
        except Exception as exc:
            return web.json_response({"error": f"Kullanım verisi okunamadı: {exc}"}, status=500)

    async def api_usage_refresh_rates(request: web.Request) -> web.Response:
        try:
            res = await asyncio.to_thread(hub.usage_service.refresh_external_rates)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": f"Fiyat tablosu güncellenemedi: {exc}"}, status=502)

    app.router.add_get("/api/usage/summary", api_usage_summary)
    app.router.add_post("/api/usage/refresh-rates", api_usage_refresh_rates)
