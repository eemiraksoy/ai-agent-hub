from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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
    "/api/team/live-node",
    "/ws/pc-bridge",
    "/sw.js",
    "/icon.svg",
    "/favicon.ico",
    "/icon-192.png",
    "/icon-512.png",
    "/badge-96.png",
    "/manifest.json",
}


@web.middleware
async def csrf_origin_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """
    Blocks cross-site request forgery (Drive-by CSRF via text/plain no-cors POST)
    and Cross-Site WebSocket Hijacking (CSWSH) on both localhost and remote HTTPS.
    """
    path = request.path
    if path == "/ws/pc-bridge":
        return await handler(request)

    origin = str(request.headers.get("Origin") or "").strip()
    sec_fetch_site = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    req_host = str(request.headers.get("Host") or request.host or "").strip().lower()

    if origin and origin.lower() != "null":
        try:
            origin_host = (urlparse(origin).netloc or "").strip().lower()
        except Exception:
            origin_host = ""
        if origin_host and req_host and origin_host != req_host:
            return web.json_response(
                {"error": "Cross-origin istek güvenlik gereği engellendi."},
                status=403,
            )
    elif origin.lower() == "null":
        return web.json_response(
            {"error": "Geçersiz Origin başlığı engellendi."},
            status=403,
        )

    is_state_changing = request.method in ("POST", "PUT", "PATCH", "DELETE")
    if path == "/ws" or is_state_changing:
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            return web.json_response(
                {"error": "Cross-site istek güvenlik gereği engellendi."},
                status=403,
            )

    if is_state_changing and path.startswith("/api/") and (origin or sec_fetch_site):
        has_client_hdr = request.headers.get("X-Relay-Client") == "1"
        ctype = (request.content_type or "").lower()
        is_allowed_ctype = ctype == "application/json" or ctype.startswith("multipart/form-data")
        if not has_client_hdr and not is_allowed_ctype:
            return web.json_response(
                {"error": "Geçersiz istek başlığı (CSRF koruması)."},
                status=403,
            )

    return await handler(request)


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
        nonce = secrets.token_urlsafe(16)
        resp = web.Response(
            text=render_pin_login_html(
                "Uzaktan erişim şu an kapalı. Ana bilgisayardaki Relay Ayarları'ndan PIN belirleyip açabilirsiniz.",
                script_nonce=nonce,
            ),
            content_type="text/html",
            status=403,
        )
        resp.headers["X-Relay-Script-Nonce"] = nonce
        return resp

    cookie_val = request.cookies.get(COOKIE_NAME)
    if hub.remote_auth.verify_cookie_token(cookie_val):
        return await handler(request)

    if path.startswith("/api/") or path == "/ws":
        return web.json_response({"error": "PIN girişi gerekli."}, status=401)
    nonce = secrets.token_urlsafe(16)
    resp = web.Response(
        text=render_pin_login_html(script_nonce=nonce),
        content_type="text/html",
        status=200,
    )
    resp.headers["X-Relay-Script-Nonce"] = nonce
    return resp


_BASE_CSP = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net/npm/katex@0.16.11/ https://cdn.jsdelivr.net/npm/mermaid@11/; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net/npm/katex@0.16.11/ https://fonts.googleapis.com; "
    "font-src 'self' data: https://cdn.jsdelivr.net/npm/katex@0.16.11/ https://fonts.gstatic.com; "
    "img-src 'self' data: blob:; "
    "media-src 'self' data: blob:; "
    "connect-src 'self' ws: wss:; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self';"
)

_PREVIEW_SANDBOX_CSP = (
    "sandbox allow-scripts; "
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:;"
)

_PREVIEW_SANDBOX_HTML = """<!DOCTYPE html>
<html lang="tr">
<head><meta charset="UTF-8" /><title>Relay Önizleme</title></head>
<body style="margin:0;background:#141414;color:#ececec;font-family:system-ui,sans-serif;">
<script>
window.addEventListener("message", function (ev) {
  var d = ev && ev.data;
  if (!d || d.type !== "relay_render_artifact" || typeof d.html !== "string") return;
  document.open();
  document.write(d.html);
  document.close();
});
</script>
</body>
</html>"""


@web.middleware
async def no_cache_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    resp = await handler(request)
    if not isinstance(resp, web.WebSocketResponse):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        ctype = (resp.content_type or "").lower()
        if request.path == "/api/preview/sandbox":
            resp.headers["Content-Security-Policy"] = _PREVIEW_SANDBOX_CSP
        elif ctype == "text/html" or request.path in ("/", "/index.html"):
            nonce = resp.headers.pop("X-Relay-Script-Nonce", None)
            if nonce:
                resp.headers["Content-Security-Policy"] = _BASE_CSP.replace(
                    "script-src 'self' ",
                    f"script-src 'self' 'nonce-{nonce}' ",
                )
            else:
                resp.headers["Content-Security-Policy"] = _BASE_CSP
    return resp


def create_app(db: HubDatabase | None = None) -> web.Application:
    hub = OrchestratorHub(db=db)
    app = web.Application(
        client_max_size=128 * 1024 * 1024,
        middlewares=[no_cache_middleware, csrf_origin_middleware, remote_auth_middleware],
    )
    app[HUB_KEY] = hub

    register_all_routes(app, hub)

    async def serve_preview_sandbox(_request: web.Request) -> web.Response:
        return web.Response(text=_PREVIEW_SANDBOX_HTML, content_type="text/html")

    app.router.add_get("/api/preview/sandbox", serve_preview_sandbox)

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
        hub.db.recover_interrupted_team_runs()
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
