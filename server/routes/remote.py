from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from aiohttp import web

from server.services.remote_service import (
    COOKIE_NAME,
    COOKIE_TTL_SECONDS,
    RemoteAuthService,
    generate_qr_svg,
    get_network_urls,
)

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_remote_routes(app: web.Application, hub: OrchestratorHub) -> None:
    def _build_status(request: web.Request) -> dict[str, Any]:
        port = int(os.environ.get("AI_HUB_PORT", "3090"))
        net = get_network_urls(port=port)
        tunnel = hub.tunnel_manager.get_status()
        all_urls: list[str] = []
        if tunnel.get("url"):
            all_urls.append(str(tunnel["url"]))
        all_urls.extend(net["lan_urls"])
        all_urls.extend(net["tailscale_urls"])
        all_urls = list(dict.fromkeys(all_urls))
        qr_svgs = {u: generate_qr_svg(u) for u in all_urls[:5]}
        return {
            "enabled": hub.remote_auth.is_enabled(),
            "has_pin": hub.remote_auth.has_pin(),
            "is_local": RemoteAuthService.is_direct_local_request(request),
            "tunnel": tunnel,
            "tunnel_autostart": bool(hub.db.get_setting("remote_tunnel_autostart", False)),
            "network": net,
            "qr_svgs": qr_svgs,
        }

    async def api_remote_status(request: web.Request) -> web.Response:
        return web.json_response(_build_status(request))

    async def api_remote_config(request: web.Request) -> web.Response:
        # Host security settings can ONLY be changed from the host PC itself!
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "Uzaktan erişim ayarları yalnızca ana bilgisayardan değiştirilebilir."},
                status=403,
            )
        body = await request.json()
        pin = body.get("pin")
        if pin is not None and str(pin).strip():
            try:
                hub.remote_auth.set_pin(str(pin))
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)

        if "enabled" in body:
            want_on = bool(body["enabled"])
            if want_on and not hub.remote_auth.has_pin():
                return web.json_response(
                    {"error": "Uzaktan erişimi açmak için önce en az 4 haneli bir PIN belirleyin."},
                    status=400,
                )
            hub.remote_auth.set_enabled(want_on)
            if not want_on and hub.tunnel_manager.is_running():
                await hub.tunnel_manager.stop()

        if "tunnel_autostart" in body:
            hub.db.set_setting("remote_tunnel_autostart", bool(body["tunnel_autostart"]))

        return web.json_response(_build_status(request))

    async def api_tunnel_start(request: web.Request) -> web.Response:
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "HTTPS tüneli yalnızca ana bilgisayardan başlatılabilir."},
                status=403,
            )
        if not hub.remote_auth.has_pin():
            return web.json_response(
                {"error": "İnternet tünelini açmadan önce güvenlik için en az 4 haneli bir PIN belirleyin."},
                status=400,
            )
        if not hub.remote_auth.is_enabled():
            hub.remote_auth.set_enabled(True)
        port = int(os.environ.get("AI_HUB_PORT", "3090"))
        await hub.tunnel_manager.start(port=port)
        return web.json_response(_build_status(request))

    async def api_tunnel_stop(request: web.Request) -> web.Response:
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "HTTPS tüneli yalnızca ana bilgisayardan durdurulabilir."},
                status=403,
            )
        await hub.tunnel_manager.stop()
        return web.json_response(_build_status(request))

    async def api_remote_logout_all(request: web.Request) -> web.Response:
        if not RemoteAuthService.is_direct_local_request(request):
            return web.json_response(
                {"error": "Yalnızca ana bilgisayardan yapılabilir."},
                status=403,
            )
        hub.remote_auth.rotate_sessions()
        return web.json_response({"ok": True})

    async def api_remote_login(request: web.Request) -> web.Response:
        if not RemoteAuthService.is_direct_local_request(request):
            if not hub.remote_auth.is_enabled():
                return web.json_response(
                    {"error": "Uzaktan erişim ana bilgisayardan kapalı."},
                    status=403,
                )
        body = await request.json()
        pin = str(body.get("pin") or "")
        peer = str(request.remote or "unknown")
        if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            client_ip = str(
                request.headers.get("CF-Connecting-IP")
                or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
                or peer
            )
        else:
            client_ip = peer
        ok, err = hub.remote_auth.verify_pin(pin, client_ip=client_ip)
        if not ok:
            return web.json_response({"ok": False, "error": err or "Hatalı PIN."}, status=401)
        token = hub.remote_auth.issue_cookie_token()
        is_https = (
            request.headers.get("X-Forwarded-Proto", "").lower() == "https"
            or '"https"' in request.headers.get("CF-Visitor", "").lower()
            or request.scheme == "https"
        )
        resp = web.json_response({"ok": True})
        resp.set_cookie(
            COOKIE_NAME,
            token,
            max_age=COOKIE_TTL_SECONDS,
            httponly=True,
            secure=is_https,
            samesite="Lax",
            path="/",
        )
        return resp

    async def api_remote_logout(_request: web.Request) -> web.Response:
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE_NAME, path="/")
        return resp

    app.router.add_get("/api/remote/status", api_remote_status)
    app.router.add_post("/api/remote/config", api_remote_config)
    app.router.add_post("/api/remote/tunnel/start", api_tunnel_start)
    app.router.add_post("/api/remote/tunnel/stop", api_tunnel_stop)
    app.router.add_post("/api/remote/logout-all", api_remote_logout_all)
    app.router.add_post("/api/remote/login", api_remote_login)
    app.router.add_post("/api/remote/logout", api_remote_logout)
