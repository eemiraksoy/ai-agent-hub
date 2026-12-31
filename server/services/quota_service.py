from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from server.providers.base import find_executable, hidden_subprocess_kwargs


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

    CODEX_CANDIDATES = [
        r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe",
        r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.EXE",
        "codex",
        "codex.exe",
    ]

    def __init__(self, home_dir: str | Path | None = None) -> None:
        self.home = Path(home_dir) if home_dir else Path(os.path.expanduser("~"))
        self._cache: dict[str, Any] | None = None
        self._cache_ts: float = 0.0
        self._cache_claude_src: str | None = None
        self._last_good_providers: dict[str, dict[str, Any]] = {}

    async def get_all_quotas(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        has_claude_pro = self._has_claude_pro_credentials()
        expected_claude_src = "claude_pro" if has_claude_pro else "antigravity"
        if (
            not force
            and self._cache is not None
            and (now - self._cache_ts) < 20.0
            and self._cache_claude_src == expected_claude_src
        ):
            return self._cache

        agy_quotas, claude_direct_quota, codex_quota = await asyncio.gather(
            self._fetch_antigravity_quotas(),
            self._fetch_claude_direct_quota(),
            self._fetch_codex_quota(),
        )
        # If Antigravity usage timed out on cold start and we have no cached value yet, retry once
        if not agy_quotas and "gemini" not in self._last_good_providers:
            await asyncio.sleep(0.8)
            agy_quotas = await self._fetch_antigravity_quotas()

        if claude_direct_quota and isinstance(claude_direct_quota, dict):
            claude_direct_quota["_source"] = "claude_pro"
        agy_claude = agy_quotas.get("claude")
        if agy_claude and isinstance(agy_claude, dict):
            agy_claude["_source"] = "antigravity"
        # Keep cached Claude quota strictly aligned with active credential source (Pro vs Antigravity)
        if self._last_good_providers.get("claude", {}).get("_source") not in (None, expected_claude_src):
            self._last_good_providers.pop("claude", None)
        fresh_map = {
            "gemini": agy_quotas.get("gemini"),
            # Strictly match active credential source: Claude Pro when credentials exist, Antigravity otherwise
            "claude": claude_direct_quota if has_claude_pro else agy_claude,
            "codex": codex_quota,
        }
        labels = {"gemini": "Gemini", "claude": "Claude", "codex": "ChatGPT"}
        providers_out: dict[str, dict[str, Any]] = {}
        for pid, fresh in fresh_map.items():
            if fresh and fresh.get("available"):
                self._last_good_providers[pid] = fresh
                providers_out[pid] = fresh
            elif pid in self._last_good_providers:
                # Preserve last known good quota instead of wiping UI to "Veri yok" on transient timeout!
                providers_out[pid] = self._last_good_providers[pid]
            else:
                providers_out[pid] = self._empty_provider(pid, labels[pid])

        result = {
            "updated_at": int(now * 1000),
            "providers": providers_out,
        }
        self._cache = result
        self._cache_ts = now
        self._cache_claude_src = expected_claude_src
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

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                exe,
                "usage",
                "--json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **hidden_subprocess_kwargs(),
            )
            stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=14.0)
            raw = stdout_b.decode("utf-8", errors="replace").strip()
            if not raw:
                return {}
            data = json.loads(raw)
        except Exception:
            return {}
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    from server.providers.base import kill_process_tree

                    if proc.pid:
                        kill_process_tree(proc.pid)
                except Exception:
                    pass
                try:
                    proc.terminate()
                except Exception:
                    pass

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
                is_disabled = bool(b.get("disabled"))
                frac = b.get("remaining_fraction")
                pct = round(float(frac) * 100) if isinstance(frac, (int, float)) else None
                reset_iso = b.get("reset_time")
                if is_disabled:
                    pct = 0
                elif pct is not None and _iso_is_past(reset_iso):
                    pct = 100
                entry = {
                    "remaining_percent": pct,
                    "reset_at": reset_iso,
                    "window_label": "5s" if win == "5h" else "Haftalık",
                    "disabled": is_disabled,
                }
                if win == "5h":
                    hourly = entry
                elif win == "weekly":
                    weekly = entry

            # If weekly quota is completely exhausted (0%), 5h bucket is effectively blocked too
            if (
                weekly
                and weekly.get("remaining_percent") == 0
                and hourly
                and (hourly.get("disabled") or hourly.get("remaining_percent") == 100)
            ):
                hourly["remaining_percent"] = 0
                hourly["disabled"] = True

            parsed[pid] = {
                "provider": pid,
                "label": label,
                "available": True,
                "hourly": hourly,
                "weekly": weekly,
            }
        return parsed

    def _has_claude_pro_credentials(self) -> bool:
        cred_path = self.home / ".claude" / ".credentials.json"
        if not cred_path.is_file():
            return False
        try:
            cred = json.loads(cred_path.read_text(encoding="utf-8", errors="ignore"))
            oauth = cred.get("claudeAiOauth") or {}
            return bool(
                str(oauth.get("accessToken") or "").strip()
                or str(oauth.get("refreshToken") or "").strip()
            )
        except Exception:
            return False

    async def _fetch_claude_direct_quota(self) -> dict[str, Any] | None:
        """Read live 5h & 7d quota directly from Claude Pro/Max OAuth credentials (fallback: live stream snapshot)."""
        cred_path = self.home / ".claude" / ".credentials.json"
        if not cred_path.is_file():
            return None

        live = await asyncio.to_thread(self._read_claude_oauth_usage, cred_path)
        if live:
            return live
        # Weekly buckets span 7 days; expired windows are automatically normalized to 100% / reset_at=None.
        return await asyncio.to_thread(self._read_claude_live_snapshot, None, 604800.0)

    @staticmethod
    def _read_claude_oauth_usage(cred_path: Path) -> dict[str, Any] | None:
        try:
            cred = json.loads(cred_path.read_text(encoding="utf-8", errors="ignore"))
            oauth = cred.get("claudeAiOauth") or {}
            token = str(oauth.get("accessToken") or "").strip()
            if not token:
                return None
            plan = str(oauth.get("subscriptionType") or "").strip() or None
            req = urllib.request.Request(
                "https://api.anthropic.com/api/oauth/usage",
                headers={
                    "Authorization": f"Bearer {token}",
                    "anthropic-beta": "oauth-2025-04-20",
                    "User-Agent": "claude-code/2.1.353",
                },
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return None

        def _parse_bucket(b: Any, label: str) -> dict[str, Any] | None:
            if not isinstance(b, dict):
                return None
            util = b.get("utilization")
            if util is None:
                util = b.get("utilization_precise")
            reset_iso = b.get("resets_at") or b.get("resetsAt")
            if isinstance(reset_iso, (int, float)):
                reset_iso = _epoch_to_iso(reset_iso)
            rem = (
                max(0, min(100, round(100.0 - float(util))))
                if isinstance(util, (int, float))
                else None
            )
            if rem is not None and _iso_is_past(reset_iso):
                rem = 100
                reset_iso = None
            return {
                "remaining_percent": rem,
                "reset_at": reset_iso,
                "window_label": label,
                "disabled": bool(b.get("locked_reason")),
            }

        hourly = _parse_bucket(data.get("five_hour"), "5s")
        weekly = _parse_bucket(data.get("seven_day"), "Haftalık")
        if not hourly and not weekly:
            return None

        return {
            "provider": "claude",
            "label": "Claude",
            "plan": plan,
            "source": "claude_direct",
            "available": True,
            "hourly": hourly,
            "weekly": weekly,
        }

    @staticmethod
    def _read_claude_live_snapshot(snap_path: Path | None = None, max_age_sec: float = 21600.0) -> dict[str, Any] | None:
        if snap_path is None:
            snap_path = (
                Path(__file__).resolve().parent.parent.parent / "data" / "claude_quota_live.json"
            )
        if not snap_path.is_file():
            return None
        try:
            data = json.loads(snap_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            return None

        updated_at = data.get("updated_at")
        if not isinstance(updated_at, (int, float)) or (time.time() - float(updated_at)) > max_age_sec:
            return None

        def _parse_win(w: Any, label: str) -> dict[str, Any] | None:
            if not isinstance(w, dict):
                return None
            util = w.get("utilization")
            reset_iso = _epoch_to_iso(w.get("resetsAt"))
            if isinstance(util, (int, float)):
                # unifiedWindows utilization can be 0..1 fraction or 0..100 percent
                used_pct = float(util) * 100.0 if 0.0 <= float(util) <= 1.0 else float(util)
                rem = max(0, min(100, round(100.0 - used_pct)))
            else:
                rem = None
            if rem is not None and _iso_is_past(reset_iso):
                rem = 100
                reset_iso = None
            return {
                "remaining_percent": rem,
                "reset_at": reset_iso,
                "window_label": label,
                "disabled": str(w.get("status") or "").lower() == "rejected",
            }

        hourly = _parse_win(data.get("five_hour"), "5s")
        weekly = _parse_win(data.get("seven_day"), "Haftalık")
        if not hourly and not weekly:
            return None
        return {
            "provider": "claude",
            "label": "Claude",
            "source": "claude_stream",
            "available": True,
            "hourly": hourly,
            "weekly": weekly,
        }

    async def _fetch_codex_quota(self) -> dict[str, Any] | None:
        """Önce Codex CLI `app-server` (`account/rateLimits/read`) üzerinden canlı kotaları çeker; başarısız olursa yerel oturum dosyalarına düşer."""
        live = await self._fetch_codex_quota_live()
        if live:
            return live
        return await asyncio.to_thread(self._read_codex_quota)

    async def _fetch_codex_quota_live(self) -> dict[str, Any] | None:
        exe = find_executable(self.CODEX_CANDIDATES, None)
        if not exe:
            return None

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                exe,
                "app-server",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **hidden_subprocess_kwargs(),
            )
            assert proc.stdin is not None and proc.stdout is not None
            init_req = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"clientInfo": {"name": "ai-agent-hub", "version": "1.0.0"}},
                }
            ) + "\n"
            proc.stdin.write(init_req.encode("utf-8"))
            await proc.stdin.drain()

            # Wait for initialize response
            await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)

            notif = json.dumps({"jsonrpc": "2.0", "method": "initialized", "params": {}}) + "\n"
            rl_req = json.dumps(
                {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}}
            ) + "\n"
            proc.stdin.write((notif + rl_req).encode("utf-8"))
            await proc.stdin.drain()

            rate_limits: dict[str, Any] | None = None
            for _ in range(12):
                line_b = await asyncio.wait_for(proc.stdout.readline(), timeout=6.0)
                if not line_b:
                    break
                try:
                    obj = json.loads(line_b.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                if obj.get("id") == 2:
                    result = obj.get("result") or {}
                    rl = result.get("rateLimits")
                    if isinstance(rl, dict) and (rl.get("primary") or rl.get("secondary")):
                        rate_limits = rl
                    break

            if not rate_limits:
                return None

            return self._format_codex_rate_limits(rate_limits)
        except Exception:
            return None
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    from server.providers.base import kill_process_tree

                    if proc.pid:
                        kill_process_tree(proc.pid)
                except Exception:
                    pass
                try:
                    proc.terminate()
                except Exception:
                    pass

    @staticmethod
    def _format_codex_rate_limits(rl: dict[str, Any]) -> dict[str, Any]:
        def _parse_window(w: dict[str, Any] | None, fallback_label: str) -> dict[str, Any] | None:
            if not isinstance(w, dict):
                return None
            used = w.get("usedPercent") if "usedPercent" in w else w.get("used_percent")
            resets_raw = w.get("resetsAt") if "resetsAt" in w else w.get("resets_at")
            resets_iso = _epoch_to_iso(resets_raw)
            rem = (
                max(0, min(100, round(100.0 - float(used))))
                if isinstance(used, (int, float))
                else None
            )
            if rem is not None and _iso_is_past(resets_iso):
                rem = 100
            mins = (
                w.get("windowDurationMins")
                if "windowDurationMins" in w
                else w.get("window_minutes")
            )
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
            "plan": rl.get("planType") or rl.get("plan_type"),
            "available": True,
            "hourly": _parse_window(rl.get("primary"), "5s"),
            "weekly": _parse_window(rl.get("secondary"), "Haftalık"),
        }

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

        return self._format_codex_rate_limits(latest_rl)
