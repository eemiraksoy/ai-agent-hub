from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


def register_memory_routes(app: web.Application, hub: OrchestratorHub) -> None:
    async def api_list_memories(request: web.Request) -> web.Response:
        scope = request.query.get("scope") or None
        project_name = request.query.get("project_name")
        if project_name == "":
            project_name = None
        memories = hub.db.list_memories(scope=scope, project_name=project_name)
        return web.json_response(
            {
                "memories": memories,
                "settings": {
                    "shared_memory_enabled": bool(hub.db.get_setting("shared_memory_enabled", True)),
                    "auto_cross_thread_recall": bool(hub.db.get_setting("auto_cross_thread_recall", True)),
                },
            }
        )

    async def api_add_memory(request: web.Request) -> web.Response:
        body = await request.json()
        scope = str(body.get("scope") or "global").strip()
        project_name = str(body.get("project_name") or "").strip() or None
        category = str(body.get("category") or "fact").strip()
        source_thread_id = str(body.get("source_thread_id") or "").strip() or None
        source_message_id = str(body.get("source_message_id") or "").strip() or None

        bulk_text = body.get("bulk_text")
        added: list[dict[str, Any]] = []
        if isinstance(bulk_text, str) and bulk_text.strip():
            for raw_line in bulk_text.splitlines():
                line = raw_line.strip().lstrip("-•* ").strip()
                if len(line) < 4:
                    continue
                item = hub.db.add_memory(
                    content=line,
                    scope=scope,
                    project_name=project_name,
                    category=category,
                    source_provider="user",
                    source_thread_id=source_thread_id,
                    source_message_id=source_message_id,
                    auto_extracted=False,
                )
                if item:
                    added.append(item)
            return web.json_response({"added": added, "count": len(added)}, status=201)

        content = str(body.get("content") or "").strip()
        if len(content) < 4:
            return web.json_response({"error": "Hafıza metni en az 4 karakter olmalı."}, status=400)
        item = hub.db.add_memory(
            content=content,
            scope=scope,
            project_name=project_name,
            category=category,
            source_provider="user",
            source_thread_id=source_thread_id,
            source_message_id=source_message_id,
            auto_extracted=False,
        )
        if not item:
            return web.json_response({"error": "Bu bilgi hafızada zaten mevcut."}, status=409)
        return web.json_response({"memory": item, "added": [item]}, status=201)

    async def api_patch_memory(request: web.Request) -> web.Response:
        mid = request.match_info["id"]
        body = await request.json()
        updated = hub.db.update_memory(
            mid,
            content=body.get("content"),
            scope=body.get("scope"),
            project_name=body.get("project_name"),
            category=body.get("category"),
        )
        if not updated:
            return web.json_response({"error": "Hafıza kaydı bulunamadı."}, status=404)
        return web.json_response({"memory": updated})

    async def api_delete_memory(request: web.Request) -> web.Response:
        mid = request.match_info["id"]
        deleted = hub.db.delete_memory(mid)
        return web.json_response({"deleted": deleted})

    async def api_save_memory_settings(request: web.Request) -> web.Response:
        body = await request.json()
        if "shared_memory_enabled" in body:
            hub.db.set_setting("shared_memory_enabled", bool(body["shared_memory_enabled"]))
        if "auto_cross_thread_recall" in body:
            hub.db.set_setting("auto_cross_thread_recall", bool(body["auto_cross_thread_recall"]))
        return web.json_response(
            {
                "settings": {
                    "shared_memory_enabled": bool(hub.db.get_setting("shared_memory_enabled", True)),
                    "auto_cross_thread_recall": bool(hub.db.get_setting("auto_cross_thread_recall", True)),
                }
            }
        )

    app.router.add_get("/api/memories", api_list_memories)
    app.router.add_post("/api/memories", api_add_memory)
    app.router.add_patch("/api/memories/{id}", api_patch_memory)
    app.router.add_delete("/api/memories/{id}", api_delete_memory)
    app.router.add_post("/api/memories/settings", api_save_memory_settings)
