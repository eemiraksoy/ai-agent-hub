from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from server.providers.base import (
    AdapterRunResult,
    BaseCLIAdapter,
    ProviderHealth,
    StreamCallback,
    find_executable,
)


def parse_codex_jsonl_line(line: str, state: dict[str, Any]) -> list[dict[str, Any]]:
    """
    `codex exec --json` NDJSON olaylarını gerçek zamanlı metin ve araç kartlarına dönüştürür.
    """
    events: list[dict[str, Any]] = []
    stripped = line.strip()
    if not stripped:
        return events

    if not stripped.startswith("{"):
        state["plain_lines"].append(stripped)
        return events

    try:
        obj = json.loads(stripped)
    except Exception:
        state["plain_lines"].append(stripped)
        return events

    ev_type = obj.get("type", "")

    # 1. Thread / Session ID
    if ev_type == "thread.started" and obj.get("thread_id"):
        state["session_id"] = str(obj["thread_id"])
        return events
    if ev_type == "session_meta":
        payload = obj.get("payload") or {}
        if payload.get("session_id"):
            state["session_id"] = str(payload["session_id"])
        return events

    # 2. Granular delta events (if emitted by newer codex builds)
    if ev_type in ("agent_message.delta", "response.output_text.delta"):
        delta = obj.get("delta") or obj.get("text") or ""
        if delta:
            state["got_deltas"] = True
            state["text_parts"].append(str(delta))
            events.append({"type": "text_delta", "delta": str(delta)})
        return events

    # 3. Item lifecycle (`item.started`, `item.completed`)
    if ev_type in ("item.started", "item.completed"):
        item = obj.get("item") or {}
        itype = item.get("type", "")

        if itype in ("agent_message", "message"):
            if ev_type == "item.completed" and not state["got_deltas"]:
                txt = item.get("text")
                if not txt and isinstance(item.get("content"), list):
                    txt = "".join(
                        str(c.get("text", ""))
                        for c in item["content"]
                        if isinstance(c, dict) and c.get("type") in ("output_text", "text")
                    )
                if isinstance(txt, str) and txt.strip():
                    # Separate multiple commentary/final agent_message blocks cleanly
                    prefix = "\n\n" if state["text_parts"] else ""
                    chunk = prefix + txt.strip()
                    state["text_parts"].append(chunk)
                    events.append({"type": "text_delta", "delta": chunk})
            return events

        if itype == "command_execution" and ev_type == "item.completed":
            cmd_str = str(item.get("command") or "")
            tool_entry = {
                "name": "Terminal Komutu",
                "summary": cmd_str[:160],
                "status": "completed" if item.get("exit_code", 0) == 0 else "error",
            }
            state["tool_events"].append(tool_entry)
            events.append({"type": "tool_event", "tool": tool_entry})
            return events

        if itype == "file_change" and ev_type == "item.completed":
            changes = item.get("changes") or []
            paths: list[str] = []
            for ch in changes:
                if isinstance(ch, dict) and ch.get("path"):
                    p = str(ch["path"])
                    paths.append(p)
                    if p not in state["modified_files"]:
                        state["modified_files"].append(p)
            tool_entry = {
                "name": "Dosya Değişikliği",
                "summary": ", ".join(paths)[:160] or "Dosya güncellendi",
                "status": "completed",
            }
            state["tool_events"].append(tool_entry)
            events.append({"type": "tool_event", "tool": tool_entry})
            return events

        if itype == "mcp_tool_call" and ev_type == "item.completed":
            t_name = str(item.get("tool") or item.get("name") or "MCP Tool")
            tool_entry = {
                "name": t_name,
                "summary": str(item.get("server") or ""),
                "status": "completed",
            }
            state["tool_events"].append(tool_entry)
            events.append({"type": "tool_event", "tool": tool_entry})
            return events

    # 4. Errors
    if ev_type == "turn.failed":
        err = (obj.get("error") or {}).get("message") or "Codex turu başarısız oldu."
        state["error"] = str(err)
    elif ev_type == "error":
        state["error"] = str(obj.get("message") or obj)

    return events


class CodexCLIAdapter(BaseCLIAdapter):
    provider_id = "codex"
    label = "GPT (Codex)"

    CANDIDATES = [
        "codex",
        "codex.exe",
        r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe",
        r"%APPDATA%\npm\codex.cmd",
    ]

    def resolve_binary(self) -> str | None:
        return find_executable(self.CANDIDATES, self.get_custom_binary())

    async def check_health(self) -> ProviderHealth:
        exe = self.resolve_binary()
        if not exe:
            return ProviderHealth(
                provider=self.provider_id,
                label=self.label,
                installed=False,
                executable=None,
                note="OpenAI Codex CLI bulunamadı.",
                install_command="npm install -g @openai/codex",
                login_command="codex login",
            )
        return ProviderHealth(
            provider=self.provider_id,
            label=self.label,
            installed=True,
            executable=exe,
            version="Codex CLI",
            note="ChatGPT / OpenAI abonelik oturumu üzerinden hazır.",
        )

    def get_model_catalog(self) -> dict[str, Any]:
        home = Path(os.path.expanduser("~"))
        default_model = "gpt-6.3-astra"
        default_effort = "high"

        cfg_path = home / ".codex" / "config.toml"
        if cfg_path.is_file():
            try:
                cfg_txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
                m_mod = re.search(r'^\s*model\s*=\s*"([^"]+)"', cfg_txt, re.MULTILINE)
                m_eff = re.search(
                    r'^\s*model_reasoning_effort\s*=\s*"([^"]+)"', cfg_txt, re.MULTILINE
                )
                if m_mod:
                    default_model = m_mod.group(1).strip()
                if m_eff:
                    default_effort = m_eff.group(1).strip()
            except Exception:
                pass

        models_out: list[dict[str, Any]] = []
        cache_path = home / ".codex" / "models_cache.json"
        if cache_path.is_file():
            try:
                raw = json.loads(cache_path.read_text(encoding="utf-8", errors="ignore"))
                raw_list = raw.get("models", []) if isinstance(raw, dict) else []
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    slug = str(item.get("slug") or item.get("id") or "").strip()
                    if not slug or "auto-review" in slug:
                        continue
                    label = str(item.get("display_name") or slug).strip()
                    levels_raw = item.get("supported_reasoning_levels") or []
                    efforts = [
                        str(lv.get("effort"))
                        for lv in levels_raw
                        if isinstance(lv, dict) and lv.get("effort")
                    ]
                    if not efforts:
                        efforts = ["low", "medium", "high", "xhigh"]
                    def_eff = str(item.get("default_reasoning_level") or default_effort)
                    if def_eff not in efforts:
                        def_eff = efforts[min(1, len(efforts) - 1)]
                    models_out.append(
                        {
                            "id": slug,
                            "label": label,
                            "efforts": efforts,
                            "default_effort": def_eff,
                        }
                    )
            except Exception:
                pass

        if not models_out:
            models_out = [
                {
                    "id": default_model,
                    "label": "GPT-6.3-Astra",
                    "efforts": ["low", "medium", "high", "xhigh", "max"],
                    "default_effort": default_effort,
                }
            ]

        if not any(m["id"] == default_model for m in models_out):
            default_model = models_out[0]["id"]

        return {
            "provider": self.provider_id,
            "default_model": default_model,
            "default_effort": default_effort,
            "models": models_out,
        }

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
    ) -> AdapterRunResult:
        exe = self.resolve_binary()
        if not exe:
            return AdapterRunResult(
                text="",
                exit_code=127,
                error="Codex CLI bulunamadı.",
            )

        extra_flags: list[str] = []
        if model:
            extra_flags.extend(["-m", model])
        if reasoning_effort:
            extra_flags.extend(["-c", f'model_reasoning_effort="{reasoning_effort}"'])
        for img in image_paths or []:
            extra_flags.extend(["-i", img])

        if resume_session_id:
            if approval_policy == "full":
                policy_flags = ["--dangerously-bypass-approvals-and-sandbox", "--trust"]
            else:
                policy_flags = ["-c", 'approval_policy="never"']
            cmd = [
                exe,
                "exec",
                "resume",
                *policy_flags,
                *extra_flags,
                "--skip-git-repo-check",
                "--json",
                resume_session_id,
                "-",
            ]
        else:
            dir_flags: list[str] = []
            for d in extra_dirs or []:
                dir_flags.extend(["--add-dir", d])
            if approval_policy == "full":
                cmd = [
                    exe,
                    "exec",
                    *extra_flags,
                    *dir_flags,
                    "--skip-git-repo-check",
                    "--dangerously-bypass-approvals-and-sandbox",
                    "--trust",
                    "--json",
                    "-",
                ]
            elif approval_policy == "auto":
                # Route MCP & tool approvals through Codex automatic review (works in both Chat & Agent modes)
                cmd = [
                    exe,
                    "exec",
                    *extra_flags,
                    *dir_flags,
                    "--skip-git-repo-check",
                    "--approve-for-me",
                    "--trust",
                    "--json",
                    "-",
                ]
            else:
                sandbox_mode = "read-only"
                cmd = [
                    exe,
                    "exec",
                    "-c",
                    'approval_policy="never"',
                    *extra_flags,
                    *dir_flags,
                    "--skip-git-repo-check",
                    "--sandbox",
                    sandbox_mode,
                    "--json",
                    "-",
                ]

        state: dict[str, Any] = {
            "session_id": resume_session_id,
            "got_deltas": False,
            "text_parts": [],
            "plain_lines": [],
            "tool_events": [],
            "modified_files": [],
            "error": None,
        }

        async def _handle_line(line: str) -> None:
            for ev in parse_codex_jsonl_line(line, state):
                await on_event(ev)

        rc, stderr_text, cancelled = await self._spawn_and_stream_lines(
            run_id=run_id,
            cmd=cmd,
            cwd=cwd,
            stdin_text=prompt,
            on_stdout_line=_handle_line,
        )

        final_text = "".join(state["text_parts"]).strip()
        if not final_text and state["plain_lines"]:
            final_text = "\n".join(state["plain_lines"]).strip()

        err = state["error"]
        if rc != 0 and not cancelled and not final_text:
            err = err or stderr_text or f"Codex CLI hata kodu ile kapandı ({rc})."

        return AdapterRunResult(
            text=final_text,
            native_session_id=state["session_id"],
            tool_events=state["tool_events"],
            modified_files=state["modified_files"],
            exit_code=rc,
            error=err,
            cancelled=cancelled,
        )
