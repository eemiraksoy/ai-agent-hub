from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.db import HubDatabase


def _to_ms(val: Any) -> int:
    if not val:
        return int(datetime.now().timestamp() * 1000)
    if isinstance(val, (int, float)):
        return int(val * 1000) if val < 10_000_000_000 else int(val)
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return int(dt.timestamp() * 1000)
    except Exception:
        return int(datetime.now().timestamp() * 1000)


def parse_chatgpt_conversations_json(
    items: list[dict[str, Any]],
    project_labels: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """ChatGPT Veri Dışa Aktarımı (`conversations.json`) ağacını düz mesaj dizisine çevirir."""
    # 1. Pass: Group ChatGPT Projects (`g-p-...` in conversation_template_id / gizmo_id)
    gid_best_title: dict[str, tuple[int, str]] = {}
    for conv in items:
        if not isinstance(conv, dict) or "mapping" not in conv:
            continue
        gid = str(conv.get("conversation_template_id") or conv.get("gizmo_id") or "").strip()
        if gid.startswith("g-p-"):
            t = str(conv.get("title") or "").strip()
            ts = _to_ms(conv.get("update_time") or conv.get("create_time"))
            prev = gid_best_title.get(gid)
            if t and (prev is None or ts > prev[0]):
                gid_best_title[gid] = (ts, t)

    resolved_labels = dict(project_labels or {})
    for gid, (_, sample_title) in gid_best_title.items():
        if gid not in resolved_labels:
            short = sample_title[:36].strip()
            if len(sample_title) > 36:
                short += "…"
            resolved_labels[gid] = f"ChatGPT Projesi — {short}"

    parsed_threads: list[dict[str, Any]] = []
    for conv in items:
        if not isinstance(conv, dict) or "mapping" not in conv:
            continue
        mapping = conv.get("mapping") or {}
        if not isinstance(mapping, dict):
            continue

        conv_id = str(conv.get("id") or conv.get("conversation_id") or "")
        title = str(conv.get("title") or "ChatGPT Sohbeti").strip() or "ChatGPT Sohbeti"
        created_ms = _to_ms(conv.get("create_time"))
        updated_ms = _to_ms(conv.get("update_time") or conv.get("create_time"))
        gid = str(conv.get("conversation_template_id") or conv.get("gizmo_id") or "").strip()
        project_source = f"chatgpt-project:{gid}" if gid.startswith("g-p-") else None
        project_name = resolved_labels.get(gid) if project_source else None
        pinned = bool(conv.get("pinned_time"))

        # Traverse from current_node backwards via parent links
        curr = conv.get("current_node")
        ordered_nodes: list[dict[str, Any]] = []
        visited: set[str] = set()
        while curr and curr in mapping and curr not in visited:
            visited.add(curr)
            node = mapping[curr]
            if isinstance(node, dict) and node.get("message"):
                ordered_nodes.append(node["message"])
            curr = node.get("parent") if isinstance(node, dict) else None
        ordered_nodes.reverse()

        # Fallback if current_node missing
        if not ordered_nodes:
            ordered_nodes = [
                n["message"]
                for n in mapping.values()
                if isinstance(n, dict) and isinstance(n.get("message"), dict)
            ]

        messages: list[dict[str, Any]] = []
        for msg in ordered_nodes:
            author = (msg.get("author") or {}).get("role", "")
            if author not in ("user", "assistant"):
                continue
            content_obj = msg.get("content") or {}
            parts = content_obj.get("parts") or []
            text_parts = [str(p).strip() for p in parts if isinstance(p, str) and p.strip()]
            txt = "\n\n".join(text_parts).strip()
            if not txt:
                continue
            messages.append(
                {
                    "role": author,
                    "provider": "codex" if author == "assistant" else None,
                    "content": txt,
                    "created_at": _to_ms(msg.get("create_time") or created_ms),
                }
            )

        if messages:
            parsed_threads.append(
                {
                    "external_id": f"web-chatgpt:{conv_id or title[:40]}",
                    "provider": "codex",
                    "title": title,
                    "project_name": project_name,
                    "project_source": project_source,
                    "pinned": pinned,
                    "created_at": created_ms,
                    "updated_at": updated_ms,
                    "messages": messages,
                }
            )
    return parsed_threads


def parse_claude_web_export(
    conversations: list[dict[str, Any]],
    projects: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Claude.ai Veri Dışa Aktarımı (`conversations.json` + `projects.json`) ayrıştırıcısı."""
    proj_names: dict[str, str] = {}
    for p in projects or []:
        if isinstance(p, dict) and p.get("uuid") and p.get("name"):
            proj_names[str(p["uuid"])] = str(p["name"]).strip()

    parsed_threads: list[dict[str, Any]] = []
    for conv in conversations:
        if not isinstance(conv, dict) or "chat_messages" not in conv:
            continue
        cid = str(conv.get("uuid") or conv.get("id") or "")
        title = str(conv.get("name") or conv.get("title") or "Claude Sohbeti").strip() or "Claude Sohbeti"
        created_ms = _to_ms(conv.get("created_at"))
        updated_ms = _to_ms(conv.get("updated_at") or conv.get("created_at"))
        proj_uuid = str(conv.get("project_uuid") or "")
        project_name = proj_names.get(proj_uuid)

        messages: list[dict[str, Any]] = []
        for cm in conv.get("chat_messages") or []:
            if not isinstance(cm, dict):
                continue
            sender = str(cm.get("sender") or "").lower()
            role = "user" if sender in ("human", "user") else ("assistant" if sender == "assistant" else "")
            if not role:
                continue
            txt = str(cm.get("text") or "").strip()
            if not txt and isinstance(cm.get("content"), list):
                txt = "\n\n".join(
                    str(b.get("text") or "").strip()
                    for b in cm["content"]
                    if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
                ).strip()
            if not txt:
                continue
            messages.append(
                {
                    "role": role,
                    "provider": "claude" if role == "assistant" else None,
                    "content": txt,
                    "created_at": _to_ms(cm.get("created_at") or created_ms),
                }
            )

        if messages:
            parsed_threads.append(
                {
                    "external_id": f"web-claude:{cid or title[:40]}",
                    "provider": "claude",
                    "title": title,
                    "project_name": project_name,
                    "created_at": created_ms,
                    "updated_at": updated_ms,
                    "messages": messages,
                }
            )
    return parsed_threads


def parse_gemini_takeout_json(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Google Takeout Gemini Uygulamaları Etkinliği (MyActivity.json) ayrıştırıcısı."""
    parsed_threads: list[dict[str, Any]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            continue
        title_raw = str(entry.get("title") or "").strip()
        if not title_raw:
            continue
        prompt = title_raw
        for prefix in ("Prompted ", "İstem: ", "Asked "):
            if prompt.startswith(prefix):
                prompt = prompt[len(prefix):].strip()
        ts_ms = _to_ms(entry.get("time"))
        msgs = [{"role": "user", "provider": None, "content": prompt, "created_at": ts_ms}]
        # Extract response text from safeHtmlItem if present
        html_items = entry.get("safeHtmlItem") or []
        resp_parts: list[str] = []
        for hi in html_items:
            if isinstance(hi, dict) and hi.get("html"):
                import re
                plain = re.sub(r"<[^>]+>", "\n", str(hi["html"])).strip()
                if plain:
                    resp_parts.append(plain)
        if resp_parts:
            msgs.append(
                {
                    "role": "assistant",
                    "provider": "gemini",
                    "content": "\n\n".join(resp_parts),
                    "created_at": ts_ms + 1000,
                }
            )
        parsed_threads.append(
            {
                "external_id": f"web-gemini:{ts_ms}:{idx}",
                "provider": "gemini",
                "title": prompt[:68] + ("…" if len(prompt) > 68 else ""),
                "project_name": None,
                "created_at": ts_ms,
                "updated_at": ts_ms,
                "messages": msgs,
            }
        )
    return parsed_threads


def import_web_archive_files(
    files: list[tuple[str, bytes]],
    db: HubDatabase,
    project_labels: dict[str, str] | None = None,
) -> dict[str, int]:
    """
    Bir veya birden fazla ChatGPT / Claude.ai / Gemini `.zip` ya da `.json` yedeğini
    okuyup projeleri otomatik gruplar ve tüm sohbetleri birleşik veritabanına aktarır.
    """
    json_payloads: dict[str, Any] = {}

    for idx, (filename, raw_bytes) in enumerate(files):
        if not raw_bytes:
            continue
        if filename.lower().endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for name in zf.namelist():
                    base = name.rsplit("/", 1)[-1].lower()
                    if (
                        base in ("conversations.json", "projects.json", "myactivity.json")
                        or base.startswith("conversations-")
                    ):
                        try:
                            json_payloads[f"{idx}:{name}"] = json.loads(
                                zf.read(name).decode("utf-8", errors="replace")
                            )
                        except Exception:
                            continue
        else:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            json_payloads[f"{idx}:{filename or 'conversations.json'}"] = data

    projects_list: list[dict[str, Any]] = []
    for k, val in json_payloads.items():
        if k.lower().endswith("projects.json") and isinstance(val, list):
            projects_list.extend(x for x in val if isinstance(x, dict))

    projects_created = 0
    for p in projects_list:
        pname = str(p.get("name") or "").strip()
        if pname:
            if not db.get_project_by_name_or_path(name=pname):
                projects_created += 1
            db.upsert_project(name=pname, path=None, source="claude-web")

    # Merge all ChatGPT conversation lists first so projects spanning across
    # conversations-000.json..004.json resolve to the exact same folder label.
    chatgpt_items: list[dict[str, Any]] = []
    extracted_threads: list[dict[str, Any]] = []
    for k, val in json_payloads.items():
        if k.lower().endswith("projects.json") or not isinstance(val, list) or not val:
            continue
        sample = val[0] if isinstance(val[0], dict) else {}
        if "mapping" in sample:
            chatgpt_items.extend(x for x in val if isinstance(x, dict))
        elif "chat_messages" in sample:
            extracted_threads.extend(parse_claude_web_export(val, projects_list))
        elif "header" in sample and "title" in sample:
            extracted_threads.extend(parse_gemini_takeout_json(val))

    if chatgpt_items:
        extracted_threads.extend(
            parse_chatgpt_conversations_json(chatgpt_items, project_labels=project_labels)
        )

    imported = 0
    skipped = 0
    updated_projects = 0
    seen_project_sources: dict[str, str] = {}

    for item in extracted_threads:
        resolved_project_name: str | None = item.get("project_name")
        project_source: str | None = item.get("project_source")

        if project_source:
            if project_source in seen_project_sources:
                resolved_project_name = seen_project_sources[project_source]
            else:
                existing_proj = db.get_project_by_source(project_source)
                if existing_proj:
                    resolved_project_name = existing_proj.name
                elif resolved_project_name:
                    existing_by_name = db.get_project_by_name_or_path(name=resolved_project_name)
                    if existing_by_name:
                        resolved_project_name = existing_by_name.name
                    else:
                        db.upsert_project(
                            name=resolved_project_name,
                            path=None,
                            source=project_source,
                        )
                        projects_created += 1
                if resolved_project_name:
                    seen_project_sources[project_source] = resolved_project_name
        elif resolved_project_name:
            if not db.get_project_by_name_or_path(name=resolved_project_name):
                db.upsert_project(name=resolved_project_name, path=None, source="web-export")
                projects_created += 1

        existing_thread = db.get_thread_by_external_id(item["external_id"])
        if existing_thread:
            updates: dict[str, Any] = {}
            if not existing_thread.project_name and resolved_project_name:
                updates["project_name"] = resolved_project_name
                updated_projects += 1
            if item.get("pinned") and not existing_thread.pinned:
                updates["pinned"] = 1
            if updates:
                db.update_thread(existing_thread.id, **updates)
            skipped += 1
            continue

        thread = db.create_thread(
            title=item["title"],
            mode="chat",
            project_path=None,
            project_name=resolved_project_name,
            active_provider=item["provider"],
            handoff_strategy="auto",
            source_external_id=item["external_id"],
            created_at=item["created_at"],
            updated_at=item["updated_at"],
        )
        if item.get("pinned"):
            db.update_thread(thread.id, pinned=1)
        for m in item["messages"]:
            db.add_message(
                thread_id=thread.id,
                role=m["role"],
                content=m["content"],
                provider=m.get("provider"),
                created_at=m.get("created_at"),
                preserve_thread_timestamp=True,
            )
        imported += 1

    return {
        "imported": imported,
        "skipped": skipped,
        "projects_imported": projects_created,
        "updated_projects": updated_projects,
    }


def import_web_archive_bytes(filename: str, raw_bytes: bytes, db: HubDatabase) -> dict[str, int]:
    """Tek dosya için geriye dönük uyumlu sarmalayıcı."""
    return import_web_archive_files([(filename, raw_bytes)], db)
