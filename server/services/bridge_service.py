from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import time
import uuid
from typing import Any, Awaitable, Callable

from aiohttp import web

from server.db import HubDatabase
from server.providers.base import AdapterRunResult, StreamCallback


class PCBridgeService:
    """
    Cloud Hub ↔ Windows PC Worker WebSocket Köprüsü.
    - `RELAY_ROLE=standalone` (varsayılan): Her şey yerel PC'de çalışır (mevcut davranış).
    - `RELAY_ROLE=cloud`: Sohbet (Chat) modu 7/24 bulut VPS'te çalışır;
      Agent modu istekleri bağlı olan Windows PC Worker'a şifreli WebSocket üzerinden
      aktarılır, canlı akış + onay istekleri telefona/tablete geri iletilir.
    """

    def __init__(self, db: HubDatabase) -> None:
        self.db = db
        self._worker_ws: web.WebSocketResponse | None = None
        self._worker_info: dict[str, Any] | None = None
        self._pending_runs: dict[str, dict[str, Any]] = {}
        self._pending_rpc: dict[str, asyncio.Future[dict[str, Any]]] = {}

    @staticmethod
    def get_role() -> str:
        raw = (os.environ.get("RELAY_ROLE") or "standalone").strip().lower()
        return "cloud" if raw == "cloud" else "standalone"

    def is_cloud_mode(self) -> bool:
        return self.get_role() == "cloud"

    def get_or_create_token(self) -> str:
        env_tok = (os.environ.get("RELAY_BRIDGE_TOKEN") or "").strip()
        if env_tok:
            return env_tok
        tok = self.db.get_setting("bridge_token")
        if isinstance(tok, str) and len(tok) >= 24:
            return tok
        tok = secrets.token_urlsafe(32)
        self.db.set_setting("bridge_token", tok)
        return tok

    def rotate_token(self) -> str:
        tok = secrets.token_urlsafe(32)
        self.db.set_setting("bridge_token", tok)
        return tok

    def verify_token(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        expected = self.get_or_create_token()
        return hmac.compare_digest(candidate.strip(), expected)

    def is_pc_online(self) -> bool:
        return self._worker_ws is not None and not self._worker_ws.closed

    def get_status(self, include_token: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "role": self.get_role(),
            "is_cloud": self.is_cloud_mode(),
            "pc_online": self.is_pc_online(),
            "worker": dict(self._worker_info) if (self.is_pc_online() and self._worker_info) else None,
            "active_remote_runs": len(self._pending_runs),
        }
        if include_token:
            out["bridge_token"] = self.get_or_create_token()
        return out

    async def register_worker(
        self,
        ws: web.WebSocketResponse,
        info: dict[str, Any],
        on_status_change: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        # Close any stale previous worker connection cleanly
        old = self._worker_ws
        if old is not None and old is not ws and not old.closed:
            try:
                await old.close(code=1000, message=b"replaced")
            except Exception:
                pass
        self._worker_ws = ws
        self._worker_info = {
            "hostname": str(info.get("hostname") or "Windows PC"),
            "os": str(info.get("os") or "windows"),
            "providers": list(info.get("providers") or []),
            "home_dir": str(info.get("home_dir") or ""),
            "connected_at": int(time.time() * 1000),
            "version": str(info.get("version") or ""),
        }
        if on_status_change:
            await on_status_change(self.get_status(include_token=False))

    async def unregister_worker(
        self,
        ws: web.WebSocketResponse,
        on_status_change: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        if self._worker_ws is not ws:
            return
        self._worker_ws = None
        self._worker_info = None
        # Fail any in-flight runs cleanly so UI never hangs
        for run_id, entry in list(self._pending_runs.items()):
            fut: asyncio.Future[AdapterRunResult] = entry["future"]
            if not fut.done():
                fut.set_result(
                    AdapterRunResult(
                        text="".join(entry.get("text_parts", [])),
                        error="Windows PC bağlantısı işlem sırasında kesildi.",
                        exit_code=1,
                        tool_events=list(entry.get("tool_events", [])),
                    )
                )
        self._pending_runs.clear()
        for req_id, fut in list(self._pending_rpc.items()):
            if not fut.done():
                fut.set_exception(ConnectionError("Windows PC bağlantısı kesildi."))
        self._pending_rpc.clear()
        if on_status_change:
            await on_status_change(self.get_status(include_token=False))

    async def handle_worker_message(self, payload: dict[str, Any]) -> None:
        msg_type = str(payload.get("type") or "")

        if msg_type == "pong":
            return

        if msg_type == "rpc_result":
            req_id = str(payload.get("req_id") or "")
            fut = self._pending_rpc.pop(req_id, None)
            if fut and not fut.done():
                fut.set_result(payload.get("data") or {})
            return

        run_id = str(payload.get("run_id") or "")
        entry = self._pending_runs.get(run_id)
        if not entry:
            return

        if msg_type == "stream_event":
            ev = payload.get("event") or {}
            if ev.get("type") == "text_delta" and ev.get("delta"):
                entry["text_parts"].append(str(ev["delta"]))
            elif ev.get("type") == "tool_event" and ev.get("tool"):
                entry["tool_events"].append(ev["tool"])
            cb: StreamCallback = entry["on_event"]
            try:
                await cb(ev)
            except Exception:
                pass
            return

        if msg_type == "approval_request":
            req_id = str(payload.get("req_id") or "")
            approval_cb = entry.get("approval_callback")
            decision = "decline"
            if approval_cb:
                try:
                    decision = await approval_cb(payload.get("request") or {})
                except Exception:
                    decision = "decline"
            if self._worker_ws and not self._worker_ws.closed:
                await self._worker_ws.send_str(
                    json.dumps(
                        {"type": "approval_response", "run_id": run_id, "req_id": req_id, "decision": decision},
                        ensure_ascii=False,
                    )
                )
            return

        if msg_type == "turn_result":
            res_data = payload.get("result") or {}
            fut = entry["future"]
            if not fut.done():
                fut.set_result(
                    AdapterRunResult(
                        text=str(res_data.get("text") or "".join(entry["text_parts"])),
                        native_session_id=res_data.get("native_session_id"),
                        tool_events=list(res_data.get("tool_events") or entry["tool_events"]),
                        modified_files=list(res_data.get("modified_files") or []),
                        error=res_data.get("error"),
                        exit_code=int(res_data.get("exit_code") or 0),
                        cancelled=bool(res_data.get("cancelled", False)),
                    )
                )
            self._pending_runs.pop(run_id, None)

    async def execute_remote_turn(
        self,
        *,
        run_id: str,
        provider: str,
        prompt: str,
        cwd: str | None,
        mode: str,
        resume_session_id: str | None,
        on_event: StreamCallback,
        model: str | None = None,
        reasoning_effort: str | None = None,
        approval_policy: str = "auto",
        approval_callback: Callable[[dict[str, Any]], Awaitable[str]] | None = None,
        attachment_files: list[dict[str, str]] | None = None,
    ) -> AdapterRunResult:
        if not self.is_pc_online() or self._worker_ws is None:
            return AdapterRunResult(
                text="",
                error=(
                    "Windows PC şu an çevrimdışı. Agent modu (dosya, terminal, yerel uygulamalar) için "
                    "PC'nin açık ve Relay PC Köprüsü'nün bağlı olması gerekir. "
                    "Sohbet (Chat) moduna geçerek 7/24 devam edebilirsin."
                ),
                exit_code=1,
            )

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[AdapterRunResult] = loop.create_future()
        self._pending_runs[run_id] = {
            "future": fut,
            "on_event": on_event,
            "approval_callback": approval_callback,
            "text_parts": [],
            "tool_events": [],
        }
        try:
            await self._worker_ws.send_str(
                json.dumps(
                    {
                        "type": "run_turn",
                        "run_id": run_id,
                        "provider": provider,
                        "prompt": prompt,
                        "cwd": cwd,
                        "mode": mode,
                        "resume_session_id": resume_session_id,
                        "model": model,
                        "reasoning_effort": reasoning_effort,
                        "approval_policy": approval_policy,
                        "attachment_files": attachment_files or [],
                    },
                    ensure_ascii=False,
                )
            )
            return await fut
        except Exception as exc:
            self._pending_runs.pop(run_id, None)
            return AdapterRunResult(
                text="",
                error=f"PC köprüsü iletişim hatası: {exc}",
                exit_code=1,
            )

    async def cancel_remote_turn(self, run_id: str) -> bool:
        if run_id not in self._pending_runs:
            return False
        if self._worker_ws and not self._worker_ws.closed:
            try:
                await self._worker_ws.send_str(
                    json.dumps({"type": "cancel_turn", "run_id": run_id}, ensure_ascii=False)
                )
                return True
            except Exception:
                pass
        return False

    async def request_remote_fs_list(self, path: str = "", timeout: float = 8.0) -> dict[str, Any] | None:
        if not self.is_pc_online() or self._worker_ws is None:
            return None
        req_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_rpc[req_id] = fut
        try:
            await self._worker_ws.send_str(
                json.dumps({"type": "fs_list", "req_id": req_id, "path": path}, ensure_ascii=False)
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending_rpc.pop(req_id, None)
            return None
