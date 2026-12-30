from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from server.providers.base import (
    AdapterRunResult,
    BaseCLIAdapter,
    ProviderHealth,
    StreamCallback,
    find_executable,
    hidden_subprocess_kwargs,
)
from server.providers.gemini_adapter import (
    parse_gemini_or_agy_jsonl_line,
    prepare_agy_prompt_and_dirs,
)

_CLAUDE_LIVE_QUOTA_PATH = (
    Path(__file__).resolve().parent.parent.parent / "data" / "claude_quota_live.json"
)


def _persist_claude_rate_limit(obj: dict[str, Any]) -> None:
    """Save Claude Code stream-json rate_limit_event as a zero-latency fallback quota snapshot."""
    info = obj.get("rate_limit_info")
    if not isinstance(info, dict):
        return
    uw = info.get("unifiedWindows")
    if not isinstance(uw, dict):
        return
    try:
        _CLAUDE_LIVE_QUOTA_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": time.time(),
            "five_hour": uw.get("five_hour"),
            "seven_day": uw.get("seven_day"),
        }
        tmp_path = _CLAUDE_LIVE_QUOTA_PATH.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, _CLAUDE_LIVE_QUOTA_PATH)
    except Exception:
        pass


class ClaudeCLIAdapter(BaseCLIAdapter):
    """
    1) Doğrudan Anthropic `claude.exe` oturumu açıksa (`loggedIn: true`) onu kullanır
       ve `~/.claude/cache/model-catalog/*.json` üzerinden güncel Claude Pro/Max modellerini dinamik okur.
    2) Ayrı Claude aboneliği yoksa, bilgisayardaki Google Antigravity CLI (`agy.exe`)
       üzerinden `claude-sonnet-5-5` ve `claude-opus-5-5` modellerini doğrudan çalıştırır.
    """

    provider_id = "claude"
    label = "Claude"

    CLAUDE_CANDIDATES = [
        "claude",
        "claude.exe",
        "claude.cmd",
        r"%USERPROFILE%\.local\bin\claude.exe",
        r"%USERPROFILE%\.claude\bin\claude.exe",
        r"%LOCALAPPDATA%\Programs\claude\claude.exe",
        r"%LOCALAPPDATA%\AnthropicClaude\claude.exe",
        r"%APPDATA%\npm\claude.cmd",
    ]

    AGY_CANDIDATES = [
        r"%LOCALAPPDATA%\agy\bin\agy.exe",
        "agy",
        "agy.exe",
    ]

    _auth_cache: tuple[float, str, bool] | None = None
    _AUTH_CACHE_TTL_SEC: float = 120.0

    def _has_local_claude_credentials(self) -> bool:
        try:
            cred = Path(os.path.expanduser("~")) / ".claude" / ".credentials.json"
            if not cred.is_file():
                return False
            data = json.loads(cred.read_text(encoding="utf-8", errors="ignore"))
            oauth = data.get("claudeAiOauth") or {}
            return bool(str(oauth.get("accessToken") or "").strip())
        except Exception:
            return False

    def _is_direct_claude_logged_in(self, exe: str) -> bool:
        import time as _t

        now = _t.monotonic()
        cached = self._auth_cache
        if cached and cached[1] == exe and (now - cached[0]) < self._AUTH_CACHE_TTL_SEC:
            return cached[2]

        # Fast non-blocking check via local OAuth credentials file (avoids 3s event-loop stall)
        if self._has_local_claude_credentials():
            self._auth_cache = (now, exe, True)
            return True

        try:
            proc = subprocess.run(
                [exe, "auth", "status"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=3,
                **hidden_subprocess_kwargs(),
            )
            data = json.loads(proc.stdout or "{}")
            logged_in = bool(data.get("loggedIn"))
            self._auth_cache = (now, exe, logged_in)
            return logged_in
        except subprocess.TimeoutExpired:
            # On transient CLI slowdown, preserve last known auth state instead of silently falling back
            if cached and cached[1] == exe:
                return cached[2]
            return False
        except Exception:
            return False

    def resolve_binary_with_backend(self) -> tuple[str | None, str]:
        """Returns `(executable, backend)` where backend is `'claude'` or `'agy_bridge'`."""
        direct = find_executable(self.CLAUDE_CANDIDATES, self.get_custom_binary())
        if direct and self._is_direct_claude_logged_in(direct):
            return direct, "claude"

        agy_exe = find_executable(self.AGY_CANDIDATES, None)
        if agy_exe:
            return agy_exe, "agy_bridge"

        if direct:
            return direct, "claude_unauthenticated"
        return None, "none"

    def resolve_binary(self) -> str | None:
        exe, backend = self.resolve_binary_with_backend()
        if backend in ("claude", "agy_bridge"):
            return exe
        return None

    def _read_claude_subscription_tier(self) -> str:
        try:
            cred = Path(os.path.expanduser("~")) / ".claude" / ".credentials.json"
            if cred.is_file():
                d = json.loads(cred.read_text(encoding="utf-8", errors="ignore"))
                sub = str((d.get("claudeAiOauth") or {}).get("subscriptionType") or "").strip()
                if sub:
                    return sub.capitalize()
        except Exception:
            pass
        return ""

    @staticmethod
    def _load_direct_claude_catalog() -> list[dict[str, Any]]:
        """Read main Claude Pro/Max models dynamically from ~/.claude/cache/model-catalog/*.json."""
        fallback = [
            {
                "id": "claude-sonnet-5-6",
                "label": "Claude Sonnet 5.6",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-opus-5-6",
                "label": "Claude Opus 5.6",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-fable-5-2",
                "label": "Claude Fable 5.2",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-sonnet-5-5",
                "label": "Claude Sonnet 5.5",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-opus-5-5",
                "label": "Claude Opus 5.5",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-haiku-5-5",
                "label": "Claude Haiku 5.5",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
        ]
        try:
            cat_dir = Path(os.path.expanduser("~")) / ".claude" / "cache" / "model-catalog"
            if not cat_dir.is_dir():
                return fallback
            files = sorted(cat_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not files:
                return fallback
            data = json.loads(files[0].read_text(encoding="utf-8", errors="ignore"))
            raw_models = (((data.get("catalog") or {}).get("config") or {}).get("models")) or []
            if not isinstance(raw_models, list) or not raw_models:
                return fallback

            out: list[dict[str, Any]] = []
            seen: set[str] = set()
            for m in raw_models:
                if not isinstance(m, dict):
                    continue
                if str(m.get("section") or "").lower() != "main":
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                raw_name = str(m.get("name") or mid).strip()
                label = raw_name if raw_name.lower().startswith("claude") else f"Claude {raw_name}"
                rt = m.get("runtime") or {}
                effs = rt.get("effort_levels")
                if not isinstance(effs, list) or not effs:
                    effs = ["low", "medium", "high", "xhigh", "max"]
                def_eff = str(rt.get("default_effort") or "medium")
                if def_eff not in effs:
                    def_eff = effs[0]
                out.append(
                    {
                        "id": mid,
                        "label": label,
                        "efforts": [str(e) for e in effs],
                        "default_effort": def_eff,
                    }
                )
            if not out:
                return fallback

            # Put newest Opus 5.6 first as default, then Sonnet 5.6, Fable, older 5.5, Haiku
            def _sort_key(item: dict[str, Any]) -> tuple[int, str]:
                lid = item["id"].lower()
                is_56 = "5-6" in lid
                if "opus" in lid:
                    return (0 if is_56 else 4, lid)
                if "sonnet" in lid:
                    return (1 if is_56 else 3, lid)
                if "fable" in lid:
                    return (2, lid)
                if "haiku" in lid:
                    return (5, lid)
                return (6, lid)

            out.sort(key=_sort_key)
            return out
        except Exception:
            return fallback

    def get_model_catalog(self) -> dict[str, Any]:
        _exe, backend = self.resolve_binary_with_backend()
        if backend == "claude":
            models = self._load_direct_claude_catalog()
            if any(m["id"] == "claude-opus-5-6" for m in models):
                default_id = "claude-opus-5-6"
            else:
                default_id = models[0]["id"] if models else "claude-opus-5-6"
            return {
                "provider": self.provider_id,
                "default_model": default_id,
                "default_effort": "medium",
                "models": models,
            }
        return {
            "provider": self.provider_id,
            "default_model": "claude-sonnet-5-5",
            "default_effort": "medium",
            "models": [
                {
                    "id": "claude-sonnet-5-5",
                    "label": "Claude Sonnet 5.5",
                    "efforts": ["low", "medium", "high", "xhigh", "max"],
                    "default_effort": "medium",
                },
                {
                    "id": "claude-opus-5-5",
                    "label": "Claude Opus 5.5",
                    "efforts": ["low", "medium", "high", "xhigh", "max"],
                    "default_effort": "medium",
                },
            ],
        }

    async def check_health(self) -> ProviderHealth:
        exe, backend = self.resolve_binary_with_backend()
        if backend == "claude" and exe:
            tier = self._read_claude_subscription_tier()
            ver = f"Claude Code CLI ({tier})" if tier else "Claude Code CLI"
            return ProviderHealth(
                provider=self.provider_id,
                label=self.label,
                installed=True,
                executable=exe,
                version=ver,
                note=f"Doğrudan Claude {tier or 'Code'} abonelik oturumu aktif.",
            )

        if backend == "agy_bridge" and exe:
            return ProviderHealth(
                provider=self.provider_id,
                label=self.label,
                installed=True,
                executable=exe,
                version="Antigravity Köprüsü (Claude 5.5)",
                note="Ayrı Claude üyeliğine gerek kalmadan Antigravity aboneliğiniz üzerinden Claude Sonnet 5.5 ve Opus 5.5 aktif!",
            )

        return ProviderHealth(
            provider=self.provider_id,
            label=self.label,
            installed=False,
            executable=exe,
            note="Claude üyeliği açık değil ve Antigravity köprüsü bulunamadı.",
            install_command="irm https://claude.ai/install.ps1 | iex",
            login_command="claude auth login",
        )

    async def run_turn(
        self,
        run_id: str,
        prompt: str,
        cwd: str,
        mode: str,
        resume_session_id: str | None,
        on_event: StreamCallback,
        model: str | None = None,
        reasoning_effort: str | None = None,
        image_paths: list[str] | None = None,
        extra_dirs: list[str] | None = None,
        approval_policy: str = "auto",
        approval_callback: Any = None,
    ) -> AdapterRunResult:
        exe, backend = self.resolve_binary_with_backend()
        if not exe or backend not in ("claude", "agy_bridge"):
            return AdapterRunResult(
                text="",
                exit_code=127,
                error="Claude bağlantısı bulunamadı.",
            )

        default_model = "claude-opus-5-6" if backend == "claude" else "claude-sonnet-5-5"
        chosen_model = model or default_model

        is_chat_mode = mode != "agent"
        is_internal_task = prompt.lstrip().startswith("SİSTEM GÖREVİ")
        claude_chat_instructions = (
            "Sen Anthropic'in Claude sohbet ve özel ders/öğretmen asistanısın (Claude.ai sohbet deneyimi).\n\n"
            "ÖĞRETMEN & ANLATIM TARZIN:\n"
            "1) Kısa, kuru veya sadece özet madde işaretli cevaplar VERME.\n"
            "2) Sabırlı, açıklayıcı ve usta bir öğretmen gibi adım adım anlat: önce konunun temel sezgisini "
            "ve 'neden böyle?' mantığını ver; ardından formülleri ve türetmeleri adım adım (temiz LaTeX $...$ / $$...$$ ile) "
            "açıkla; somut örnekler, benzetmeler ve sık yapılan hatalara dikkat çeken notlar ekle.\n"
            "3) Kullanıcının istediği her konuda (araştırma, eklenen dosya/PDF inceleme, hesaplama, analiz) tam yetkinlikle yardımcı ol.\n"
            "4) Kullanıcının dilinde (Türkçe sorulduysa akıcı, doğal ve öğretici Türkçe) yanıt ver."
        )

        effective_prompt = prompt
        if is_chat_mode and not is_internal_task and backend == "agy_bridge":
            effective_prompt = (
                f"<claude_sohbet_ogretmen_modu>\n{claude_chat_instructions}\n</claude_sohbet_ogretmen_modu>\n\n"
                f"{prompt}"
            )

        if backend == "agy_bridge":
            safe_prompt, effective_dirs, used_handoff_file = prepare_agy_prompt_and_dirs(
                run_id, effective_prompt, extra_dirs
            )
            cmd = [
                exe,
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--model",
                chosen_model,
            ]
            if reasoning_effort:
                cmd.extend(["--effort", reasoning_effort])
            for d in effective_dirs:
                cmd.extend(["--add-dir", d])
            if resume_session_id:
                cmd.extend(["--resume", resume_session_id])
            if approval_policy == "full":
                cmd.extend(["--mode", "auto", "--dangerously-skip-permissions"])
            elif approval_policy == "ask":
                cmd.append("--sandbox")
            else:
                cmd.extend(["--mode", "auto"])
            cmd.extend(["-p", safe_prompt])
            stdin_payload = None
        else:
            cmd = [
                exe,
                "-p",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
                "--model",
                chosen_model,
            ]
            if reasoning_effort:
                cmd.extend(["--effort", reasoning_effort])
            for d in extra_dirs or []:
                if d and Path(d).exists():
                    cmd.extend(["--add-dir", str(d)])
            if resume_session_id:
                cmd.extend(["--resume", resume_session_id])
            if is_chat_mode and not is_internal_task:
                cmd.extend(["--append-system-prompt", claude_chat_instructions])
            if approval_policy == "ask":
                cmd.extend(["--tools", "Read,Glob,Grep"])
            elif approval_policy == "full":
                cmd.append("--dangerously-skip-permissions")
            else:
                cmd.extend(["--permission-mode", "acceptEdits"])
            stdin_payload = prompt

        state: dict[str, Any] = {
            "session_id": resume_session_id,
            "got_stream_deltas": False,
            "text_parts": [],
            "plain_lines": [],
            "tool_events": [],
            "modified_files": [],
            "error": None,
        }

        async def _handle_line(line: str) -> None:
            if '"rate_limit_event"' in line:
                try:
                    _persist_claude_rate_limit(json.loads(line))
                except Exception:
                    pass
            for ev in parse_gemini_or_agy_jsonl_line(line, state):
                await on_event(ev)

        rc, stderr_text, cancelled = await self._spawn_and_stream_lines(
            run_id=run_id,
            cmd=cmd,
            cwd=cwd,
            stdin_text=stdin_payload,
            on_stdout_line=_handle_line,
        )

        final_text = "".join(state["text_parts"]).strip()
        if not final_text and state["plain_lines"]:
            final_text = "\n".join(state["plain_lines"]).strip()

        err = state["error"]
        if rc != 0 and not cancelled:
            err = err or stderr_text or f"Claude hata kodu ile kapandı ({rc})."

        return AdapterRunResult(
            text=final_text,
            native_session_id=state["session_id"],
            tool_events=state["tool_events"],
            modified_files=state["modified_files"],
            exit_code=rc,
            error=err,
            cancelled=cancelled,
        )
