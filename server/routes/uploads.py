from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_upload_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_plugins_status(_request: web.Request) -> web.Response:
        return web.json_response({"plugins": hub.attachment_service.get_plugin_status()})

    async def api_upload_files(request: web.Request) -> web.Response:
        converter = request.query.get("converter", "raw").strip().lower()
        reader = await request.multipart()
        uploaded: list[dict[str, Any]] = []
        while True:
            field = await reader.next()
            if field is None:
                break
            if field.name == "converter":
                converter = (await field.text()).strip().lower()
                continue
            filename = getattr(field, "filename", None) or "dosya"
            raw_bytes = await field.read(decode=False)
            meta = hub.attachment_service.save_upload(filename, raw_bytes)
            if converter in ("markitdown", "docling") and meta.get("convertible"):
                try:
                    meta = await hub.attachment_service.convert_to_markdown(meta["id"], converter)
                except Exception as exc:
                    meta["error"] = str(exc)
            uploaded.append(meta)
        if not uploaded:
            return web.json_response({"error": "Yüklenecek dosya bulunamadı."}, status=400)
        return web.json_response({"attachments": uploaded}, status=201)

    async def api_convert_upload(request: web.Request) -> web.Response:
        uid = request.match_info["id"]
        body = await request.json()
        engine = str(body.get("engine") or "markitdown").strip().lower()
        if engine == "raw":
            meta = hub.attachment_service.revert_to_raw(uid)
            if not meta:
                return web.json_response({"error": "Dosya bulunamadı."}, status=404)
            return web.json_response({"attachment": meta})
        try:
            meta = await hub.attachment_service.convert_to_markdown(uid, engine)
            return web.json_response({"attachment": meta})
        except FileNotFoundError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"error": f"Dönüştürme hatası ({engine}): {exc}"}, status=500)

    async def api_upload_markdown(request: web.Request) -> web.Response:
        uid = request.match_info["id"]
        md = hub.attachment_service.get_markdown_content(uid)
        if md is None:
            return web.json_response({"error": "Markdown çıktısı bulunamadı."}, status=404)
        return web.json_response({"markdown": md})

    async def api_upload_file_serve(request: web.Request) -> web.StreamResponse:
        uid = request.match_info["id"]
        meta = hub.attachment_service.get_attachment(uid)
        if not meta or not Path(meta["path"]).is_file():
            return web.json_response({"error": "Dosya bulunamadı."}, status=404)
        file_path = Path(meta["path"])
        mime = str(meta.get("mime") or "").lower()
        safe_inline_mimes = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}
        headers: dict[str, str] = {"X-Content-Type-Options": "nosniff"}
        if mime not in safe_inline_mimes:
            safe_name = str(meta.get("name") or file_path.name).replace('"', "").replace("\r", "").replace("\n", "")
            headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
            headers["Content-Security-Policy"] = "sandbox"
        return web.FileResponse(file_path, headers=headers)

    app.router.add_get("/api/plugins/status", api_plugins_status)
    app.router.add_post("/api/uploads", api_upload_files)
    app.router.add_post("/api/uploads/{id}/convert", api_convert_upload)
    app.router.add_get("/api/uploads/{id}/markdown", api_upload_markdown)
    app.router.add_get("/api/uploads/{id}/file", api_upload_file_serve)
