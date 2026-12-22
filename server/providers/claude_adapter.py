from __future__ import annotations

import json
import subprocess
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
from server.providers.gemini_adapter import parse_gemini_or_agy_jsonl_line


class ClaudeCLIAdapter(BaseCLIAdapter):
    """
    1) Doğrudan Anthropic `claude.exe` oturumu açıksa (`loggedIn: true`) onu kullanır.
    2) Ayrı Claude aboneliği yoksa, bilgisayardaki Google Antigravity CLI (`agy.exe`)
       üzerinden `claude-sonnet-5-5` ve `claude-opus-5-5` modellerini doğrudan çalıştırır!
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

    def _is_direct_claude_logged_in(self, exe: str) -> bool:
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
            return bool(data.get("loggedIn"))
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

    def get_model_catalog(self) -> dict[str, Any]:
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
            return ProviderHealth(
                provider=self.provider_id,
                label=self.label,
                installed=True,
                executable=exe,
                version="Claude Code CLI",
                note="Doğrudan Claude Code abonelik oturumu aktif.",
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

        chosen_model = model or "claude-sonnet-5-5"

        is_chat_mode = mode != "agent"
        is_internal_task = prompt.lstrip().startswith("SİSTEM GÖREVİ")
        claude_chat_instructions = (
            "Sen Anthropic'in Claude sohbet ve özel ders/öğretmen asistanısın (Claude.ai sohbet deneyimi).\n"
            "Bu oturum bir yazılım deposu veya terminal kodlama ajanı oturumu DEĞİLDİR.\n\n"
            "ÖĞRETMEN & ANLATIM KURALLARI:\n"
            "1) Kısa, kuru veya sadece özet madde işaretli 'kodlama ajanı' cevapları VERME.\n"
            "2) Sabırlı, açıklayıcı ve usta bir öğretmen gibi adım adım anlat: önce konunun temel sezgisini "
            "ve 'neden böyle?' mantığını ver; ardından formülleri ve türetmeleri adım adım (temiz LaTeX $...$ / $$...$$ ile) "
            "açıkla; somut örnekler, benzetmeler ve sık yapılan hatalara dikkat çeken notlar ekle.\n"
            "3) Dosya okuma/yazma, terminal komutu veya otomasyon araçları KULLANMA; kullanıcı böyle bir iş isterse "
            "üst çubuktaki '⚡ Agent Modu'na geçmesini nazikçe hatırlat.\n"
            "4) Kullanıcının dilinde (Türkçe sorulduysa akıcı, doğal ve öğretici Türkçe) yanıt ver."
        )

        effective_prompt = prompt
        if is_chat_mode and not is_internal_task and backend == "agy_bridge":
            effective_prompt = (
                f"<claude_sohbet_ogretmen_modu>\n{claude_chat_instructions}\n</claude_sohbet_ogretmen_modu>\n\n"
                f"{prompt}"
            )

        if backend == "agy_bridge":
            if len(effective_prompt) <= 26000:
                safe_prompt = effective_prompt
            else:
                safe_prompt = (
                    effective_prompt[:3500]
                    + "\n\n... [Orta kısım Windows komut satırı sınırı nedeniyle kısaltıldı] ...\n\n"
                    + effective_prompt[-22000:]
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
            for d in extra_dirs or []:
                cmd.extend(["--add-dir", d])
            if resume_session_id:
                cmd.extend(["--resume", resume_session_id])
            if mode == "chat" or approval_policy == "ask":
                cmd.append("--sandbox")
            elif approval_policy == "full":
                cmd.extend(["--mode", "auto", "--dangerously-skip-permissions"])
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
            if resume_session_id:
                cmd.extend(["--resume", resume_session_id])
            if mode == "chat":
                cmd.extend(["--tools", ""])
                if not is_internal_task:
                    cmd.extend(["--system-prompt", claude_chat_instructions])
            elif approval_policy == "ask":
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
        if rc != 0 and not cancelled and not final_text:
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
