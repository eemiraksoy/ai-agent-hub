from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from aiohttp import web

from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


class SchedulerMixin:
    """Scheduled task loop and real-completion execution tracking for OrchestratorHub."""

    async def run_scheduler_loop(self) -> None:
        while True:
            try:
                now_ms = int(time.time() * 1000)
                pending = self.db.list_scheduled_tasks(status="pending")
                dispatched_threads: set[str] = set()
                for task in pending:
                    trig = str(task.get("trigger_type") or "time")
                    if trig == "on_pc_online":
                        if self.bridge_service.is_cloud_mode() and not self.bridge_service.is_pc_online():
                            continue
                    elif task["scheduled_for"] > now_ms:
                        continue
                    tid = task["thread_id"]
                    if self.is_thread_busy(tid) or tid in dispatched_threads:
                        continue
                    dispatched_threads.add(tid)
                    updated = self.db.update_scheduled_task(
                        task["id"],
                        status="running",
                        executed_at=now_ms,
                    )
                    if updated:
                        await self.broadcast(
                            {"type": "scheduled_task_updated", "task": updated}
                        )
                    asyncio.create_task(self._fire_scheduled_task(task))
            except asyncio.CancelledError:
                return
            except Exception:
                pass
            await asyncio.sleep(4.0)

    async def flush_pc_online_tasks(self) -> int:
        """Immediately starts any pending 'on_pc_online' tasks once Windows PC Worker connects."""
        started = 0
        now_ms = int(time.time() * 1000)
        dispatched_threads: set[str] = set()
        for task in self.db.list_scheduled_tasks(status="pending"):
            if str(task.get("trigger_type") or "time") != "on_pc_online":
                continue
            tid = task["thread_id"]
            if self.is_thread_busy(tid) or tid in dispatched_threads:
                continue
            dispatched_threads.add(tid)
            updated = self.db.update_scheduled_task(task["id"], status="running", executed_at=now_ms)
            if updated:
                await self.broadcast({"type": "scheduled_task_updated", "task": updated})
            asyncio.create_task(self._fire_scheduled_task(task))
            started += 1
        return started

    async def _fire_scheduled_task(self, task: dict[str, Any]) -> None:
        tid = task["thread_id"]
        loop = asyncio.get_running_loop()
        done_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        try:
            multi_provs = task.get("multi_providers") or []
            if len(multi_provs) >= 2:
                await self.execute_multi_turn(
                    thread_id=tid,
                    user_content=task["content"],
                    providers=multi_provs,
                    models=task.get("multi_models") or {},
                    efforts=task.get("multi_efforts") or {},
                    mode=task.get("mode"),
                    project_path=task.get("project_path"),
                    handoff_strategy=task.get("handoff_strategy"),
                    attachment_ids=task.get("attachment_ids") or [],
                    approval_policy=task.get("approval_policy"),
                    done_future=done_fut,
                )
            else:
                await self.execute_turn(
                    thread_id=tid,
                    user_content=task["content"],
                    provider=task["provider"],
                    mode=task.get("mode"),
                    project_path=task.get("project_path"),
                    handoff_strategy=task.get("handoff_strategy"),
                    model=task.get("model"),
                    reasoning_effort=task.get("reasoning_effort"),
                    attachment_ids=task.get("attachment_ids") or [],
                    approval_policy=task.get("approval_policy"),
                    done_future=done_fut,
                )

            # Wait for the ACTUAL AI turn to finish instead of marking completed immediately!
            turn_res = await done_fut
            if turn_res.get("cancelled"):
                final_task = self.db.update_scheduled_task(
                    task["id"], status="cancelled", error="Kullanıcı tarafından durduruldu."
                )
            elif turn_res.get("ok"):
                final_task = self.db.update_scheduled_task(
                    task["id"], status="completed", error=None
                )
            else:
                final_task = self.db.update_scheduled_task(
                    task["id"],
                    status="failed",
                    error=str(turn_res.get("error") or "AI yanıtı başarısız oldu."),
                )
            if final_task:
                await self.broadcast({"type": "scheduled_task_updated", "task": final_task})
        except web.HTTPConflict:
            # Thread became busy before dispatch -> re-queue to pending instead of failing permanently!
            requeued = self.db.update_scheduled_task(
                task["id"], status="pending", error=None
            )
            if requeued:
                await self.broadcast({"type": "scheduled_task_updated", "task": requeued})
        except Exception as exc:
            failed = self.db.update_scheduled_task(
                task["id"], status="failed", error=str(exc)
            )
            if failed:
                await self.broadcast({"type": "scheduled_task_updated", "task": failed})
