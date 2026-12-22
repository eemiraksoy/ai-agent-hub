from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.db import HubDatabase

USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>")
MY_REQUEST_RE = re.compile(r"##\s*My request:\s*([\s\S]+)", re.IGNORECASE)

CODEX_INTERNAL_PREFIXES = (
    "<environment_context>",
    "<permissions",
    "<collaboration_mode>",
    "<skills_instructions>",
    "<app-context>",
    "<subagent_notification>",
    "<turn_aborted>",
)

SUBAGENT_NOISE_PREFIXES = (
    "The following is the Codex agent history",
    "Navigate to http://127.0.0.1:",
    "Side conversation boundary.",
    "Verification completed and reported to the caller",
    "Bu oturum çoklu-AI çalışma alanında devam ediyor",
    "Generated and verified the illustration",
    "Sent the generated illustration",
    "Done. Sent the generated image",
    "Generated the illustration",
    "Illustration generated and sent",
    "Image generated and sent",
    "SİSTEM GÖREVİ",
    "<claude_sohbet_ogretmen_modu>",
)


def is_ignored_internal_session(parsed: dict[str, Any] | None) -> bool:
    if not parsed:
        return True
    cwd = parsed.get("cwd")
    pname = str(parsed.get("project_name") or "").strip().lower()
    fpath = str(parsed.get("file_path") or "").lower().replace("/", "\\")
    title = str(parsed.get("title") or "").strip()
    if is_own_hub_sandbox_dir(cwd) or pname == "chat_sandbox" or "chat_sandbox" in fpath:
        return True
    if any(title.lower().startswith(p.lower()) for p in SUBAGENT_NOISE_PREFIXES):
        return True
    return False


def is_codex_temp_scratch_dir(path_str: str | None) -> bool:
    if not path_str:
        return False
    low = path_str.lower().replace("/", "\\")
    return "\\documents\\codex\\" in low


def is_own_hub_sandbox_dir(path_str: str | None) -> bool:
    if not path_str:
        return False
    low = path_str.lower().replace("/", "\\")
    return "\\ai-agent-hub\\data\\chat_sandbox" in low


def normalize_win_path(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.startswith("\\\\?\\"):
        cleaned = cleaned[4:]
    return cleaned or None


def derive_clean_title(raw_text: str, fallback: str = "Sohbet") -> str:
    if not raw_text or not raw_text.strip():
        return fallback
    txt = raw_text.strip()
    m = MY_REQUEST_RE.search(txt)
    if m:
        txt = m.group(1).strip()
    for ln in txt.splitlines():
        s = ln.strip().lstrip("#*- ").strip()
        if not s:
            continue
        if s.lower().startswith(("files mentioned by the user", "distinguish instructions")):
            continue
        return s[:72] + ("…" if len(s) > 72 else "")
    first = txt.splitlines()[0].strip()
    return (first[:72] + ("…" if len(first) > 72 else "")) or fallback


@dataclass
class ExternalSessionSummary:
    external_id: str
    provider: str  # "gemini" | "claude" | "codex"
    native_session_id: str
    title: str
    cwd: str | None
    project_name: str | None
    updated_at: int
    message_count: int
    file_path: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _iso_to_ms(ts: str | int | float | None, fallback_ms: int) -> int:
    if ts is None:
        return fallback_ms
    if isinstance(ts, (int, float)):
        return int(ts * 1000) if ts < 10_000_000_000 else int(ts)
    s = str(ts).strip()
    if not s:
        return fallback_ms
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return int(dt.timestamp() * 1000)
    except Exception:
        return fallback_ms


def _clean_codex_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        txt = content.strip()
        if any(txt.startswith(p) for p in CODEX_INTERNAL_PREFIXES):
            return ""
        return txt
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        itype = item.get("type", "")
        if itype in ("input_text", "output_text", "text"):
            txt = str(item.get("text") or "").strip()
            if not txt:
                continue
            if any(txt.startswith(p) for p in CODEX_INTERNAL_PREFIXES):
                continue
            parts.append(txt)
    return "\n\n".join(parts).strip()


def parse_codex_transcript(
    path: Path,
    override_title: str | None = None,
    override_cwd: str | None = None,
    project_name: str | None = None,
    override_updated_ms: int | None = None,
) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    native_id = path.stem
    cwd: str | None = normalize_win_path(override_cwd)
    fallback_ms = int(path.stat().st_mtime * 1000)
    updated_ms = override_updated_ms or fallback_ms
    messages: list[dict[str, Any]] = []

    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                etype = obj.get("type")
                if etype == "session_meta":
                    payload = obj.get("payload") or {}
                    native_id = str(payload.get("session_id") or payload.get("id") or native_id)
                    if not cwd:
                        cwd = normalize_win_path(payload.get("cwd"))
                    if not override_updated_ms:
                        updated_ms = _iso_to_ms(payload.get("timestamp"), fallback_ms)
                elif etype == "response_item":
                    payload = obj.get("payload") or {}
                    if payload.get("type") != "message":
                        continue
                    role = payload.get("role")
                    if role not in ("user", "assistant"):
                        continue
                    txt = _clean_codex_text_blocks(payload.get("content"))
                    if not txt:
                        continue
                    # Clean Codex file attachment preamble inside user messages for nicer display
                    if role == "user" and "## My request:" in txt:
                        m = MY_REQUEST_RE.search(txt)
                        if m:
                            txt = m.group(1).strip()
                    ts_ms = _iso_to_ms(obj.get("timestamp"), fallback_ms)
                    if not override_updated_ms:
                        updated_ms = max(updated_ms, ts_ms)
                    messages.append(
                        {
                            "role": role,
                            "provider": "codex" if role == "assistant" else None,
                            "content": txt,
                            "created_at": ts_ms,
                        }
                    )
    except Exception:
        return None

    if not messages:
        return None

    first_user = next((m["content"] for m in messages if m["role"] == "user"), messages[0]["content"])
    if any(first_user.startswith(p) for p in SUBAGENT_NOISE_PREFIXES):
        return None

    if is_own_hub_sandbox_dir(cwd):
        return None
    if is_codex_temp_scratch_dir(cwd):
        cwd = None

    title = (override_title or "").strip() or derive_clean_title(first_user, "Codex Sohbeti")
    resolved_pname = project_name or (Path(cwd).name if cwd else None)

    return {
        "external_id": f"codex:{native_id}",
        "provider": "codex",
        "native_session_id": native_id,
        "title": title,
        "cwd": cwd,
        "project_name": resolved_pname,
        "updated_at": updated_ms,
        "messages": messages,
        "file_path": str(path),
    }


def parse_antigravity_transcript(brain_conv_dir: Path) -> dict[str, Any] | None:
    logs_dir = brain_conv_dir / ".system_generated" / "logs"
    full_file = logs_dir / "transcript_full.jsonl"
    compact_file = logs_dir / "transcript.jsonl"
    target = full_file if full_file.is_file() else compact_file
    if not target.is_file():
        return None

    conv_id = brain_conv_dir.name
    fallback_ms = int(target.stat().st_mtime * 1000)
    updated_ms = fallback_ms
    messages: list[dict[str, Any]] = []

    try:
        with target.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                stype = obj.get("type")
                ts_ms = _iso_to_ms(obj.get("created_at"), fallback_ms)
                updated_ms = max(updated_ms, ts_ms)

                if stype == "USER_INPUT":
                    raw = str(obj.get("content") or "")
                    matches = USER_REQUEST_RE.findall(raw)
                    clean = "\n\n".join(m.strip() for m in matches if m.strip()) if matches else raw.strip()
                    if clean:
                        messages.append(
                            {
                                "role": "user",
                                "provider": None,
                                "content": clean,
                                "created_at": ts_ms,
                            }
                        )
                elif stype == "PLANNER_RESPONSE" and obj.get("content"):
                    txt = str(obj["content"]).strip()
                    if txt:
                        messages.append(
                            {
                                "role": "assistant",
                                "provider": "gemini",
                                "content": txt,
                                "created_at": ts_ms,
                            }
                        )
    except Exception:
        return None

    if not messages:
        return None

    first_user = next((m["content"] for m in messages if m["role"] == "user"), messages[0]["content"])
    if any(first_user.startswith(p) for p in SUBAGENT_NOISE_PREFIXES):
        return None

    title = derive_clean_title(first_user, "Gemini Sohbeti")
    return {
        "external_id": f"gemini:{conv_id}",
        "provider": "gemini",
        "native_session_id": conv_id,
        "title": title,
        "cwd": None,
        "project_name": None,
        "updated_at": updated_ms,
        "messages": messages,
        "file_path": str(target),
    }


def parse_gemini_cli_chat_json(path: Path) -> dict[str, Any] | None:
    fallback_ms = int(path.stat().st_mtime * 1000)
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None

    raw_msgs = data.get("messages") if isinstance(data, dict) else (data if isinstance(data, list) else None)
    if not isinstance(raw_msgs, list):
        return None

    messages: list[dict[str, Any]] = []
    for item in raw_msgs:
        if not isinstance(item, dict):
            continue
        role_raw = str(item.get("role") or item.get("type") or "").lower()
        role = "user" if "user" in role_raw else ("assistant" if role_raw in ("model", "assistant", "gemini") else "")
        if not role:
            continue
        content = item.get("content") or item.get("parts") or ""
        if isinstance(content, list):
            txt = "\n".join(
                str(p.get("text", "")) if isinstance(p, dict) else str(p)
                for p in content
            ).strip()
        else:
            txt = str(content).strip()
        if txt:
            messages.append(
                {
                    "role": role,
                    "provider": "gemini" if role == "assistant" else None,
                    "content": txt,
                    "created_at": _iso_to_ms(item.get("timestamp"), fallback_ms),
                }
            )

    if not messages:
        return None

    sess_id = str(data.get("sessionId") or path.stem) if isinstance(data, dict) else path.stem
    first_user = next((m["content"] for m in messages if m["role"] == "user"), messages[0]["content"])
    return {
        "external_id": f"gemini:{sess_id}",
        "provider": "gemini",
        "native_session_id": sess_id,
        "title": derive_clean_title(first_user, "Gemini CLI Sohbeti"),
        "cwd": None,
        "project_name": None,
        "updated_at": fallback_ms,
        "messages": messages,
        "file_path": str(path),
    }


def parse_claude_transcript(path: Path) -> dict[str, Any] | None:
    fallback_ms = int(path.stat().st_mtime * 1000)
    updated_ms = fallback_ms
    native_id = path.stem
    cwd: str | None = None
    messages: list[dict[str, Any]] = []

    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get("sessionId"):
                    native_id = str(obj["sessionId"])
                if obj.get("cwd") and not cwd:
                    cwd = normalize_win_path(str(obj["cwd"]))
                etype = obj.get("type")
                if etype not in ("user", "assistant"):
                    continue
                msg = obj.get("message") or {}
                content = msg.get("content")
                if isinstance(content, str):
                    txt = content.strip()
                elif isinstance(content, list):
                    txt = "\n".join(
                        str(b.get("text", ""))
                        for b in content
                        if isinstance(b, dict) and b.get("type") == "text"
                    ).strip()
                else:
                    txt = ""
                if not txt:
                    continue
                ts_ms = _iso_to_ms(obj.get("timestamp"), fallback_ms)
                updated_ms = max(updated_ms, ts_ms)
                messages.append(
                    {
                        "role": etype,
                        "provider": "claude" if etype == "assistant" else None,
                        "content": txt,
                        "created_at": ts_ms,
                    }
                )
    except Exception:
        return None

    if not messages:
        return None

    first_user = next((m["content"] for m in messages if m["role"] == "user"), messages[0]["content"])
    proj_name = Path(cwd).name if cwd else None
    return {
        "external_id": f"claude:{native_id}",
        "provider": "claude",
        "native_session_id": native_id,
        "title": derive_clean_title(first_user, "Claude Sohbeti"),
        "cwd": cwd,
        "project_name": proj_name,
        "updated_at": updated_ms,
        "messages": messages,
        "file_path": str(path),
    }


class ExternalHistoryScanner:
    """
    Bilgisayardaki Codex Desktop (state_5.sqlite + sessions), T3 Code (statev2.sqlite),
    Antigravity/Gemini CLI ve Claude Code üzerindeki tüm projeleri ve sohbetleri okur.
    """

    def __init__(self, home_dir: str | Path | None = None) -> None:
        self.home = Path(home_dir) if home_dir else Path(os.path.expanduser("~"))
        self._index_cache: dict[str, dict[str, Any]] = {}

    def discover_projects(self) -> list[dict[str, Any]]:
        """Codex, T3 Code ve Documents/ChatGPT altındaki tüm proje klasörlerini bulur."""
        projects_by_key: dict[str, dict[str, Any]] = {}

        def _add_proj(name: str, path: str | None, source: str) -> None:
            norm = normalize_win_path(path)
            clean_name = (name or "").strip() or (Path(norm).name if norm else "")
            if not clean_name:
                return
            key = (norm or clean_name).lower()
            if key not in projects_by_key:
                projects_by_key[key] = {"name": clean_name, "path": norm, "source": source}

        # 1. Codex state_5.sqlite projects
        codex_db = self.home / ".codex" / "state_5.sqlite"
        if codex_db.is_file():
            try:
                with closing(sqlite3.connect(str(codex_db))) as conn:
                    projs = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM projects").fetchall()}
                    roots: dict[str, str] = {}
                    for rr in conn.execute("SELECT * FROM project_roots").fetchall():
                        if len(rr) >= 3 and rr[0] not in roots:
                            roots[rr[0]] = rr[2]
                    for pid, pname in projs.items():
                        _add_proj(pname, roots.get(pid), "codex")
            except Exception:
                pass

        # 2. T3 Code statev2.sqlite projection_projects
        t3_db = self.home / ".t3" / "userdata" / "statev2.sqlite"
        if t3_db.is_file():
            try:
                with closing(sqlite3.connect(str(t3_db))) as conn:
                    conn.row_factory = sqlite3.Row
                    cols = {
                        r["name"]
                        for r in conn.execute("PRAGMA table_info(projection_projects)").fetchall()
                    }
                    title_col = "title" if "title" in cols else ("name" if "name" in cols else None)
                    root_col = "workspace_root" if "workspace_root" in cols else None
                    if title_col:
                        q = f"SELECT {title_col} AS name" + (
                            f", {root_col} AS path" if root_col else ", NULL AS path"
                        ) + " FROM projection_projects WHERE deleted_at IS NULL"
                        for r in conn.execute(q).fetchall():
                            _add_proj(r["name"], r["path"], "t3code")
            except Exception:
                pass

        # 3. Documents/ChatGPT workspace folders (if present)
        chatgpt_docs = self.home / "Documents" / "ChatGPT"
        if chatgpt_docs.is_dir():
            for sub in sorted(chatgpt_docs.iterdir()):
                if sub.is_dir() and not sub.name.startswith("."):
                    _add_proj(sub.name, str(sub), "folder")

        return list(projects_by_key.values())

    def _load_codex_sqlite_metadata(self) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """
        state_5.sqlite içinden gerçek sohbet başlıklarını (`name`), proje eşleşmelerini
        ve filtrelenecek alt-ajan/guardian_review kimliklerini döner.
        """
        meta_by_id: dict[str, dict[str, Any]] = {}
        ignored_ids: set[str] = set()
        codex_db = self.home / ".codex" / "state_5.sqlite"
        if not codex_db.is_file():
            return meta_by_id, ignored_ids

        try:
            with closing(sqlite3.connect(str(codex_db))) as conn:
                conn.row_factory = sqlite3.Row
                proj_names: dict[str, str] = {}
                proj_roots: dict[str, str] = {}
                for pr in conn.execute("SELECT id, name FROM projects").fetchall():
                    proj_names[pr[0]] = pr[1]
                for rr in conn.execute("SELECT * FROM project_roots").fetchall():
                    if len(rr) >= 3 and rr[2]:
                        norm = normalize_win_path(str(rr[2]))
                        if norm and rr[0] in proj_names:
                            proj_roots[norm.lower()] = proj_names[rr[0]]

                for row in conn.execute("SELECT * FROM threads").fetchall():
                    tid = str(row["id"])
                    tsrc = row["thread_source"] if "thread_source" in row.keys() else "user"
                    parent_id = (
                        row["attached_thread_parent_id"]
                        if "attached_thread_parent_id" in row.keys()
                        else None
                    )
                    # Skip internal guardian security checks and attached child sub-agents
                    if tsrc == "guardian_review" or parent_id:
                        ignored_ids.add(tid)
                        continue

                    cwd = normalize_win_path(row["cwd"])
                    pid = row["project_id"] if "project_id" in row.keys() else None
                    pname = proj_names.get(pid) if pid else None
                    if not pname and cwd:
                        for root_low, root_name in proj_roots.items():
                            if cwd.lower().startswith(root_low):
                                pname = root_name
                                break

                    custom_name = (row["name"] or "").strip() if "name" in row.keys() else ""
                    raw_title = (row["title"] or "").strip()
                    best_title = custom_name or (derive_clean_title(raw_title, "") if raw_title else "")

                    meta_by_id[tid] = {
                        "title": best_title or None,
                        "cwd": cwd,
                        "project_name": pname,
                        "rollout_path": row["rollout_path"],
                        "updated_at_ms": row["updated_at_ms"] or (int(row["updated_at"]) * 1000 if row["updated_at"] else None),
                        "is_user_thread": tsrc == "user" or bool(custom_name),
                    }
        except Exception:
            pass
        return meta_by_id, ignored_ids

    def _load_t3_titles_and_threads(self) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """T3 Code içindeki proje/başlık zenginleştirmelerini ve doğrudan T3 sohbetlerini okur."""
        codex_enrichment: dict[str, dict[str, Any]] = {}
        native_t3_sessions: list[dict[str, Any]] = []
        t3_db = self.home / ".t3" / "userdata" / "statev2.sqlite"
        if not t3_db.is_file():
            return codex_enrichment, native_t3_sessions

        try:
            with closing(sqlite3.connect(str(t3_db))) as conn:
                conn.row_factory = sqlite3.Row
                proj_map: dict[str, tuple[str, str | None]] = {}
                cols = {
                    r["name"]
                    for r in conn.execute("PRAGMA table_info(projection_projects)").fetchall()
                }
                t_col = "title" if "title" in cols else "name"
                r_col = "workspace_root" if "workspace_root" in cols else None
                for pr in conn.execute("SELECT * FROM projection_projects").fetchall():
                    proj_map[pr["project_id"] if "project_id" in pr.keys() else pr["id"]] = (
                        pr[t_col],
                        normalize_win_path(pr[r_col]) if r_col else None,
                    )

                for tr in conn.execute(
                    "SELECT * FROM orchestration_v2_projection_threads WHERE deleted_at IS NULL"
                ).fetchall():
                    tid = str(tr["thread_id"])
                    pid = tr["project_id"]
                    pname, proot = proj_map.get(pid, (None, None))
                    title = (tr["title"] or "").strip()
                    if tid.startswith("import:codex:"):
                        cx_id = tid.split("import:codex:", 1)[1]
                        codex_enrichment[cx_id] = {
                            "title": title,
                            "project_name": pname,
                            "cwd": proot,
                        }
                        # Also prepare fallback session in case Codex local .jsonl was deleted
                        msg_rows = conn.execute(
                            """
                            SELECT role, payload_json, search_text, created_at
                            FROM orchestration_v2_projection_messages
                            WHERE thread_id = ?
                            ORDER BY created_at ASC
                            """,
                            (tid,),
                        ).fetchall()
                        msgs = []
                        for mr in msg_rows:
                            role = "user" if mr["role"] == "user" else "assistant"
                            txt = (mr["search_text"] or "").strip()
                            if not txt and mr["payload_json"]:
                                try:
                                    pobj = json.loads(mr["payload_json"])
                                    txt = str(pobj.get("text") or pobj.get("content") or "").strip()
                                except Exception:
                                    txt = ""
                            if txt:
                                msgs.append(
                                    {
                                        "role": role,
                                        "provider": "codex" if role == "assistant" else None,
                                        "content": txt,
                                        "created_at": _iso_to_ms(mr["created_at"], 0),
                                    }
                                )
                        if msgs:
                            native_t3_sessions.append(
                                {
                                    "external_id": f"codex:{cx_id}",
                                    "provider": "codex",
                                    "native_session_id": cx_id,
                                    "title": title or derive_clean_title(msgs[0]["content"], "Codex Sohbeti"),
                                    "cwd": proot,
                                    "project_name": pname,
                                    "updated_at": _iso_to_ms(tr["updated_at"], 0),
                                    "messages": msgs,
                                    "file_path": str(t3_db),
                                }
                            )
                    else:
                        # Native T3 thread: extract messages
                        msg_rows = conn.execute(
                            """
                            SELECT role, payload_json, search_text, created_at
                            FROM orchestration_v2_projection_messages
                            WHERE thread_id = ?
                            ORDER BY created_at ASC
                            """,
                            (tid,),
                        ).fetchall()
                        msgs: list[dict[str, Any]] = []
                        prov_raw = str(tr["default_provider"] or "codex").lower()
                        prov = "claude" if "claude" in prov_raw else ("gemini" if "antigravity" in prov_raw or "gemini" in prov_raw else "codex")
                        for mr in msg_rows:
                            role = "user" if mr["role"] == "user" else "assistant"
                            txt = (mr["search_text"] or "").strip()
                            if not txt and mr["payload_json"]:
                                try:
                                    pobj = json.loads(mr["payload_json"])
                                    txt = str(pobj.get("text") or pobj.get("content") or "").strip()
                                except Exception:
                                    txt = ""
                            if txt:
                                msgs.append(
                                    {
                                        "role": role,
                                        "provider": prov if role == "assistant" else None,
                                        "content": txt,
                                        "created_at": _iso_to_ms(mr["created_at"], 0),
                                    }
                                )
                        if msgs:
                            native_t3_sessions.append(
                                {
                                    "external_id": f"t3:{tid}",
                                    "provider": prov,
                                    "native_session_id": tid,
                                    "title": title or derive_clean_title(msgs[0]["content"], "T3 Sohbeti"),
                                    "cwd": proot,
                                    "project_name": pname,
                                    "updated_at": _iso_to_ms(tr["updated_at"], 0),
                                    "messages": msgs,
                                    "file_path": str(t3_db),
                                }
                            )
        except Exception:
            pass
        return codex_enrichment, native_t3_sessions

    def scan_all(self, provider_filter: str | None = None, limit: int = 500) -> list[ExternalSessionSummary]:
        results: list[ExternalSessionSummary] = []
        self._index_cache.clear()

        codex_meta, codex_ignored = self._load_codex_sqlite_metadata()
        t3_enrich, native_t3 = self._load_t3_titles_and_threads()

        # 1. Codex (~/.codex/sessions & ~/.codex/archived_sessions)
        if not provider_filter or provider_filter == "codex":
            seen_codex_files: set[Path] = set()
            candidate_files: list[Path] = []

            for folder_name in ("sessions", "archived_sessions"):
                cdir = self.home / ".codex" / folder_name
                if cdir.is_dir():
                    candidate_files.extend(cdir.rglob("*.jsonl"))

            for m in codex_meta.values():
                rp = m.get("rollout_path")
                if rp and Path(rp).is_file():
                    candidate_files.append(Path(rp))

            for fp in candidate_files:
                resolved = fp.resolve()
                if resolved in seen_codex_files:
                    continue
                seen_codex_files.add(resolved)

                # Quick check against ignored IDs by filename suffix
                if any(ign in fp.name for ign in codex_ignored):
                    continue

                matched_id = next((cid for cid in codex_meta if cid in fp.name), None)
                meta = codex_meta.get(matched_id, {}) if matched_id else {}
                # If state_5.sqlite exists and marks this as a non-user automated exec run without title, skip noise
                if codex_meta and matched_id and not meta.get("is_user_thread"):
                    continue

                enrich = t3_enrich.get(matched_id or "", {})
                parsed = parse_codex_transcript(
                    fp,
                    override_title=meta.get("title") or enrich.get("title"),
                    override_cwd=meta.get("cwd") or enrich.get("cwd"),
                    project_name=meta.get("project_name") or enrich.get("project_name"),
                    override_updated_ms=meta.get("updated_at_ms"),
                )
                if parsed and parsed["native_session_id"] not in codex_ignored:
                    ext_id = parsed["external_id"]
                    if ext_id not in self._index_cache:
                        self._index_cache[ext_id] = parsed
                        results.append(self._to_summary(parsed))

        # 1b. Native T3 Code threads (and archived Codex threads still preserved in T3 DB)
        for t3_sess in native_t3:
            if t3_sess["external_id"] in self._index_cache:
                continue
            if not provider_filter or provider_filter == t3_sess["provider"]:
                self._index_cache[t3_sess["external_id"]] = t3_sess
                results.append(self._to_summary(t3_sess))

        # 2. Gemini / Antigravity (~/.gemini/antigravity/brain/* & ~/.gemini/tmp/*/chats/*.json)
        if not provider_filter or provider_filter == "gemini":
            brain_dir = self.home / ".gemini" / "antigravity" / "brain"
            if brain_dir.is_dir():
                dirs = [d for d in brain_dir.iterdir() if d.is_dir() and d.name != "tempmediaStorage"]
                dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
                for d in dirs:
                    parsed = parse_antigravity_transcript(d)
                    if parsed and not is_ignored_internal_session(parsed):
                        self._index_cache[parsed["external_id"]] = parsed
                        results.append(self._to_summary(parsed))

            gem_tmp = self.home / ".gemini" / "tmp"
            if gem_tmp.is_dir():
                for fp in sorted(gem_tmp.glob("*/chats/*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                    parsed = parse_gemini_cli_chat_json(fp)
                    if parsed and not is_ignored_internal_session(parsed) and parsed["external_id"] not in self._index_cache:
                        self._index_cache[parsed["external_id"]] = parsed
                        results.append(self._to_summary(parsed))

        # 3. Claude Code (~/.claude/projects/**/*.jsonl)
        if not provider_filter or provider_filter == "claude":
            claude_dir = self.home / ".claude" / "projects"
            if claude_dir.is_dir():
                for fp in sorted(claude_dir.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True):
                    parsed = parse_claude_transcript(fp)
                    if parsed and not is_ignored_internal_session(parsed):
                        self._index_cache[parsed["external_id"]] = parsed
                        results.append(self._to_summary(parsed))

        results.sort(key=lambda item: item.updated_at, reverse=True)
        return results[:limit]

    def get_external_session_detail(self, external_id: str) -> dict[str, Any] | None:
        if external_id not in self._index_cache:
            self.scan_all()
        return self._index_cache.get(external_id)

    def sync_all_into_db(self, db: HubDatabase) -> dict[str, int]:
        """
        Tüm yerel projeleri ve tüm geçmiş sohbetleri tek seferde birleşik SQLite
        veritabanına senkronize eder. Daha önce aktarılmış olanları tekrarlamaz,
        ancak proje adı / başlık zenginleştirmesi varsa günceller.
        """
        discovered_projects = self.discover_projects()
        for p in discovered_projects:
            if str(p.get("name") or "").strip().lower() == "chat_sandbox" or is_own_hub_sandbox_dir(p.get("path")):
                continue
            db.upsert_project(name=p["name"], path=p["path"], source=p["source"])

        summaries = self.scan_all(limit=500)
        imported_count = 0
        updated_count = 0

        for summ in summaries:
            detail = self._index_cache.get(summ.external_id)
            if not detail or is_ignored_internal_session(detail):
                continue
            cwd = detail.get("cwd")
            has_valid_cwd = bool(cwd and Path(cwd).is_dir() and not is_own_hub_sandbox_dir(cwd))
            proj_name = detail.get("project_name")
            if proj_name and str(proj_name).strip().lower() != "chat_sandbox":
                db.upsert_project(
                    name=proj_name,
                    path=cwd if has_valid_cwd else None,
                    source=detail["provider"],
                )
            elif str(proj_name or "").strip().lower() == "chat_sandbox":
                proj_name = None

            existing = db.get_thread_by_external_id(summ.external_id)
            if existing:
                patch: dict[str, Any] = {}
                if proj_name and not existing.project_name:
                    patch["project_name"] = proj_name
                if detail["title"] and (
                    existing.title.startswith("# Files mentioned")
                    or existing.title.startswith("The following is")
                ):
                    patch["title"] = detail["title"]
                if patch:
                    patch["updated_at"] = existing.updated_at
                    db.update_thread(existing.id, **patch)
                    updated_count += 1
                continue

            mode = "agent" if has_valid_cwd else "chat"
            msgs = detail["messages"]
            created_ms = msgs[0].get("created_at") or detail["updated_at"]
            thread = db.create_thread(
                title=detail["title"],
                mode=mode,
                project_path=cwd if has_valid_cwd else None,
                project_name=proj_name,
                active_provider=detail["provider"],
                handoff_strategy="auto",
                source_external_id=summ.external_id,
                created_at=created_ms,
                updated_at=detail["updated_at"],
            )

            last_msg = None
            for m in msgs:
                last_msg = db.add_message(
                    thread_id=thread.id,
                    role=m["role"],
                    content=m["content"],
                    provider=m.get("provider"),
                    created_at=m.get("created_at"),
                    preserve_thread_timestamp=True,
                )

            if last_msg and detail.get("native_session_id"):
                db.upsert_provider_session(
                    thread_id=thread.id,
                    provider=detail["provider"],
                    native_session_id=detail["native_session_id"],
                    last_synced_seq=last_msg.seq,
                )
            imported_count += 1

        return {
            "projects_synced": len(discovered_projects),
            "threads_imported": imported_count,
            "threads_updated": updated_count,
            "total_scanned": len(summaries),
        }

    @staticmethod
    def _to_summary(parsed: dict[str, Any]) -> ExternalSessionSummary:
        return ExternalSessionSummary(
            external_id=parsed["external_id"],
            provider=parsed["provider"],
            native_session_id=parsed["native_session_id"],
            title=parsed["title"],
            cwd=parsed.get("cwd"),
            project_name=parsed.get("project_name"),
            updated_at=parsed["updated_at"],
            message_count=len(parsed["messages"]),
            file_path=parsed["file_path"],
        )
