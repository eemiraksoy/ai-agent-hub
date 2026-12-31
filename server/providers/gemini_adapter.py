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

    def _emit_text_chunk(txt: str) -> None:
        if not txt:
            return
        if state.get("need_para_sep") and state["text_parts"]:
            last_piece = "".join(state["text_parts"][-2:])
            if last_piece and not last_piece.endswith("\n\n"):
                sep = "\n" if last_piece.endswith("\n") else "\n\n"
                if not txt.startswith("\n"):
                    state["text_parts"].append(sep)
                    events.append({"type": "text_delta", "delta": sep})
        state["need_para_sep"] = False
        state["got_stream_deltas"] = True
        state["text_parts"].append(txt)
        events.append({"type": "text_delta", "delta": txt})

    def _emit_thinking_delta(chunk: str, start_new: bool = False) -> None:
        buf = "" if start_new else str(state.get("_thinking_buf") or "")
        if chunk:
            buf += chunk
        state["_thinking_buf"] = buf
        # Extract last readable line/snippet (~140 chars) for live UI status
        lines = [ln.strip() for ln in buf.splitlines() if ln.strip()]
        snippet = lines[-1][-140:] if lines else "Düşünülüyor..."
        last_sent = int(state.get("_thinking_sent_len") or 0)
        if not start_new and chunk and (len(buf) - last_sent) < 40 and "\n" not in chunk:
            return
        state["_thinking_sent_len"] = len(buf)
        t_entry = {
            "name": "thinking",
            "summary": snippet,
            "status": "running",
            "update_last": (not start_new) and bool(state["tool_events"] and state["tool_events"][-1].get("name") == "thinking"),
        }
        if t_entry["update_last"]:
            state["tool_events"][-1] = t_entry
        else:
            state["tool_events"].append(t_entry)
        events.append({"type": "tool_event", "tool": t_entry})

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
                        _emit_text_chunk(td)
                elif stype in ("agent_thought", "thinking"):
                    td = str(su.get("text_delta") or su.get("summary") or "")
                    if td:
                        _emit_thinking_delta(td, start_new=False)
                elif stype and stype != "user_input":
                    st_state = str(su.get("state") or "").upper()
                    t_sum = str(su.get("tool_name") or su.get("summary") or "")[:140]
                    if st_state == "RUNNING":
                        if state["text_parts"]:
                            state["need_para_sep"] = True
                        t_entry = {"name": stype, "summary": t_sum, "status": "running", "update_last": False}
                        state["tool_events"].append(t_entry)
                        events.append({"type": "tool_event", "tool": t_entry})
                    elif st_state == "DONE":
                        if state["text_parts"]:
                            state["need_para_sep"] = True
                        is_upd = bool(
                            state["tool_events"]
                            and state["tool_events"][-1].get("name") == stype
                            and state["tool_events"][-1].get("status") == "running"
                        )
                        t_entry = {
                            "name": stype,
                            "summary": t_sum,
                            "status": "completed",
                            "update_last": is_upd,
                        }
                        if is_upd:
                            state["tool_events"][-1] = t_entry
                        else:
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
        if isinstance(inner, dict):
            itype = inner.get("type")
            if itype == "content_block_start":
                cb = inner.get("content_block") or {}
                cb_type = cb.get("type")
                if cb_type == "thinking":
                    # Wait until actual non-empty thinking_delta text arrives; Claude 5.x
                    # often emits empty encrypted thinking blocks without readable text.
                    state["_thinking_buf"] = ""
                    state["_thinking_sent_len"] = 0
                    state["_thinking_new_block"] = True
                elif cb_type == "text" and state["text_parts"]:
                    state["need_para_sep"] = True
            elif itype == "content_block_delta":
                delta_obj = inner.get("delta") or {}
                dtype = delta_obj.get("type")
                if dtype == "text_delta" and delta_obj.get("text"):
                    _emit_text_chunk(str(delta_obj["text"]))
                elif dtype == "thinking_delta" and delta_obj.get("thinking"):
                    is_new = bool(state.pop("_thinking_new_block", False))
                    _emit_thinking_delta(str(delta_obj["thinking"]), start_new=is_new)
            elif itype == "content_block_stop":
                if (
                    state["tool_events"]
                    and state["tool_events"][-1].get("name") == "thinking"
                    and state["tool_events"][-1].get("status") == "running"
                ):
                    state["tool_events"][-1]["status"] = "completed"
                    events.append(
                        {
                            "type": "tool_event",
                            "tool": {
                                "name": "thinking",
                                "summary": state["tool_events"][-1].get("summary") or "",
                                "status": "completed",
                                "update_last": True,
                            },
                        }
                    )
                if state["text_parts"]:
                    state["need_para_sep"] = True
        return events

    if ev_type == "content_block_delta":
        delta_obj = obj.get("delta") or {}
        if delta_obj.get("text"):
            _emit_text_chunk(str(delta_obj["text"]))
        elif delta_obj.get("thinking"):
            _emit_thinking_delta(str(delta_obj["thinking"]), start_new=False)
        return events

    if ev_type == "message":
        if obj.get("role") == "assistant" and obj.get("content"):
            txt = str(obj["content"])
            if obj.get("delta"):
                _emit_text_chunk(txt)
            elif not state["got_stream_deltas"]:
                _emit_text_chunk(txt)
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
                    _emit_text_chunk(str(block["text"]))
                elif btype == "thinking" and block.get("thinking") and not state.get("_thinking_buf"):
                    _emit_thinking_delta(str(block["thinking"]), start_new=True)
                elif btype == "tool_use":
                    if state["text_parts"]:
                        state["need_para_sep"] = True
                    t_name = str(block.get("name") or "tool")
                    t_input = block.get("input") or {}
                    t_event = _extract_tool_event(t_name, t_input, state)
                    events.append({"type": "tool_event", "tool": t_event})
                    if t_name.lower() in ("agent", "task", "invoke_subagent"):
                        tid_raw = str(block.get("id") or f"sa_{len(state['tool_events'])}")
                        state.setdefault("_native_subagent_ids", set()).add(tid_raw)
                        sa_desc = str(t_input.get("description") or t_input.get("Role") or t_input.get("role") or "").strip()
                        sa_type = str(t_input.get("subagent_type") or t_input.get("TypeName") or "").strip()
                        sa_role = sa_desc or sa_type or "Alt Agent"
                        sa_prompt = str(t_input.get("prompt") or t_input.get("Prompt") or "").strip()
                        low_r = f"{sa_role} {sa_type}".lower()
                        sa_icon = (
                            "🔍" if any(k in low_r for k in ("explore", "research", "araştır", "incele"))
                            else "🛡️" if any(k in low_r for k in ("audit", "review", "denet", "kontrol", "test"))
                            else "⚙️" if any(k in low_r for k in ("code", "kod", "build", "plan"))
                            else "🤖"
                        )
                        events.append(
                            {
                                "type": "subagent_event",
                                "node_id": f"native_{tid_raw}",
                                "role": sa_role[:48],
                                "icon": sa_icon,
                                "task": sa_prompt[:600],
                                "status": "running",
                                "activity": f"⚡ {sa_desc or 'Alt agent çalışıyor...'}"[:140],
                            }
                        )
        elif isinstance(content, str) and content and not state["got_stream_deltas"]:
            _emit_text_chunk(content)
        return events

    if ev_type == "user":
        tracked_sa = state.get("_native_subagent_ids")
        if tracked_sa:
            msg = obj.get("message") or obj
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    tuid = str(block.get("tool_use_id") or "")
                    if tuid not in tracked_sa:
                        continue
                    tracked_sa.discard(tuid)
                    raw_c = block.get("content")
                    if isinstance(raw_c, list):
                        res_txt = "\n".join(
                            str(p.get("text") or "") for p in raw_c if isinstance(p, dict) and p.get("text")
                        ).strip()
                    else:
                        res_txt = str(raw_c or "").strip()
                    is_err = bool(block.get("is_error"))
                    events.append(
                        {
                            "type": "subagent_event",
                            "node_id": f"native_{tuid}",
                            "status": "failed" if is_err else "completed",
                            "activity": (
                                f"❌ Hata: {res_txt[:100]}" if is_err else f"✅ Tamamlandı ({len(res_txt)} kr)"
                            ),
                            "output": res_txt[:12000],
                            "error": res_txt[:400] if is_err else None,
                        }
                    )
        return events

    if ev_type in ("tool_use", "tool_call"):
        if state["text_parts"]:
            state["need_para_sep"] = True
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
        # Prefer human-readable description/toolSummary (e.g. Claude Bash description, Gemini toolSummary)
        for k in ("description", "toolSummary", "summary", "file_path", "path", "Path", "command", "CommandLine", "query", "pattern"):
            val = params.get(k)
            if isinstance(val, str) and val.strip():
                summary = " ".join(val.strip().splitlines())[:140]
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
            "default_model": "gemini-4-neon",
            "default_effort": "medium",
            "models": [
                {
                    "id": "gemini-4-neon",
                    "label": "Gemini 4 Neon (Derin Akıl Yürütme)",
                    "efforts": ["low", "medium", "high", "xhigh"],
                    "default_effort": "medium",
                },
                {
                    "id": "gemini-4-carbon",
                    "label": "Gemini 4 Carbon",
                    "efforts": ["low", "medium", "high"],
                    "default_effort": "medium",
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
            elif approval_policy == "ask":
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
        if rc != 0 and not cancelled:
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
