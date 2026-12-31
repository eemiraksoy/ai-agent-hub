from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from aiohttp import web

from server.core.autopilot_runner import AutopilotRunnerMixin
from server.core.compact_runner import CompactRunnerMixin
from server.core.multi_runner import MultiRunnerMixin
from server.core.scheduler import SchedulerMixin
from server.core.team_runner import TeamRunnerMixin
from server.core.turn_runner import TurnRunnerMixin
from server.db import HubDatabase
from server.providers.base import BaseCLIAdapter
from server.providers.claude_adapter import ClaudeCLIAdapter
from server.providers.codex_adapter import CodexCLIAdapter
from server.providers.gemini_adapter import GeminiCLIAdapter
from server.services.attachment_service import AttachmentService
from server.services.bridge_service import PCBridgeService
from server.services.checkpoint_service import CheckpointService
from server.services.diff_service import WorkspaceDiffService
from server.services.history_scanner import ExternalHistoryScanner
from server.services.quota_service import QuotaService
from server.services.remote_service import CloudflareTunnelManager, RemoteAuthService
from server.services.update_service import UpdateService
from server.services.usage_service import UsageAnalyticsService
from server.services.voice_service import VoiceService
from server.services.worktree_service import WorktreeService
from server.types import VALID_PROVIDERS


class OrchestratorHub(
    TurnRunnerMixin,
    CompactRunnerMixin,
    MultiRunnerMixin,
    TeamRunnerMixin,
    SchedulerMixin,
    AutopilotRunnerMixin,
):
    """Central orchestrator unifying local Gemini, Claude, and Codex CLI sessions."""

    def __init__(self, db: HubDatabase | None = None) -> None:
        self.db = db or HubDatabase()
        self.diff_service = WorkspaceDiffService()
        self.history_scanner = ExternalHistoryScanner()
        self.quota_service = QuotaService()
        self.attachment_service = AttachmentService()
        self.update_service = UpdateService()
        self.voice_service = VoiceService(data_dir=self.db.db_path.parent)
        self.remote_auth = RemoteAuthService(self.db)
        self.tunnel_manager = CloudflareTunnelManager(self.db.db_path.parent / "bin")
        self.usage_service = UsageAnalyticsService(self.db.db_path.parent)
        self.bridge_service = PCBridgeService(self.db)
        self.checkpoint_service = CheckpointService(self.db.db_path.parent)
        self.worktree_service = WorktreeService(self.db.db_path.parent)
        self.ws_clients: set[web.WebSocketResponse] = set()
        self.active_runs: dict[str, dict[str, Any]] = {}  # thread_id -> run metadata
        self.active_team_runs: dict[str, dict[str, Any]] = {}  # team_run_id -> run metadata
        self._team_bridge_tokens: dict[str, dict[str, Any]] = {}  # per-turn secret -> autonomous graph ctx
        self.compacting_threads: set[str] = set()  # thread_ids currently running /compact
        self.active_autopilots: dict[str, dict[str, Any]] = {}  # plan_id -> runner control

        self.adapters: dict[str, BaseCLIAdapter] = {
            "gemini": GeminiCLIAdapter(
                get_custom_path=lambda: self.db.get_setting("bin_gemini")
            ),
            "claude": ClaudeCLIAdapter(
                get_custom_path=lambda: self.db.get_setting("bin_claude")
            ),
            "codex": CodexCLIAdapter(
                get_custom_path=lambda: self.db.get_setting("bin_codex")
            ),
        }
        self.pending_approvals: dict[str, asyncio.Future[str]] = {}
        self._pending_approval_payloads: dict[str, dict[str, Any]] = {}
        self._thread_approvals: dict[str, set[str]] = {}

    def is_thread_busy(self, thread_id: str) -> bool:
        return thread_id in self.active_runs or thread_id in self.compacting_threads

    def decline_thread_approvals(self, thread_id: str) -> int:
        aids = list(self._thread_approvals.pop(thread_id, set()))
        count = 0
        for aid in aids:
            self._pending_approval_payloads.pop(aid, None)
            fut = self.pending_approvals.pop(aid, None)
            if fut and not fut.done():
                fut.set_result("decline")
                count += 1
            try:
                asyncio.create_task(
                    self.broadcast({"type": "approval_resolved", "approval_id": aid, "decision": "decline"})
                )
            except RuntimeError:
                pass
        return count

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self.ws_clients:
            return
        raw = json.dumps(payload, ensure_ascii=False)
        stale: list[web.WebSocketResponse] = []
        for ws in list(self.ws_clients):
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_str(raw)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.ws_clients.discard(ws)

    async def check_all_health(self) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            self.adapters["gemini"].check_health(),
            self.adapters["claude"].check_health(),
            self.adapters["codex"].check_health(),
        )
        out = []
        for r in results:
            d = r.to_dict()
            d["custom_path"] = self.db.get_setting(f"bin_{r.provider}", "")
            d["catalog"] = self.adapters[r.provider].get_model_catalog()
            out.append(d)
        return out

    def get_all_catalogs(self) -> dict[str, Any]:
        return {
            p: self.adapters[p].get_model_catalog()
            for p in VALID_PROVIDERS
        }

    def resolve_execution_cwd(self, mode: str, project_path: str | None) -> str:
        if mode == "agent" and project_path:
            p = Path(project_path)
            if p.is_dir():
                return str(p)
        return str(self.db.chat_sandbox_dir)

    def _resolve_model_and_effort(
        self,
        provider: str,
        requested_model: str | None = None,
        requested_effort: str | None = None,
    ) -> tuple[str | None, str | None]:
        catalog = self.adapters[provider].get_model_catalog()
        models = catalog.get("models", []) or []
        valid_ids = {m["id"] for m in models if isinstance(m, dict) and m.get("id")}
        chosen_model = (
            requested_model if requested_model in valid_ids else catalog.get("default_model")
        )
        m_entry = next((m for m in models if m.get("id") == chosen_model), None)
        allowed = m_entry.get("efforts", []) if m_entry else []
        if not allowed:
            chosen_effort = None
        elif requested_effort in allowed:
            chosen_effort = requested_effort
        else:
            chosen_effort = (
                m_entry.get("default_effort") if m_entry else catalog.get("default_effort")
            )
        return chosen_model, chosen_effort
