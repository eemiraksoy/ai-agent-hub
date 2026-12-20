from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from server.providers.base import find_executable


def _epoch_to_iso(ts: int | float | None) -> str | None:
    if not ts:
        return None
    try:
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z")
    except Exception:
        return None


def _iso_is_past(iso_str: str | None) -> bool:
    if not iso_str:
        return False
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.timestamp() <= time.time()
    except Exception:
        return False


class QuotaService:
    """
    Antigravity (`agy.exe usage --json`) üzerinden Gemini + Claude 5 saatlik ve haftalık kotalarını,
    Codex (`~/.codex/sessions/**/*.jsonl`) üzerinden ise ChatGPT / Codex 5 saatlik ve haftalık kotalarını okur.
    """

    AGY_CANDIDATES = [
        r"%LOCALAPPDATA%\agy\bin\agy.exe",
        "agy",
        "agy.exe",
    ]

    def __init__(self, home_dir: str | Path | None = None) -> None:
        self.home = Path(home_dir) if home_dir else Path(os.path.expanduser("~"))
        self._cache: dict[str, Any] | None = None
        self._cache_ts: float = 0.0

    async def get_all_quotas(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and self._cache is not None and (now - self._cache_ts) < 20.0:
            return self._cache

        agy_quotas, codex_quota = await asyncio.gather(
            self._fetch_antigravity_quotas(),
            asyncio.to_thread(self._read_codex_quota),
        )

        result = {
            "updated_at": int(now * 1000),
            "providers": {
                "gemini": agy_quotas.get("gemini")
                or self._empty_provider("gemini", "Gemini"),
                "claude": agy_quotas.get("claude")
                or self._empty_provider("claude", "Claude"),
                "codex": codex_quota or self._empty_provider("codex", "ChatGPT"),
            },
        }
        self._cache = result
        self._cache_ts = now
        return result

    @staticmethod
    def _empty_provider(pid: str, label: str) -> dict[str, Any]:
        return {
            "provider": pid,
            "label": label,
            "available": False,
            "hourly": None,
            "weekly": None,
        }

    async def _fetch_antigravity_quotas(self) -> dict[str, dict[str, Any]]:
        exe = find_executable(self.AGY_CANDIDATES, None)
        if not exe:
            return {}

        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if sys.platform == "win32"
            else 0
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                exe,
                "usage",
                "--json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=creationflags,
            )
            stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=8.0)
            raw = stdout_b.decode("utf-8", errors="replace").strip()
            if not raw:
                return {}
            data = json.loads(raw)
        except Exception:
            return {}

        groups = (
            (data.get("command") or {}).get("data") or {}
        ).get("groups") or []

        parsed: dict[str, dict[str, Any]] = {}
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            gname = str(grp.get("name") or "").lower()
            if "gemini" in gname:
                pid = "gemini"
                label = "Gemini"
            elif "claude" in gname:
                pid = "claude"
                label = "Claude"
            else:
                continue

            hourly = None
            weekly = None
            for b in grp.get("buckets") or []:
                if not isinstance(b, dict):
                    continue
                win = str(b.get("window") or "").lower()
                frac = b.get("remaining_fraction")
                pct = round(float(frac) * 100) if isinstance(frac, (int, float)) else None
                reset_iso = b.get("reset_time")
                if pct is not None and _iso_is_past(reset_iso):
                    pct = 100
                entry = {
                    "remaining_percent": pct,
                    "reset_at": reset_iso,
                    "window_label": "5s" if win == "5h" else "Haftalık",
                }
                if win == "5h":
                    hourly = entry
                elif win == "weekly":
                    weekly = entry

            parsed[pid] = {
                "provider": pid,
                "label": label,
                "available": True,
                "hourly": hourly,
                "weekly": weekly,
            }
        return parsed

    def _read_codex_quota(self) -> dict[str, Any] | None:
        sessions_dir = self.home / ".codex" / "sessions"
        if not sessions_dir.is_dir():
            return None

        try:
            files = sorted(
                sessions_dir.rglob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:12]
        except Exception:
            return None

        latest_rl: dict[str, Any] | None = None
        for fp in files:
            try:
                lines = fp.read_text(encoding="utf-8", errors="ignore").splitlines()
                for ln in reversed(lines):
                    if '"rate_limits"' not in ln:
                        continue
                    obj = json.loads(ln)
                    rl = (obj.get("payload") or {}).get("rate_limits")
                    if isinstance(rl, dict) and (rl.get("primary") or rl.get("secondary")):
                        latest_rl = rl
                        break
                if latest_rl:
                    break
            except Exception:
                continue

        if not latest_rl:
            return None

        def _parse_window(w: dict[str, Any] | None, fallback_label: str) -> dict[str, Any] | None:
            if not isinstance(w, dict):
                return None
            used = w.get("used_percent")
            resets_iso = _epoch_to_iso(w.get("resets_at"))
            rem = max(0, min(100, round(100.0 - float(used)))) if isinstance(used, (int, float)) else None
            if rem is not None and _iso_is_past(resets_iso):
                rem = 100
            mins = w.get("window_minutes")
            if isinstance(mins, (int, float)) and mins <= 360:
                wlabel = f"{int(mins // 60)}s"
            else:
                wlabel = fallback_label
            return {
                "remaining_percent": rem,
                "reset_at": resets_iso,
                "window_label": wlabel,
            }

        return {
            "provider": "codex",
            "label": "ChatGPT",
            "plan": latest_rl.get("plan_type"),
            "available": True,
            "hourly": _parse_window(latest_rl.get("primary"), "5s"),
            "weekly": _parse_window(latest_rl.get("secondary"), "Haftalık"),
        }
