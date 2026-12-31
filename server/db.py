from __future__ import annotations

from contextlib import closing, contextmanager
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from server.types import (
    HandoffStrategy,
    Message,
    Project,
    ProviderId,
    ProviderSession,
    Thread,
    ThreadMode,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


class HubDatabase:
    def __init__(self, db_path: str | Path | None = None) -> None:
        base_dir = Path(__file__).resolve().parent.parent / "data"
        base_dir.mkdir(parents=True, exist_ok=True)
        (base_dir / "chat_sandbox").mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path) if db_path else (base_dir / "ai_hub.sqlite")
        self.chat_sandbox_dir = base_dir / "chat_sandbox"
        self._ensure_chat_sandbox_persona_files()
        self._init_schema()

    def _ensure_chat_sandbox_persona_files(self) -> None:
        """
        Sohbet Modunda (`mode == 'chat'`) çalışan CLI araçlarının kendilerini
        'Codex' veya 'kodlama ajanı' yerine doğrudan doğal Sohbet / Ders Çalışma
        asistanı (ChatGPT, Gemini, Claude) olarak konumlandırmasını sağlar.
        """
        chat_rule = (
            "# SOHBET VE ÇALIŞMA MODU TARZI\n\n"
            "- Kullanıcı şu an **Sohbet & Ders Çalışma** modundadır.\n"
            "- OpenAI modeliysen **ChatGPT**, Google modeliysen **Gemini**, Anthropic modeliysen **Claude** "
            "sohbet ve çalışma asistanı gibi doğal, sıcak, geniş, adım adım ve öğretici bir üslupla yanıt ver.\n"
            "- Kısa ve kuru kodlama ajanı cevapları yerine açıklayıcı, sezgisel ve örnekli anlatım yap.\n"
            "- Kullanıcının istediği araştırma, dosya/PDF inceleme, hesaplama ve analizlerde tam yetkinlikle yardımcı ol.\n"
        )
        for fname in ("AGENTS.md", "GEMINI.md", "CLAUDE.md"):
            target = self.chat_sandbox_dir / fname
            try:
                if not target.exists() or target.read_text(encoding="utf-8", errors="ignore") != chat_rule:
                    target.write_text(chat_rule, encoding="utf-8")
            except Exception:
                pass

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        raw_conn = sqlite3.connect(str(self.db_path))
        raw_conn.row_factory = sqlite3.Row
        raw_conn.execute("PRAGMA journal_mode=WAL;")
        raw_conn.execute("PRAGMA foreign_keys=ON;")
        with closing(raw_conn) as conn:
            with conn:
                yield conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    path TEXT,
                    source TEXT NOT NULL DEFAULT 'local',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK(mode IN ('chat', 'agent')),
                    project_path TEXT,
                    project_name TEXT,
                    active_provider TEXT NOT NULL,
                    handoff_strategy TEXT NOT NULL DEFAULT 'auto',
                    rolling_summary TEXT,
                    source_external_id TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    provider TEXT,
                    content TEXT NOT NULL,
                    tool_events_json TEXT,
                    modified_files_json TEXT,
                    handoff_meta_json TEXT,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_thread_seq
                    ON messages(thread_id, seq);

                CREATE TABLE IF NOT EXISTS provider_sessions (
                    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    native_session_id TEXT NOT NULL,
                    last_synced_seq INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (thread_id, provider)
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS autopilot_plans (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'awaiting_approval',
                    provider_order_json TEXT NOT NULL,
                    quota_threshold INTEGER NOT NULL DEFAULT 10,
                    quota_policy TEXT NOT NULL DEFAULT 'handoff',
                    enable_cross_review INTEGER NOT NULL DEFAULT 1,
                    approval_policy TEXT NOT NULL DEFAULT 'auto',
                    phases_json TEXT NOT NULL,
                    current_phase_idx INTEGER NOT NULL DEFAULT 0,
                    status_note TEXT,
                    wait_until_iso TEXT,
                    rework_count INTEGER NOT NULL DEFAULT 0,
                    summary_json TEXT,
                    attachments_json TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_autopilot_plans_thread
                    ON autopilot_plans(thread_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS team_runs (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    origin TEXT NOT NULL DEFAULT 'manual',
                    status TEXT NOT NULL DEFAULT 'running',
                    coordinator_provider TEXT NOT NULL DEFAULT 'claude',
                    coordinator_model TEXT,
                    coordinator_effort TEXT,
                    nodes_json TEXT NOT NULL,
                    edges_json TEXT NOT NULL,
                    final_message_id TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    finished_at INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_team_runs_thread
                    ON team_runs(thread_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                    content TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT,
                    reasoning_effort TEXT,
                    mode TEXT NOT NULL DEFAULT 'chat',
                    project_path TEXT,
                    handoff_strategy TEXT NOT NULL DEFAULT 'auto',
                    attachment_ids_json TEXT,
                    approval_policy TEXT NOT NULL DEFAULT 'auto',
                    multi_providers_json TEXT,
                    multi_models_json TEXT,
                    multi_efforts_json TEXT,
                    scheduled_for INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error TEXT,
                    created_at INTEGER NOT NULL,
                    executed_at INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_due
                    ON scheduled_tasks(status, scheduled_for);

                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'global',
                    project_name TEXT,
                    category TEXT NOT NULL DEFAULT 'fact',
                    content TEXT NOT NULL,
                    source_provider TEXT DEFAULT 'user',
                    source_thread_id TEXT,
                    source_message_id TEXT,
                    auto_extracted INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_memories_scope_proj
                    ON memories(scope, project_name, updated_at DESC);
                """
            )
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(threads)").fetchall()
            }
            if "project_name" not in cols:
                conn.execute("ALTER TABLE threads ADD COLUMN project_name TEXT;")
            if "active_model" not in cols:
                conn.execute("ALTER TABLE threads ADD COLUMN active_model TEXT;")
            if "reasoning_effort" not in cols:
                conn.execute("ALTER TABLE threads ADD COLUMN reasoning_effort TEXT;")
            if "compacted_after_seq" not in cols:
                conn.execute(
                    "ALTER TABLE threads ADD COLUMN compacted_after_seq INTEGER NOT NULL DEFAULT 0;"
                )
            if "pinned" not in cols:
                conn.execute(
                    "ALTER TABLE threads ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0;"
                )

            pcols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(projects)").fetchall()
            }
            if "custom_instructions" not in pcols:
                conn.execute("ALTER TABLE projects ADD COLUMN custom_instructions TEXT;")

            scols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(scheduled_tasks)").fetchall()
            }
            if "trigger_type" not in scols:
                conn.execute(
                    "ALTER TABLE scheduled_tasks ADD COLUMN trigger_type TEXT NOT NULL DEFAULT 'time';"
                )

            # Permanently remove internal chat_sandbox folder from visible projects & threads
            conn.execute(
                "DELETE FROM projects WHERE LOWER(name) = 'chat_sandbox' OR LOWER(COALESCE(path, '')) LIKE '%chat_sandbox%';"
            )
            conn.execute(
                """
                UPDATE threads
                SET project_name = NULL, project_path = NULL, mode = 'chat'
                WHERE LOWER(COALESCE(project_name, '')) = 'chat_sandbox'
                   OR LOWER(COALESCE(project_path, '')) LIKE '%chat_sandbox%';
                """
            )

            mcols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            if "model" not in mcols:
                conn.execute("ALTER TABLE messages ADD COLUMN model TEXT;")
            if "reasoning_effort" not in mcols:
                conn.execute("ALTER TABLE messages ADD COLUMN reasoning_effort TEXT;")
            if "attachments_json" not in mcols:
                conn.execute("ALTER TABLE messages ADD COLUMN attachments_json TEXT;")
            if "is_starred" not in mcols:
                conn.execute("ALTER TABLE messages ADD COLUMN is_starred INTEGER NOT NULL DEFAULT 0;")
            if "is_pinned" not in mcols:
                conn.execute("ALTER TABLE messages ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0;")

            apcols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(autopilot_plans)").fetchall()
            }
            if "attachments_json" not in apcols:
                conn.execute("ALTER TABLE autopilot_plans ADD COLUMN attachments_json TEXT;")

            # Full-Text Search (FTS5) index for instant cross-thread memory recall
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                        message_id UNINDEXED,
                        thread_id UNINDEXED,
                        role UNINDEXED,
                        content
                    );
                    """
                )
                fts_cnt = conn.execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0]
                msg_cnt = conn.execute("SELECT COUNT(*) FROM messages WHERE role IN ('user','assistant') AND LENGTH(content) > 0").fetchone()[0]
                if fts_cnt == 0 and msg_cnt > 0:
                    conn.execute(
                        """
                        INSERT INTO messages_fts (message_id, thread_id, role, content)
                        SELECT id, thread_id, role, content
                        FROM messages
                        WHERE role IN ('user', 'assistant') AND LENGTH(content) > 0;
                        """
                    )
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM settings WHERE key = ?", (key,)
            ).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value_json"])
            except Exception:
                return default

    def set_setting(self, key: str, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value_json) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                """,
                (key, payload),
            )

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------
    def upsert_project(
        self,
        name: str,
        path: str | None = None,
        source: str = "local",
    ) -> Project:
        clean_name = name.strip() or "Proje"
        clean_path = path.strip() if path and path.strip() else None
        now = _now_ms()
        with self._connect() as conn:
            if clean_path:
                row = conn.execute(
                    "SELECT * FROM projects WHERE LOWER(path) = LOWER(?)",
                    (clean_path,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM projects WHERE LOWER(name) = LOWER(?) AND path IS NULL",
                    (clean_name,),
                ).fetchone()
            if row:
                conn.execute(
                    "UPDATE projects SET name = ?, path = COALESCE(?, path) WHERE id = ?",
                    (clean_name, clean_path, row["id"]),
                )
                updated = conn.execute(
                    "SELECT * FROM projects WHERE id = ?", (row["id"],)
                ).fetchone()
                return Project(
                    id=updated["id"],
                    name=updated["name"],
                    path=updated["path"],
                    source=updated["source"],
                    custom_instructions=updated["custom_instructions"]
                    if "custom_instructions" in updated.keys()
                    else None,
                    created_at=updated["created_at"],
                )
            pid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO projects (id, name, path, source, custom_instructions, created_at) VALUES (?, ?, ?, ?, NULL, ?)",
                (pid, clean_name, clean_path, source, now),
            )
            return Project(
                id=pid,
                name=clean_name,
                path=clean_path,
                source=source,
                custom_instructions=None,
                created_at=now,
            )

    def get_project_by_name_or_path(
        self, name: str | None = None, path: str | None = None
    ) -> Project | None:
        with self._connect() as conn:
            row = None
            if path and path.strip():
                row = conn.execute(
                    "SELECT * FROM projects WHERE LOWER(path) = LOWER(?)",
                    (path.strip(),),
                ).fetchone()
            if not row and name and name.strip():
                row = conn.execute(
                    "SELECT * FROM projects WHERE LOWER(name) = LOWER(?)",
                    (name.strip(),),
                ).fetchone()
            if not row:
                return None
            return Project(
                id=row["id"],
                name=row["name"],
                path=row["path"],
                source=row["source"],
                custom_instructions=row["custom_instructions"]
                if "custom_instructions" in row.keys()
                else None,
                created_at=row["created_at"],
            )

    def get_project_by_source(self, source: str) -> Project | None:
        if not source or not source.strip():
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE source = ?",
                (source.strip(),),
            ).fetchone()
            if not row:
                return None
            return Project(
                id=row["id"],
                name=row["name"],
                path=row["path"],
                source=row["source"],
                custom_instructions=row["custom_instructions"]
                if "custom_instructions" in row.keys()
                else None,
                created_at=row["created_at"],
            )

    def update_project(self, project_id: str, **fields: Any) -> Project | None:
        allowed = {"name", "path", "custom_instructions"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return None
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [project_id]
        with self._connect() as conn:
            old = conn.execute("SELECT name, path FROM projects WHERE id = ?", (project_id,)).fetchone()
            conn.execute(f"UPDATE projects SET {set_clause} WHERE id = ?", params)
            if old and "name" in updates and updates["name"] and updates["name"] != old["name"]:
                same_name_others = conn.execute(
                    "SELECT COUNT(*) FROM projects WHERE LOWER(name) = LOWER(?) AND id != ?",
                    (old["name"], project_id),
                ).fetchone()[0]
                if same_name_others == 0:
                    conn.execute(
                        "UPDATE threads SET project_name = ? WHERE LOWER(project_name) = LOWER(?)",
                        (updates["name"], old["name"]),
                    )
                elif old["path"]:
                    conn.execute(
                        "UPDATE threads SET project_name = ? WHERE LOWER(project_name) = LOWER(?) AND LOWER(project_path) = LOWER(?)",
                        (updates["name"], old["name"], old["path"]),
                    )
                else:
                    conn.execute(
                        "UPDATE threads SET project_name = ? WHERE LOWER(project_name) = LOWER(?) AND (project_path IS NULL OR project_path = '')",
                        (updates["name"], old["name"]),
                    )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            if not row:
                return None
            return Project(
                id=row["id"],
                name=row["name"],
                path=row["path"],
                source=row["source"],
                custom_instructions=row["custom_instructions"]
                if "custom_instructions" in row.keys()
                else None,
                created_at=row["created_at"],
            )

    def delete_project(self, project_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT name, path FROM projects WHERE id = ?", (project_id,)).fetchone()
            if not row:
                return False
            same_name_others = conn.execute(
                "SELECT COUNT(*) FROM projects WHERE LOWER(name) = LOWER(?) AND id != ?",
                (row["name"], project_id),
            ).fetchone()[0]
            # If project name is unique, detach ALL threads with this name (including worktree & archive threads);
            # only narrow by project_path when another project shares the exact same name!
            if same_name_others == 0:
                conn.execute(
                    "UPDATE threads SET project_name = NULL, project_path = NULL WHERE LOWER(project_name) = LOWER(?)",
                    (row["name"],),
                )
            elif row["path"]:
                conn.execute(
                    "UPDATE threads SET project_name = NULL, project_path = NULL WHERE LOWER(project_name) = LOWER(?) AND LOWER(project_path) = LOWER(?)",
                    (row["name"], row["path"]),
                )
            else:
                conn.execute(
                    "UPDATE threads SET project_name = NULL, project_path = NULL WHERE LOWER(project_name) = LOWER(?) AND (project_path IS NULL OR project_path = '')",
                    (row["name"],),
                )
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return cur.rowcount > 0

    def list_projects(self) -> list[Project]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
            return [
                Project(
                    id=r["id"],
                    name=r["name"],
                    path=r["path"],
                    source=r["source"],
                    custom_instructions=r["custom_instructions"]
                    if "custom_instructions" in r.keys()
                    else None,
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Threads
    # ------------------------------------------------------------------
    def _row_to_thread(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        precomputed_stats: dict[str, tuple[int, list[str]]] | None = None,
    ) -> Thread:
        tid = row["id"]
        if precomputed_stats is not None:
            cnt, provs = precomputed_stats.get(tid, (0, []))
        else:
            p_rows = conn.execute(
                """
                SELECT DISTINCT provider FROM messages
                WHERE thread_id = ? AND provider IS NOT NULL
                ORDER BY seq ASC
                """,
                (tid,),
            ).fetchall()
            cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE thread_id = ?", (tid,)
            ).fetchone()
            cnt = int(cnt_row["cnt"]) if cnt_row else 0
            provs = [r["provider"] for r in p_rows if r["provider"]]
        proj_path = row["project_path"]
        proj_name = row["project_name"] if "project_name" in row.keys() else None
        if not proj_name and proj_path and "\\documents\\codex\\" not in proj_path.lower().replace("/", "\\"):
            proj_name = Path(proj_path).name or proj_path
        return Thread(
            id=tid,
            title=row["title"],
            mode=row["mode"],
            project_path=proj_path,
            project_name=proj_name,
            active_provider=row["active_provider"],
            active_model=row["active_model"] if "active_model" in row.keys() else None,
            reasoning_effort=row["reasoning_effort"] if "reasoning_effort" in row.keys() else None,
            handoff_strategy=row["handoff_strategy"],
            rolling_summary=row["rolling_summary"],
            compacted_after_seq=int(row["compacted_after_seq"] or 0)
            if "compacted_after_seq" in row.keys()
            else 0,
            pinned=bool(row["pinned"]) if "pinned" in row.keys() else False,
            source_external_id=row["source_external_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            providers_used=provs,
            message_count=cnt,
        )

    def fork_thread(
        self,
        source_thread_id: str,
        *,
        upto_seq: int | None = None,
        title: str | None = None,
    ) -> Thread | None:
        src = self.get_thread(source_thread_id)
        if not src:
            return None
        new_title = (title or "").strip() or f"{src.title} (Dal)"
        forked = self.create_thread(
            title=new_title,
            mode=src.mode,
            project_path=src.project_path,
            project_name=src.project_name,
            active_provider=src.active_provider,
            active_model=src.active_model,
            reasoning_effort=src.reasoning_effort,
            handoff_strategy=src.handoff_strategy,
        )
        msgs = self.list_messages(source_thread_id)
        for m in msgs:
            if upto_seq is not None and m.seq > upto_seq:
                break
            self.add_message(
                thread_id=forked.id,
                role=m.role,
                content=m.content,
                provider=m.provider,
                model=m.model,
                reasoning_effort=m.reasoning_effort,
                tool_events=m.tool_events,
                modified_files=m.modified_files,
                attachments=m.attachments,
                handoff_meta=m.handoff_meta,
                created_at=m.created_at,
            )
        if src.rolling_summary and (upto_seq is None or upto_seq >= src.compacted_after_seq):
            self.update_thread(
                forked.id,
                rolling_summary=src.rolling_summary,
                compacted_after_seq=src.compacted_after_seq,
            )
        return self.get_thread(forked.id)

    def create_thread(
        self,
        title: str = "Yeni Sohbet",
        mode: ThreadMode = "chat",
        project_path: str | None = None,
        project_name: str | None = None,
        active_provider: ProviderId = "gemini",
        active_model: str | None = None,
        reasoning_effort: str | None = None,
        handoff_strategy: HandoffStrategy = "auto",
        source_external_id: str | None = None,
        created_at: int | None = None,
        updated_at: int | None = None,
    ) -> Thread:
        tid = str(uuid.uuid4())
        now = _now_ms()
        c_at = created_at if created_at is not None else now
        u_at = updated_at if updated_at is not None else c_at
        clean_path = project_path.strip() if project_path else None
        clean_pname = (project_name.strip() if project_name else None) or (
            Path(clean_path).name if clean_path else None
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO threads (
                    id, title, mode, project_path, project_name, active_provider,
                    active_model, reasoning_effort,
                    handoff_strategy, rolling_summary, source_external_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                """,
                (
                    tid,
                    title.strip() or "Yeni Sohbet",
                    mode,
                    clean_path,
                    clean_pname,
                    active_provider,
                    active_model,
                    reasoning_effort,
                    handoff_strategy,
                    source_external_id,
                    c_at,
                    u_at,
                ),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
            return self._row_to_thread(conn, row)

    def get_thread(self, thread_id: str) -> Thread | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            return self._row_to_thread(conn, row) if row else None

    def get_thread_by_external_id(self, source_external_id: str) -> Thread | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM threads WHERE source_external_id = ?",
                (source_external_id,),
            ).fetchone()
            return self._row_to_thread(conn, row) if row else None

    def list_threads(self, search: str | None = None) -> list[Thread]:
        with self._connect() as conn:
            if search and search.strip():
                raw_q = search.strip()
                like_q = f"%{raw_q}%"
                rows = None
                # Prefer indexed FTS5 search over full-table LIKE scan
                tokens = [t for t in re.findall(r"[\wçğıöşüÇĞİÖŞÜ]+", raw_q) if len(t) >= 2]
                if tokens:
                    fts_expr = " AND ".join(f'"{t}"*' for t in tokens[:6])
                    try:
                        rows = conn.execute(
                            """
                            SELECT t.* FROM threads t
                            WHERE t.title LIKE ?
                               OR t.project_name LIKE ?
                               OR t.id IN (
                                   SELECT DISTINCT thread_id FROM messages_fts
                                   WHERE messages_fts MATCH ?
                               )
                            ORDER BY t.updated_at DESC
                            """,
                            (like_q, like_q, fts_expr),
                        ).fetchall()
                    except Exception:
                        rows = None
                if rows is None:
                    rows = conn.execute(
                        """
                        SELECT DISTINCT t.* FROM threads t
                        LEFT JOIN messages m ON m.thread_id = t.id
                        WHERE t.title LIKE ? OR t.project_name LIKE ? OR m.content LIKE ?
                        ORDER BY t.updated_at DESC
                        """,
                        (like_q, like_q, like_q),
                    ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM threads ORDER BY updated_at DESC"
                ).fetchall()

            # Single aggregated stats query eliminates 2N+1 per-thread SQL queries
            stats_rows = conn.execute(
                """
                SELECT thread_id, COUNT(*) AS cnt, GROUP_CONCAT(DISTINCT provider) AS provs
                FROM messages
                GROUP BY thread_id
                """
            ).fetchall()
            precomputed: dict[str, tuple[int, list[str]]] = {}
            for sr in stats_rows:
                raw_provs = sr["provs"] or ""
                provs = [p for p in raw_provs.split(",") if p]
                precomputed[sr["thread_id"]] = (int(sr["cnt"] or 0), provs)

            return [self._row_to_thread(conn, r, precomputed_stats=precomputed) for r in rows]

    def update_thread(self, thread_id: str, **fields: Any) -> Thread | None:
        allowed = {
            "title",
            "mode",
            "project_path",
            "project_name",
            "active_provider",
            "active_model",
            "reasoning_effort",
            "handoff_strategy",
            "rolling_summary",
            "compacted_after_seq",
            "pinned",
            "updated_at",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_thread(thread_id)
        if "updated_at" not in updates:
            updates["updated_at"] = _now_ms()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [thread_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE threads SET {set_clause} WHERE id = ?", params)
            row = conn.execute(
                "SELECT * FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            return self._row_to_thread(conn, row) if row else None

    def delete_thread(self, thread_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM threads WHERE id = ?", (thread_id,))
            if cur.rowcount > 0:
                try:
                    conn.execute("DELETE FROM messages_fts WHERE thread_id = ?", (thread_id,))
                except Exception:
                    pass
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------
    def _row_to_message(self, row: sqlite3.Row) -> Message:
        def _loads(raw: str | None, fallback: Any) -> Any:
            if not raw:
                return fallback
            try:
                return json.loads(raw)
            except Exception:
                return fallback

        return Message(
            id=row["id"],
            thread_id=row["thread_id"],
            seq=row["seq"],
            role=row["role"],
            provider=row["provider"],
            content=row["content"],
            model=row["model"] if "model" in row.keys() else None,
            reasoning_effort=row["reasoning_effort"] if "reasoning_effort" in row.keys() else None,
            tool_events=_loads(row["tool_events_json"], []),
            modified_files=_loads(row["modified_files_json"], []),
            attachments=_loads(
                row["attachments_json"] if "attachments_json" in row.keys() else None, []
            ),
            handoff_meta=_loads(row["handoff_meta_json"], None),
            is_starred=bool(row["is_starred"]) if "is_starred" in row.keys() else False,
            is_pinned=bool(row["is_pinned"]) if "is_pinned" in row.keys() else False,
            created_at=row["created_at"],
        )

    def add_message(
        self,
        thread_id: str,
        role: str,
        content: str,
        provider: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        modified_files: list[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        handoff_meta: dict[str, Any] | None = None,
        created_at: int | None = None,
        preserve_thread_timestamp: bool = False,
    ) -> Message:
        mid = str(uuid.uuid4())
        now = created_at if created_at is not None else _now_ms()
        with self._connect() as conn:
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM messages WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            next_seq = int(seq_row["max_seq"]) + 1
            conn.execute(
                """
                INSERT INTO messages (
                    id, thread_id, seq, role, provider, model, reasoning_effort, content,
                    tool_events_json, modified_files_json, attachments_json, handoff_meta_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    thread_id,
                    next_seq,
                    role,
                    provider,
                    model,
                    reasoning_effort,
                    content,
                    json.dumps(tool_events or [], ensure_ascii=False),
                    json.dumps(modified_files or [], ensure_ascii=False),
                    json.dumps(attachments or [], ensure_ascii=False),
                    json.dumps(handoff_meta, ensure_ascii=False)
                    if handoff_meta is not None
                    else None,
                    now,
                ),
            )
            if not preserve_thread_timestamp:
                # Auto-title new thread from first user prompt
                if role == "user" and next_seq == 1:
                    t_row = conn.execute(
                        "SELECT title FROM threads WHERE id = ?", (thread_id,)
                    ).fetchone()
                    if t_row and t_row["title"] in ("Yeni Sohbet", "New Chat", ""):
                        first_line = content.strip().splitlines()[0] if content.strip() else "Yeni Sohbet"
                        auto_title = first_line[:60] + ("…" if len(first_line) > 60 else "")
                        conn.execute(
                            "UPDATE threads SET title = ?, updated_at = ? WHERE id = ?",
                            (auto_title, now, thread_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE threads SET updated_at = ? WHERE id = ?",
                            (now, thread_id),
                        )
                else:
                    conn.execute(
                        "UPDATE threads SET updated_at = ? WHERE id = ?",
                        (now, thread_id),
                    )

            if role in ("user", "assistant") and content:
                try:
                    conn.execute(
                        "INSERT INTO messages_fts (message_id, thread_id, role, content) VALUES (?, ?, ?, ?)",
                        (mid, thread_id, role, content),
                    )
                except Exception:
                    pass
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
            return self._row_to_message(row)

    def update_message(
        self,
        message_id: str,
        content: str | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        modified_files: list[str] | None = None,
        handoff_meta: dict[str, Any] | None = None,
        is_starred: bool | None = None,
        is_pinned: bool | None = None,
        created_at: int | None = None,
    ) -> Message | None:
        fields: dict[str, Any] = {}
        if content is not None:
            fields["content"] = content
        if tool_events is not None:
            fields["tool_events_json"] = json.dumps(tool_events, ensure_ascii=False)
        if modified_files is not None:
            fields["modified_files_json"] = json.dumps(modified_files, ensure_ascii=False)
        if handoff_meta is not None:
            fields["handoff_meta_json"] = json.dumps(handoff_meta, ensure_ascii=False)
        if is_starred is not None:
            fields["is_starred"] = 1 if is_starred else 0
        if is_pinned is not None:
            fields["is_pinned"] = 1 if is_pinned else 0
        if created_at is not None:
            fields["created_at"] = int(created_at)
        if not fields:
            return None
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        params = list(fields.values()) + [message_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE messages SET {set_clause} WHERE id = ?", params)
            row = conn.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
            if row and content is not None and row["role"] in ("user", "assistant"):
                try:
                    conn.execute("DELETE FROM messages_fts WHERE message_id = ?", (message_id,))
                    if content:
                        conn.execute(
                            "INSERT INTO messages_fts (message_id, thread_id, role, content) VALUES (?, ?, ?, ?)",
                            (message_id, row["thread_id"], row["role"], content),
                        )
                except Exception:
                    pass
            return self._row_to_message(row) if row else None

    def list_messages(self, thread_id: str) -> list[Message]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE thread_id = ? ORDER BY seq ASC",
                (thread_id,),
            ).fetchall()
            return [self._row_to_message(r) for r in rows]

    def delete_message(self, thread_id: str, message_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM messages WHERE thread_id = ? AND id = ?",
                (thread_id, message_id),
            )
            deleted = cur.rowcount > 0
            if deleted:
                try:
                    conn.execute("DELETE FROM messages_fts WHERE message_id = ?", (message_id,))
                except Exception:
                    pass
                # Invalidate cached native CLI sessions so --resume models genuinely forget
                # the deleted message and rebuild clean context from remaining messages!
                conn.execute(
                    "DELETE FROM provider_sessions WHERE thread_id = ?",
                    (thread_id,),
                )
            return deleted

    def backup_database_if_needed(self, keep_days: int = 7) -> Path | None:
        """Günde 1 kez WAL-güvenli online SQLite yedeği alır ve son `keep_days` yedeği saklar."""
        from datetime import datetime as _dt

        if not self.db_path.exists():
            return None
        backup_dir = self.db_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.now().strftime("%Y-%m-%d")
        dest = backup_dir / f"ai_hub_{stamp}.sqlite"
        if not dest.exists():
            tmp_dest = backup_dir / f".tmp_ai_hub_{stamp}_{uuid.uuid4().hex[:6]}.sqlite"
            src_conn = None
            dst_conn = None
            try:
                src_conn = sqlite3.connect(str(self.db_path), timeout=30.0)
                dst_conn = sqlite3.connect(str(tmp_dest))
                src_conn.backup(dst_conn)
            except Exception:
                if dst_conn is not None:
                    try:
                        dst_conn.close()
                    except Exception:
                        pass
                    dst_conn = None
                tmp_dest.unlink(missing_ok=True)
                return None
            finally:
                if dst_conn is not None:
                    try:
                        dst_conn.close()
                    except Exception:
                        pass
                if src_conn is not None:
                    try:
                        src_conn.close()
                    except Exception:
                        pass
            try:
                tmp_dest.replace(dest)
            except Exception:
                tmp_dest.unlink(missing_ok=True)
                return None

        # Prune older daily backups beyond keep_days
        try:
            existing = sorted(backup_dir.glob("ai_hub_*.sqlite"), reverse=True)
            for old_b in existing[max(1, int(keep_days)):]:
                old_b.unlink(missing_ok=True)
        except Exception:
            pass
        return dest

    # ------------------------------------------------------------------
    # Provider Native Sessions (for same-provider --resume & delta tracking)
    # ------------------------------------------------------------------
    def get_provider_session(
        self, thread_id: str, provider: str
    ) -> ProviderSession | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM provider_sessions
                WHERE thread_id = ? AND provider = ?
                """,
                (thread_id, provider),
            ).fetchone()
            if not row:
                return None
            return ProviderSession(
                thread_id=row["thread_id"],
                provider=row["provider"],
                native_session_id=row["native_session_id"],
                last_synced_seq=row["last_synced_seq"],
            )

    def upsert_provider_session(
        self,
        thread_id: str,
        provider: str,
        native_session_id: str,
        last_synced_seq: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_sessions (
                    thread_id, provider, native_session_id, last_synced_seq
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(thread_id, provider) DO UPDATE SET
                    native_session_id = excluded.native_session_id,
                    last_synced_seq = excluded.last_synced_seq
                """,
                (thread_id, provider, native_session_id, last_synced_seq),
            )

    def clear_provider_session(self, thread_id: str, provider: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM provider_sessions WHERE thread_id = ? AND provider = ?",
                (thread_id, provider),
            )

    def clear_all_provider_sessions(self, thread_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM provider_sessions WHERE thread_id = ?",
                (thread_id,),
            )

    # ------------------------------------------------------------------
    # Autopilot Plans (Planla ve Faz Faz Yürüt — persistent across restarts)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_autopilot_plan(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "thread_id": row["thread_id"],
            "goal": row["goal"],
            "status": row["status"],
            "provider_order": json.loads(row["provider_order_json"] or "[]"),
            "quota_threshold": int(row["quota_threshold"] if row["quota_threshold"] is not None else 10),
            "quota_policy": row["quota_policy"] or "handoff",
            "enable_cross_review": bool(row["enable_cross_review"]),
            "approval_policy": row["approval_policy"] or "auto",
            "phases": json.loads(row["phases_json"] or "[]"),
            "current_phase_idx": int(row["current_phase_idx"] or 0),
            "status_note": row["status_note"] or "",
            "wait_until_iso": row["wait_until_iso"],
            "rework_count": int(row["rework_count"] or 0),
            "summary": json.loads(row["summary_json"]) if row["summary_json"] else None,
            "attachments": json.loads(row["attachments_json"])
            if ("attachments_json" in row.keys() and row["attachments_json"])
            else [],
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def create_autopilot_plan(
        self,
        thread_id: str,
        goal: str,
        provider_order: list[str],
        phases: list[dict[str, Any]],
        quota_threshold: int = 10,
        quota_policy: str = "handoff",
        enable_cross_review: bool = True,
        approval_policy: str = "auto",
        status: str = "awaiting_approval",
        status_note: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        plan_id = str(uuid.uuid4())
        now = _now_ms()
        att_json = json.dumps(attachments, ensure_ascii=False) if attachments else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO autopilot_plans (
                    id, thread_id, goal, status, provider_order_json,
                    quota_threshold, quota_policy, enable_cross_review,
                    approval_policy, phases_json, current_phase_idx,
                    status_note, wait_until_iso, rework_count, summary_json,
                    attachments_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, 0, NULL, ?, ?, ?)
                """,
                (
                    plan_id,
                    thread_id,
                    goal,
                    status,
                    json.dumps(provider_order, ensure_ascii=False),
                    int(quota_threshold),
                    quota_policy,
                    1 if enable_cross_review else 0,
                    approval_policy,
                    json.dumps(phases, ensure_ascii=False),
                    status_note,
                    att_json,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM autopilot_plans WHERE id = ?", (plan_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_autopilot_plan(row)

    def get_autopilot_plan(self, plan_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM autopilot_plans WHERE id = ?", (plan_id,)
            ).fetchone()
            return self._row_to_autopilot_plan(row) if row else None

    def get_latest_autopilot_plan(self, thread_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM autopilot_plans
                WHERE thread_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (thread_id,),
            ).fetchone()
            return self._row_to_autopilot_plan(row) if row else None

    def update_autopilot_plan(
        self, plan_id: str, **fields: Any
    ) -> dict[str, Any] | None:
        mapping = {
            "goal": "goal",
            "status": "status",
            "provider_order": "provider_order_json",
            "quota_threshold": "quota_threshold",
            "quota_policy": "quota_policy",
            "enable_cross_review": "enable_cross_review",
            "approval_policy": "approval_policy",
            "phases": "phases_json",
            "current_phase_idx": "current_phase_idx",
            "status_note": "status_note",
            "wait_until_iso": "wait_until_iso",
            "rework_count": "rework_count",
            "summary": "summary_json",
            "attachments": "attachments_json",
        }
        cols: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            col = mapping.get(k)
            if not col:
                continue
            if col.endswith("_json"):
                vals.append(json.dumps(v, ensure_ascii=False) if v is not None else None)
            elif col == "enable_cross_review":
                vals.append(1 if v else 0)
            else:
                vals.append(v)
            cols.append(f"{col} = ?")
        if not cols:
            return self.get_autopilot_plan(plan_id)
        cols.append("updated_at = ?")
        vals.append(_now_ms())
        vals.append(plan_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE autopilot_plans SET {', '.join(cols)} WHERE id = ?",
                tuple(vals),
            )
            row = conn.execute(
                "SELECT * FROM autopilot_plans WHERE id = ?", (plan_id,)
            ).fetchone()
            return self._row_to_autopilot_plan(row) if row else None

    def delete_autopilot_plan(self, plan_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM autopilot_plans WHERE id = ?", (plan_id,))
            return cur.rowcount > 0

    def list_autopilot_plans(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM autopilot_plans WHERE status = ? ORDER BY updated_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM autopilot_plans ORDER BY updated_at DESC"
                ).fetchall()
            return [self._row_to_autopilot_plan(r) for r in rows]

    def recover_interrupted_autopilot_plans(self) -> list[dict[str, Any]]:
        """Sunucu yeniden başladığında `running` / `waiting_quota` kalmış Otopilot planlarını güvenle duraklatır."""
        recovered: list[dict[str, Any]] = []
        for st in ("running", "waiting_quota"):
            for plan in self.list_autopilot_plans(status=st):
                phases = plan.get("phases") or []
                idx = int(plan.get("current_phase_idx") or 0)
                phase_title = ""
                if 0 <= idx < len(phases):
                    phase_title = str(phases[idx].get("title") or f"Faz {idx + 1}")
                    if phases[idx].get("status") == "running":
                        phases[idx]["status"] = "pending"
                note = (
                    f"⚠️ Yarım kalan çalışma tespit edildi (sunucu yeniden başlatıldı"
                    + (f" — yarım kalan adım: {phase_title}" if phase_title else "")
                    + "). 'Devam Et' ile kaldığı fazdan sürdürebilirsiniz."
                )
                updated = self.update_autopilot_plan(
                    plan["id"],
                    status="paused",
                    phases=phases,
                    status_note=note,
                )
                if updated:
                    recovered.append(updated)
        return recovered

    # ------------------------------------------------------------------
    # Scheduled Tasks (Zamanlamalı Görevler — persistent across restarts)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_scheduled_task(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "thread_id": row["thread_id"],
            "content": row["content"],
            "provider": row["provider"],
            "model": row["model"],
            "reasoning_effort": row["reasoning_effort"],
            "mode": row["mode"] or "chat",
            "project_path": row["project_path"],
            "handoff_strategy": row["handoff_strategy"] or "auto",
            "attachment_ids": json.loads(row["attachment_ids_json"])
            if row["attachment_ids_json"]
            else [],
            "approval_policy": row["approval_policy"] or "auto",
            "multi_providers": json.loads(row["multi_providers_json"])
            if row["multi_providers_json"]
            else [],
            "multi_models": json.loads(row["multi_models_json"])
            if row["multi_models_json"]
            else {},
            "multi_efforts": json.loads(row["multi_efforts_json"])
            if row["multi_efforts_json"]
            else {},
            "scheduled_for": int(row["scheduled_for"]),
            "trigger_type": row["trigger_type"] if "trigger_type" in row.keys() and row["trigger_type"] else "time",
            "status": row["status"] or "pending",
            "error": row["error"],
            "created_at": int(row["created_at"]),
            "executed_at": int(row["executed_at"]) if row["executed_at"] else None,
        }

    def create_scheduled_task(
        self,
        thread_id: str,
        content: str,
        provider: str,
        scheduled_for: int,
        model: str | None = None,
        reasoning_effort: str | None = None,
        mode: str = "chat",
        project_path: str | None = None,
        handoff_strategy: str = "auto",
        attachment_ids: list[str] | None = None,
        approval_policy: str = "auto",
        multi_providers: list[str] | None = None,
        multi_models: dict[str, str] | None = None,
        multi_efforts: dict[str, str | None] | None = None,
        trigger_type: str = "time",
    ) -> dict[str, Any]:
        task_id = str(uuid.uuid4())
        now = _now_ms()
        trig = "on_pc_online" if str(trigger_type or "").strip() == "on_pc_online" else "time"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scheduled_tasks (
                    id, thread_id, content, provider, model, reasoning_effort,
                    mode, project_path, handoff_strategy, attachment_ids_json,
                    approval_policy, multi_providers_json, multi_models_json,
                    multi_efforts_json, scheduled_for, trigger_type, status, error, created_at, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, NULL)
                """,
                (
                    task_id,
                    thread_id,
                    content,
                    provider,
                    model,
                    reasoning_effort,
                    mode,
                    project_path,
                    handoff_strategy,
                    json.dumps(attachment_ids, ensure_ascii=False) if attachment_ids else None,
                    approval_policy,
                    json.dumps(multi_providers, ensure_ascii=False) if multi_providers else None,
                    json.dumps(multi_models, ensure_ascii=False) if multi_models else None,
                    json.dumps(multi_efforts, ensure_ascii=False) if multi_efforts else None,
                    int(scheduled_for),
                    trig,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_scheduled_task(row)

    def list_scheduled_tasks(
        self,
        thread_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if thread_id:
            clauses.append("thread_id = ?")
            params.append(thread_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM scheduled_tasks {where} ORDER BY scheduled_for ASC",
                tuple(params),
            ).fetchall()
            return [self._row_to_scheduled_task(r) for r in rows]

    def get_scheduled_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return self._row_to_scheduled_task(row) if row else None

    def update_scheduled_task(
        self, task_id: str, **fields: Any
    ) -> dict[str, Any] | None:
        allowed = {"status", "error", "executed_at", "scheduled_for", "content"}
        cols: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            cols.append(f"{k} = ?")
            vals.append(v)
        if not cols:
            return self.get_scheduled_task(task_id)
        vals.append(task_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE scheduled_tasks SET {', '.join(cols)} WHERE id = ?",
                tuple(vals),
            )
            row = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return self._row_to_scheduled_task(row) if row else None

    def delete_scheduled_task(self, task_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM scheduled_tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Shared Cross-AI Memory & FTS5 Past-Chat Recall (v1.6.0)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_memory(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "scope": row["scope"] or "global",
            "project_name": row["project_name"],
            "category": row["category"] or "fact",
            "content": row["content"],
            "source_provider": row["source_provider"] or "user",
            "source_thread_id": row["source_thread_id"],
            "source_message_id": row["source_message_id"],
            "auto_extracted": bool(row["auto_extracted"]),
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def list_memories(
        self,
        scope: str | None = None,
        project_name: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope in ("global", "project"):
            clauses.append("scope = ?")
            params.append(scope)
        if project_name is not None:
            clauses.append("LOWER(COALESCE(project_name, '')) = LOWER(?)")
            params.append(project_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM memories {where} ORDER BY updated_at DESC",
                tuple(params),
            ).fetchall()
            return [self._row_to_memory(r) for r in rows]

    def add_memory(
        self,
        content: str,
        scope: str = "global",
        project_name: str | None = None,
        category: str = "fact",
        source_provider: str = "user",
        source_thread_id: str | None = None,
        source_message_id: str | None = None,
        auto_extracted: bool = False,
    ) -> dict[str, Any] | None:
        clean = " ".join(str(content or "").strip().split())
        if len(clean) < 4:
            return None
        clean = clean[:500]
        clean_scope = "project" if (scope == "project" and project_name) else "global"
        clean_proj = str(project_name).strip() if clean_scope == "project" and project_name else None
        clean_cat = category if category in ("profile", "preference", "decision", "fact", "rule") else "fact"

        # Deduplicate against existing memories in same scope/project
        existing = self.list_memories(
            scope=clean_scope,
            project_name=clean_proj if clean_scope == "project" else None,
        )
        norm_new = clean.lower()
        new_words = {w for w in norm_new.split() if len(w) >= 3}
        new_nums = re.findall(r"\d+(?:[.,]\d+)*", norm_new)
        for ex in existing:
            norm_ex = str(ex["content"] or "").lower()
            if norm_new == norm_ex:
                return None
            ex_nums = re.findall(r"\d+(?:[.,]\d+)*", norm_ex)
            # Different version/numeric values (e.g. v1.8.7 vs v1.8.8, 2.45 GHz vs 3.5 GHz) are NOT duplicates!
            if new_nums != ex_nums:
                continue
            if norm_new in norm_ex or norm_ex in norm_new:
                return None
            ex_words = {w for w in norm_ex.split() if len(w) >= 3}
            if new_words and ex_words:
                overlap = len(new_words & ex_words) / max(1, min(len(new_words), len(ex_words)))
                if overlap >= 0.8:
                    return None

        mid = str(uuid.uuid4())
        now = _now_ms()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO memories (
                    id, scope, project_name, category, content,
                    source_provider, source_thread_id, source_message_id,
                    auto_extracted, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    clean_scope,
                    clean_proj,
                    clean_cat,
                    clean,
                    source_provider or "user",
                    source_thread_id,
                    source_message_id,
                    1 if auto_extracted else 0,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (mid,)).fetchone()
            return self._row_to_memory(row) if row else None

    def update_memory(
        self,
        memory_id: str,
        content: str | None = None,
        scope: str | None = None,
        project_name: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any] | None:
        fields: dict[str, Any] = {}
        if content is not None and str(content).strip():
            fields["content"] = " ".join(str(content).strip().split())[:500]
        if scope in ("global", "project"):
            fields["scope"] = scope
            if scope == "global":
                fields["project_name"] = None
        if project_name is not None and fields.get("scope") != "global":
            fields["project_name"] = str(project_name).strip() or None
        if category in ("profile", "preference", "decision", "fact", "rule"):
            fields["category"] = category
        if not fields:
            return None
        fields["updated_at"] = _now_ms()
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        params = list(fields.values()) + [memory_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE memories SET {set_clause} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            return self._row_to_memory(row) if row else None

    def delete_memory(self, memory_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    def search_messages_fts(
        self,
        terms: list[str],
        exclude_thread_id: str | None = None,
        prefer_project_name: str | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """SQLite FTS5 ile diğer sohbetlerde en alakalı geçmiş mesaj pasajlarını milisaniyeler içinde bulur."""
        clean_terms = [t.replace('"', "").strip() for t in terms if len(t.strip()) >= 3]
        if not clean_terms:
            return []
        fts_query = " OR ".join(f'"{t}"' for t in clean_terms[:8])
        with self._connect() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT
                        f.message_id,
                        f.thread_id,
                        f.role,
                        f.content,
                        bm25(messages_fts) AS rank,
                        t.title AS thread_title,
                        t.project_name AS project_name,
                        m.provider AS provider,
                        m.created_at AS created_at
                    FROM messages_fts f
                    JOIN threads t ON t.id = f.thread_id
                    LEFT JOIN messages m ON m.id = f.message_id
                    WHERE messages_fts MATCH ?
                      AND (? IS NULL OR f.thread_id != ?)
                    ORDER BY
                        CASE WHEN ? IS NOT NULL AND LOWER(COALESCE(t.project_name, '')) = LOWER(?) THEN 0 ELSE 1 END,
                        rank ASC
                    LIMIT ?
                    """,
                    (
                        fts_query,
                        exclude_thread_id,
                        exclude_thread_id,
                        prefer_project_name,
                        prefer_project_name,
                        max(1, min(limit * 3, 18)),
                    ),
                ).fetchall()
            except Exception:
                return []

        # Deduplicate per thread (at most 1 best excerpt per past thread)
        seen_threads: set[str] = set()
        results: list[dict[str, Any]] = []
        for r in rows:
            tid = r["thread_id"]
            if tid in seen_threads:
                continue
            seen_threads.add(tid)
            results.append(
                {
                    "message_id": r["message_id"],
                    "thread_id": tid,
                    "thread_title": r["thread_title"] or "Geçmiş Sohbet",
                    "project_name": r["project_name"],
                    "role": r["role"],
                    "provider": r["provider"],
                    "content": r["content"] or "",
                    "created_at": r["created_at"] or 0,
                }
            )
            if len(results) >= limit:
                break
        return results

    # ------------------------------------------------------------------
    # Multi-Agent Team Workflow Runs (Live Branch Graph)
    # ------------------------------------------------------------------
    def _row_to_team_run(self, r: sqlite3.Row) -> dict[str, Any]:
        try:
            nodes = json.loads(r["nodes_json"] or "[]")
        except Exception:
            nodes = []
        try:
            edges = json.loads(r["edges_json"] or "[]")
        except Exception:
            edges = []
        return {
            "id": r["id"],
            "thread_id": r["thread_id"],
            "title": r["title"],
            "goal": r["goal"],
            "origin": r["origin"] or "manual",
            "status": r["status"],
            "coordinator_provider": r["coordinator_provider"] or "claude",
            "coordinator_model": r["coordinator_model"],
            "coordinator_effort": r["coordinator_effort"],
            "nodes": nodes if isinstance(nodes, list) else [],
            "edges": edges if isinstance(edges, list) else [],
            "final_message_id": r["final_message_id"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "finished_at": r["finished_at"],
        }

    def create_team_run(
        self,
        thread_id: str,
        title: str,
        goal: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        origin: str = "manual",
        coordinator_provider: str = "claude",
        coordinator_model: str | None = None,
        coordinator_effort: str | None = None,
        final_message_id: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        now = _now_ms()
        rid = run_id or str(uuid.uuid4())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO team_runs (
                    id, thread_id, title, goal, origin, status,
                    coordinator_provider, coordinator_model, coordinator_effort,
                    nodes_json, edges_json, final_message_id,
                    created_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    rid,
                    thread_id,
                    (title or "Agent Ekibi")[:160],
                    goal,
                    origin,
                    coordinator_provider,
                    coordinator_model,
                    coordinator_effort,
                    json.dumps(nodes, ensure_ascii=False),
                    json.dumps(edges, ensure_ascii=False),
                    final_message_id,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM team_runs WHERE id = ?", (rid,)).fetchone()
        return self._row_to_team_run(row)

    def get_team_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM team_runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_team_run(row) if row else None

    def list_team_runs(self, thread_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM team_runs WHERE thread_id = ? ORDER BY created_at DESC LIMIT ?",
                (thread_id, max(1, min(limit, 50))),
            ).fetchall()
        return [self._row_to_team_run(r) for r in rows]

    def update_team_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        nodes: list[dict[str, Any]] | None = None,
        edges: list[dict[str, Any]] | None = None,
        final_message_id: str | None = None,
        finished_at: int | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [_now_ms()]
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if nodes is not None:
            sets.append("nodes_json = ?")
            vals.append(json.dumps(nodes, ensure_ascii=False))
        if edges is not None:
            sets.append("edges_json = ?")
            vals.append(json.dumps(edges, ensure_ascii=False))
        if final_message_id is not None:
            sets.append("final_message_id = ?")
            vals.append(final_message_id)
        if finished_at is not None:
            sets.append("finished_at = ?")
            vals.append(finished_at)
        vals.append(run_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE team_runs SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM team_runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_team_run(row) if row else None

    def recover_interrupted_team_runs(self) -> int:
        now = _now_ms()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE team_runs SET status = 'interrupted', finished_at = COALESCE(finished_at, ?), updated_at = ? WHERE status = 'running'",
                (now, now),
            )
            return int(cur.rowcount or 0)
