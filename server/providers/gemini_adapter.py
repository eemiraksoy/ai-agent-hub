from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from server.providers.base import (
    AdapterRunResult,
    BaseCLIAdapter,
    ProviderHealth,
    StreamCallback,
    find_executable,
)


def parse_gemini_or_agy_jsonl_line(
    line: str,
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Antigravity CLI (`agy.exe`), Google Gemini CLI (`gemini`) ve Claude Code (`claude.exe`)
    NDJSON (`stream-json`) çıktılarını tek bir ortak akışa çevirir.
    """
    events: list[dict[str, Any]] = []
    stripped = line.strip()
    if not stripped:
        return events

    if not stripped.startswith("{"):
        state["plain_lines"].append(stripped)
        events.append({"type": "text_delta", "delta": stripped + "\n"})
        return events

    try:
        obj = json.loads(stripped)
    except Exception:
        state["plain_lines"].append(stripped)
        events.append({"type": "text_delta", "delta": stripped + "\n"})
        return events

    # Oturum kimliği yakalama (agy: conversation_id, claude/gemini: session_id)
    for key in ("session_id", "conversation_id", "sessionId", "conversationId"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            state["session_id"] = val.strip()

    # ------------------------------------------------------------------
    # A) Antigravity CLI (`agy.exe`) gerçek `event` şeması:
    #    {"event":"init", "conversation_id":"..."}
    #    {"event":"step_update", "step_update":{"step_type":"agent_response","text_delta":"..."}}
    #    {"event":"result", "result":{"status":"SUCCESS","response":"..."}}
    # ------------------------------------------------------------------
    agy_event = obj.get("event")
    if isinstance(agy_event, str):
        if agy_event == "step_update":
            su = obj.get("step_update") or {}
            if isinstance(su, dict):
                if su.get("conversation_id"):
                    state["session_id"] = str(su["conversation_id"])
                stype = str(su.get("step_type") or "")
                if stype == "agent_response":
                    td = su.get("text_delta")
                    if isinstance(td, str) and td:
                        state["got_stream_deltas"] = True
                        state["text_parts"].append(td)
                        events.append({"type": "text_delta", "delta": td})
                elif stype and stype != "user_input" and su.get("state") == "DONE":
                    t_entry = {
                        "name": stype,
                        "summary": str(su.get("tool_name") or su.get("summary") or ""),
                        "status": "completed",
                    }
                    state["tool_events"].append(t_entry)
                    events.append({"type": "tool_event", "tool": t_entry})
            return events

        if agy_event == "result":
            res_dict = obj.get("result")
            if isinstance(res_dict, dict):
                if res_dict.get("conversation_id"):
                    state["session_id"] = str(res_dict["conversation_id"])
                status = str(res_dict.get("status") or "SUCCESS").upper()
                resp_txt = res_dict.get("response")
                if status not in ("SUCCESS", "OK", "DONE") and res_dict.get("error"):
                    state["error"] = str(res_dict["error"])
                elif isinstance(resp_txt, str) and resp_txt.strip() and not state["text_parts"]:
                    state["text_parts"].append(resp_txt)
                    events.append({"type": "text_delta", "delta": resp_txt})
            return events

        if agy_event == "init":
            return events

    # ------------------------------------------------------------------
    # B) Claude Code & Gemini CLI `type` şeması
    # ------------------------------------------------------------------
    ev_type = obj.get("type", "")

    if ev_type == "stream_event":
        inner = obj.get("event") or {}
        if isinstance(inner, dict) and inner.get("type") == "content_block_delta":
            delta_obj = inner.get("delta") or {}
            if delta_obj.get("type") == "text_delta" and delta_obj.get("text"):
                txt = str(delta_obj["text"])
                state["got_stream_deltas"] = True
                state["text_parts"].append(txt)
                events.append({"type": "text_delta", "delta": txt})
        return events

    if ev_type == "content_block_delta":
        delta_obj = obj.get("delta") or {}
        if delta_obj.get("text"):
            txt = str(delta_obj["text"])
            state["got_stream_deltas"] = True
            state["text_parts"].append(txt)
            events.append({"type": "text_delta", "delta": txt})
        return events

    if ev_type == "message":
        if obj.get("role") == "assistant" and obj.get("content"):
            txt = str(obj["content"])
            if obj.get("delta"):
                state["got_stream_deltas"] = True
                state["text_parts"].append(txt)
                events.append({"type": "text_delta", "delta": txt})
            elif not state["got_stream_deltas"]:
                state["text_parts"].append(txt)
                events.append({"type": "text_delta", "delta": txt})
        return events

    if ev_type == "assistant":
        msg = obj.get("message") or obj
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text" and block.get("text") and not state["got_stream_deltas"]:
                    txt = str(block["text"])
                    state["text_parts"].append(txt)
                    events.append({"type": "text_delta", "delta": txt})
                elif btype == "tool_use":
                    t_event = _extract_tool_event(
                        block.get("name", "tool"),
                        block.get("input") or {},
                        state,
                    )
                    events.append({"type": "tool_event", "tool": t_event})
        elif isinstance(content, str) and content and not state["got_stream_deltas"]:
            state["text_parts"].append(content)
            events.append({"type": "text_delta", "delta": content})
        return events

    if ev_type in ("tool_use", "tool_call"):
        name = obj.get("tool_name") or obj.get("name") or "tool"
        params = obj.get("parameters") or obj.get("input") or {}
        t_event = _extract_tool_event(str(name), params, state)
        events.append({"type": "tool_event", "tool": t_event})
        return events

    if ev_type == "result":
        res_payload = obj.get("result")
        if obj.get("is_error"):
            state["error"] = str(res_payload or "Model hatası")
        else:
            res_txt = res_payload if isinstance(res_payload, str) else obj.get("response")
            if isinstance(res_txt, dict):
                res_txt = res_txt.get("response")
            if isinstance(res_txt, str) and res_txt.strip() and not state["text_parts"]:
                state["text_parts"].append(res_txt)
                events.append({"type": "text_delta", "delta": res_txt})
        return events

    if ev_type == "error":
        err_msg = obj.get("message") or (obj.get("error") or {}).get("message") or str(obj)
        state["error"] = str(err_msg)

    return events


def _extract_tool_event(name: str, params: Any, state: dict[str, Any]) -> dict[str, Any]:
    summary = ""
    if isinstance(params, dict):
        for k in ("file_path", "path", "Path", "command", "CommandLine", "query", "pattern"):
            if params.get(k):
                summary = str(params[k])[:140]
                break
        for fk in ("file_path", "path", "Path"):
            val = params.get(fk)
            if isinstance(val, str) and any(
                w in name.lower() for w in ("write", "edit", "replace", "create", "patch")
            ):
                if val not in state["modified_files"]:
                    state["modified_files"].append(val)
    tool_entry = {
        "name": name,
        "summary": summary or (str(params)[:120] if params else ""),
        "status": "completed",
    }
    state["tool_events"].append(tool_entry)
    return tool_entry


def prepare_agy_prompt_and_dirs(
    run_id: str,
    prompt: str,
    extra_dirs: list[str] | None,
) -> tuple[str, list[str], bool]:
    """
    Windows CreateProcess 32.767 karakter komut satırı sınırını aşan uzun sohbetlerde
    (`len(prompt) > 24000`) metnin ortasını KESMEK yerine, 100% eksiksiz tam geçmişi
    `data/handoff_cache/<run_id>.md` dosyasına yazar ve `--add-dir` ile `agy.exe`'ye verir.
    """
    dirs_out = list(extra_dirs or [])
    if len(prompt) <= 24000:
        return prompt, dirs_out, False

    cache_dir = Path(__file__).resolve().parent.parent.parent / "data" / "handoff_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(run_id))[:64]
    handoff_file = cache_dir / f"handoff_{safe_id}.md"
    handoff_file.write_text(prompt, encoding="utf-8")

    # Prune old handoff cache files (> 24h old or > 15 files) to protect disk & privacy
    try:
        import time as _time

        cutoff = _time.time() - 24 * 3600
        old_files = sorted(cache_dir.glob("handoff_*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        for idx, old_f in enumerate(old_files):
            if idx >= 15 or old_f.stat().st_mtime < cutoff:
                old_f.unlink(missing_ok=True)
    except Exception:
        pass

    cache_dir_str = str(cache_dir)
    if cache_dir_str not in dirs_out:
        dirs_out.append(cache_dir_str)

    top_part = prompt[:2000]
    tail_part = prompt[-14000:]
    safe_prompt = (
        f"{top_part}\n\n"
        "=== TAM SOHBET GEÇMİŞİ DOSYASI (HİÇBİR KISIM KESİLMEDİ) ===\n"
        f"Bu sohbetin **100% EKSİKSİZ TAM GEÇMİŞİ** ({len(prompt):,} karakter) Windows komut satırı "
        f"sınırına takılmaması için şu dosyaya kaydedildi:\n`{handoff_file}`\n\n"
        "ZORUNLU TALİMAT:\n"
        "1) Kullanıcının sorusunu yanıtlamadan önce bu dosyayı BAŞTAN SONA (büyükse parça parça veya "
        "ilgili terimleri arayıp okuyarak) mutlaka oku; konuşmanın ortasında geçen tasarım kararlarını, "
        "yöntemleri ve parametreleri kaçırma.\n"
        "2) 'Orta kısım kesildi / bana ulaşmadı' deme — tüm geçmiş yukarıdaki dosyada eksiksiz duruyor.\n"
        "3) Sadece bu dosyayı (ve varsa eklenen makale/dosyaları) OKU; kullanıcı açıkça kod/dosya "
        "değişikliği istemedikçe başka dosya yazma veya terminal komutu çalıştırma.\n"
        "=== AŞAĞIDA EN SON MESAJLAR VE GÜNCEL SORU YER ALIR ===\n\n"
        f"{tail_part}"
    )
    return safe_prompt, dirs_out, True


class GeminiCLIAdapter(BaseCLIAdapter):
    provider_id = "gemini"
    label = "Gemini"

    CANDIDATES = [
        "gemini",
        "gemini.cmd",
        r"%APPDATA%\npm\gemini.cmd",
        r"%LOCALAPPDATA%\agy\bin\agy.exe",
        "agy",
        "agy.exe",
    ]

    def resolve_binary_with_flavor(self) -> tuple[str | None, str]:
        exe = find_executable(self.CANDIDATES, self.get_custom_binary())
        if not exe:
            return None, "unknown"
        name = Path(exe).stem.lower()
        flavor = "agy" if "agy" in name else "gemini"
        return exe, flavor

    def resolve_binary(self) -> str | None:
        exe, _ = self.resolve_binary_with_flavor()
        return exe

    async def check_health(self) -> ProviderHealth:
        exe, flavor = self.resolve_binary_with_flavor()
        if not exe:
            return ProviderHealth(
                provider=self.provider_id,
                label=self.label,
                installed=False,
                executable=None,
                note="Gemini CLI veya Antigravity CLI (agy) bulunamadı.",
                install_command="npm install -g @google/gemini-cli",
                login_command="gemini",
            )

        version_note = "Antigravity CLI (agy)" if flavor == "agy" else "Gemini CLI"
        return ProviderHealth(
            provider=self.provider_id,
            label=self.label,
            installed=True,
            executable=exe,
            version=version_note,
            note=f"{version_note} üzerinden abonelik oturumu aktif.",
        )

    def get_model_catalog(self) -> dict[str, Any]:
        return {
            "provider": self.provider_id,
            "default_model": "gemini-4-carbon",
            "default_effort": "medium",
            "models": [
                {
                    "id": "gemini-4-carbon",
                    "label": "Gemini 4 Carbon",
                    "efforts": ["low", "medium", "high"],
                    "default_effort": "medium",
                },
                {
                    "id": "gemini-4-neon",
                    "label": "Gemini 4 Neon (Derin Akıl Yürütme)",
                    "efforts": ["low", "medium", "high", "xhigh"],
                    "default_effort": "high",
                },
                {
                    "id": "gemini-4-hydrogen",
                    "label": "Gemini 4 Hydrogen (Hızlı)",
                    "efforts": ["low", "medium", "high"],
                    "default_effort": "low",
                },
                {
                    "id": "gemini-pro-orchestrator",
                    "label": "Gemini Orchestrator",
                    "efforts": [],
                    "default_effort": None,
                },
            ],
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
        approval_callback: Any = None,
    ) -> AdapterRunResult:
        exe, flavor = self.resolve_binary_with_flavor()
        if not exe:
            return AdapterRunResult(
                text="",
                exit_code=127,
                error="Gemini CLI / agy.exe bulunamadı. Lütfen CLI Durum panelinden kontrol edin.",
            )

        if flavor == "agy":
            safe_prompt, effective_dirs, used_handoff_file = prepare_agy_prompt_and_dirs(
                run_id, prompt, extra_dirs
            )
            cmd = [
                exe,
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
            ]
            if model:
                cmd.extend(["--model", model])
            if reasoning_effort and model != "gemini-pro-orchestrator":
                cmd.extend(["--effort", reasoning_effort])
            for d in effective_dirs:
                cmd.extend(["--add-dir", d])
            if resume_session_id:
                cmd.extend(["--resume", resume_session_id])
            if approval_policy == "full":
                cmd.extend(["--mode", "auto", "--dangerously-skip-permissions"])
            elif approval_policy == "ask" and not used_handoff_file:
                cmd.append("--sandbox")
            else:
                cmd.extend(["--mode", "auto"])
            cmd.extend(["-p", safe_prompt])
            stdin_payload = None
        else:
            cmd = [exe, "--output-format", "stream-json"]
            if model:
                cmd.extend(["--model", model])
            if resume_session_id:
                cmd.extend(["--resume", resume_session_id])
            if mode == "agent" and approval_policy == "full":
                cmd.extend(["--approval-mode", "yolo"])
            elif mode == "agent" and approval_policy == "auto":
                cmd.extend(["--approval-mode", "auto_edit"])
            else:
                cmd.append("--sandbox")
            cmd.extend(["-p", "Yukarıdaki girdiyi yanıtla."])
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
            parsed_events = parse_gemini_or_agy_jsonl_line(line, state)
            for ev in parsed_events:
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
            err = err or stderr_text or f"Gemini CLI hata kodu ile kapandı ({rc})."

        return AdapterRunResult(
            text=final_text,
            native_session_id=state["session_id"],
            tool_events=state["tool_events"],
            modified_files=state["modified_files"],
            exit_code=rc,
            error=err,
            cancelled=cancelled,
        )
