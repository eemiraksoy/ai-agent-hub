from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from server.providers.base import (
    AdapterRunResult,
    BaseCLIAdapter,
    ProviderHealth,
    StreamCallback,
    find_executable,
    hidden_subprocess_kwargs,
    kill_process_tree,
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
        preferred_default_model = "gpt-6.2-sol"
        preferred_default_effort = "medium"
        default_model = preferred_default_model
        default_effort = preferred_default_effort

        cfg_model: str | None = None
        cfg_effort: str | None = None
        cfg_path = home / ".codex" / "config.toml"
        if cfg_path.is_file():
            try:
                cfg_txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
                m_mod = re.search(r'^\s*model\s*=\s*"([^"]+)"', cfg_txt, re.MULTILINE)
                m_eff = re.search(
                    r'^\s*model_reasoning_effort\s*=\s*"([^"]+)"', cfg_txt, re.MULTILINE
                )
                if m_mod:
                    cfg_model = m_mod.group(1).strip()
                if m_eff:
                    cfg_effort = m_eff.group(1).strip()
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
                    if slug == preferred_default_model and preferred_default_effort in efforts:
                        def_eff = preferred_default_effort
                    else:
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
                    "label": "GPT-6.2-Sol",
                    "efforts": ["low", "medium", "high", "xhigh", "max"],
                    "default_effort": default_effort,
                }
            ]

        if not any(m["id"] == default_model for m in models_out):
            if cfg_model and any(m["id"] == cfg_model for m in models_out):
                default_model = cfg_model
                if cfg_effort:
                    default_effort = cfg_effort
            else:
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
        approval_callback: Callable[[dict[str, Any]], Awaitable[str]] | None = None,
    ) -> AdapterRunResult:
        exe = self.resolve_binary()
        if not exe:
            return AdapterRunResult(
                text="",
                exit_code=127,
                error="Codex CLI bulunamadı.",
            )

        # Use interactive `codex app-server` JSON-RPC so MCP tools (Gmail, etc.) and
        # real live Approve/Decline popups work cleanly instead of `approval_policy=never`!
        return await self._run_via_app_server(
            exe=exe,
            run_id=run_id,
            prompt=prompt,
            cwd=cwd,
            mode=mode,
            resume_session_id=resume_session_id,
            on_event=on_event,
            model=model,
            reasoning_effort=reasoning_effort,
            image_paths=image_paths,
            approval_policy=approval_policy,
            approval_callback=approval_callback,
        )

    async def _run_via_app_server(
        self,
        exe: str,
        run_id: str,
        prompt: str,
        cwd: str,
        mode: str,
        resume_session_id: str | None,
        on_event: StreamCallback,
        model: str | None,
        reasoning_effort: str | None,
        image_paths: list[str] | None,
        approval_policy: str,
        approval_callback: Callable[[dict[str, Any]], Awaitable[str]] | None,
    ) -> AdapterRunResult:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        # Scrub desktop Codex IPC env vars so standalone app-server never clashes with Codex Desktop
        for _k in (
            "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
            "CODEX_WINDOWS_REGISTERED_CORE",
            "CODEX_APP_TOOLS_PIPE_PATH",
            "CODEX_SESSION_ID",
            "CODEX_THREAD_ID",
            "CODEX_MCP_PARENT_BINDING",
            "CODEX_MCP_PARENT_PID",
        ):
            env.pop(_k, None)
        extra_env = self._run_extra_env.get(run_id)
        if extra_env:
            env.update(extra_env)

        if run_id in self._cancelled_runs:
            self._cancelled_runs.discard(run_id)
            return AdapterRunResult(
                text="",
                native_session_id=resume_session_id,
                exit_code=1,
                cancelled=True,
            )

        proc = await asyncio.create_subprocess_exec(
            exe,
            "app-server",
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=8 * 1024 * 1024,
            **hidden_subprocess_kwargs(),
        )
        self._active_procs[run_id] = proc
        if run_id in self._cancelled_runs:
            self._active_procs.pop(run_id, None)
            self._cancelled_runs.discard(run_id)
            if proc.pid:
                kill_process_tree(proc.pid)
            return AdapterRunResult(
                text="",
                native_session_id=resume_session_id,
                exit_code=1,
                cancelled=True,
            )
        assert proc.stdin is not None and proc.stdout is not None

        req_counter = 0

        async def _send_json(obj: dict[str, Any]) -> None:
            if proc.stdin is None or proc.returncode is not None:
                return
            payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
            proc.stdin.write(payload)
            await proc.stdin.drain()

        async def _send_request(method: str, params: dict[str, Any]) -> int:
            nonlocal req_counter
            req_counter += 1
            rid = req_counter
            await _send_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return rid

        async def _wait_for_response(expected_id: int, timeout: float = 20.0) -> dict[str, Any]:
            while True:
                line_b = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
                if not line_b:
                    raise RuntimeError("Codex app-server beklenmedik şekilde kapandı.")
                try:
                    msg = json.loads(line_b.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                if msg.get("id") == expected_id and ("result" in msg or "error" in msg):
                    return msg

        def _build_approval_response(method: str, params: dict[str, Any], decision: str) -> dict[str, Any]:
            accepted = decision == "accept"
            if method == "mcpServer/elicitation/request":
                return {"action": "accept" if accepted else "decline"}
            if method == "item/permissions/requestApproval":
                return {
                    "permissions": params.get("permissions", {}) if accepted else {},
                    "scope": "turn",
                }
            return {"decision": "accept" if accepted else "decline"}

        def _describe_approval(method: str, params: dict[str, Any]) -> tuple[str, str]:
            if method == "mcpServer/elicitation/request":
                server_name = str(params.get("serverName") or "MCP")
                msg_txt = str(params.get("message") or "").strip()
                meta = params.get("_meta") or {}
                tool_name = str(meta.get("toolName") or meta.get("tool") or server_name)
                return f"{tool_name} ({server_name})", msg_txt or "Harici araç kullanımı için onay istiyor."
            if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
                cmd_val = params.get("command") or params.get("parsedCmd") or ""
                if isinstance(cmd_val, list):
                    cmd_val = " ".join(str(x) for x in cmd_val)
                reason = str(params.get("reason") or "")
                return "Komut Çalıştırma", (f"{cmd_val}\n{reason}").strip() or "Terminal komutu çalıştırmak istiyor."
            if method in ("item/fileChange/requestApproval", "applyPatchApproval"):
                reason = str(params.get("reason") or "Dosya değişikliği yapmak istiyor.")
                return "Dosya Değişikliği", reason
            return method, str(params.get("reason") or params.get("message") or "İşlem için onay istiyor.")

        text_parts: list[str] = []
        got_deltas = False
        tool_events: list[dict[str, Any]] = []
        modified_files: list[str] = []
        thread_id: str | None = resume_session_id
        error_msg: str | None = None
        cancelled = False

        is_chat_mode = mode != "agent"
        if approval_policy == "full":
            sandbox_mode = "danger-full-access"
            rpc_approval_policy = "on-request"
        elif approval_policy == "ask":
            sandbox_mode = "read-only"
            rpc_approval_policy = "untrusted"
        else:
            sandbox_mode = "workspace-write"
            rpc_approval_policy = "on-request"

        chat_base_instructions = (
            "Sen OpenAI'ın ChatGPT sohbet ve ders çalışma asistanısın (Web ChatGPT deneyimi).\n\n"
            "ANLATIM VE İLETİŞİM TARZIN:\n"
            "1) Kısa, kuru veya sadece özet madde işaretli cevaplar VERME.\n"
            "2) Web ChatGPT gibi sıcak, akıcı, geniş, sezgisel ve pedagojik anlat: önce temel sezgiyi ver, "
            "sonra matematiksel/teknik açıklamayı adım adım yap, somut örnekler ve karşılaştırmalar ekle.\n"
            "3) Matematiksel ifadeleri temiz LaTeX ($...$ ve $$...$$) ile yaz; başlıklar ve tablolarla okunabilirliği artır.\n"
            "4) Kullanıcının istediği her konuda (araştırma, web araması, eklenen PDF/dosya okuma, hesaplama, analiz, araç kullanımı) "
            "tam yetkinlikle yardımcı ol; gereksiz kısıtlama koyma.\n"
            "5) Kullanıcının dilinde (Türkçe sorulduysa doğal ve akıcı Türkçe) yanıt ver."
        )

        try:
            init_id = await _send_request(
                "initialize",
                {
                    "clientInfo": {"name": "relay", "version": "1.3.1"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            await _wait_for_response(init_id, timeout=15.0)
            await _send_json({"jsonrpc": "2.0", "method": "initialized", "params": {}})

            # Resume existing thread or start a new one
            started_ok = False
            if resume_session_id:
                res_params: dict[str, Any] = {
                    "threadId": resume_session_id,
                    "cwd": cwd,
                    "approvalPolicy": rpc_approval_policy,
                    "sandbox": sandbox_mode,
                }
                if model:
                    res_params["model"] = model
                if is_chat_mode:
                    res_params["baseInstructions"] = chat_base_instructions
                    res_params["developerInstructions"] = chat_base_instructions
                rid = await _send_request("thread/resume", res_params)
                resp = await _wait_for_response(rid, timeout=20.0)
                if "result" in resp and isinstance(resp["result"], dict):
                    t_obj = resp["result"].get("thread") or {}
                    thread_id = str(t_obj.get("id") or resume_session_id)
                    started_ok = True

            if resume_session_id and not started_ok:
                # Never silently start a fresh Codex thread with a resume-only prompt (loses history)!
                # Return error + exit_code=1 so turn_runner rebuilds full handoff history cleanly.
                raise RuntimeError(
                    "Codex oturumu zaman aşımına uğradı veya bulunamadı; tam geçmişle yeniden deneniyor."
                )

            if not started_ok:
                st_params: dict[str, Any] = {
                    "cwd": cwd,
                    "approvalPolicy": rpc_approval_policy,
                    "sandbox": sandbox_mode,
                }
                if model:
                    st_params["model"] = model
                if is_chat_mode:
                    st_params["baseInstructions"] = chat_base_instructions
                    st_params["developerInstructions"] = chat_base_instructions
                sid = await _send_request("thread/start", st_params)
                resp = await _wait_for_response(sid, timeout=20.0)
                if "error" in resp:
                    raise RuntimeError(str(resp["error"].get("message") or resp["error"]))
                t_obj = (resp.get("result") or {}).get("thread") or {}
                thread_id = str(t_obj.get("id") or "")

            if not thread_id:
                raise RuntimeError("Codex oturumu başlatılamadı (threadId boş).")

            # Build turn inputs (text + optional local images)
            turn_inputs: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for img in image_paths or []:
                turn_inputs.append({"type": "localImage", "path": img})

            turn_params: dict[str, Any] = {
                "threadId": thread_id,
                "input": turn_inputs,
                "cwd": cwd,
                "approvalPolicy": rpc_approval_policy,
            }
            if model:
                turn_params["model"] = model
            if reasoning_effort:
                turn_params["effort"] = reasoning_effort

            tid_req = await _send_request("turn/start", turn_params)

            # Main event loop until turn/completed
            turn_completed = False
            while True:
                line_b = await proc.stdout.readline()
                if not line_b:
                    break
                raw = line_b.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue

                # Response to our turn/start request
                if msg.get("id") == tid_req and "error" in msg:
                    error_msg = str(msg["error"].get("message") or msg["error"])
                    break

                method = msg.get("method")
                params = msg.get("params") or {}

                # 1. Server-initiated interactive approval request!
                if "id" in msg and isinstance(method, str):
                    req_id = msg["id"]
                    if method in (
                        "mcpServer/elicitation/request",
                        "item/commandExecution/requestApproval",
                        "item/fileChange/requestApproval",
                        "item/permissions/requestApproval",
                        "applyPatchApproval",
                        "execCommandApproval",
                    ):
                        title, detail = _describe_approval(method, params)
                        if approval_policy == "full":
                            decision = "accept"
                        elif approval_callback is None:
                            decision = "decline"
                        else:
                            decision = await approval_callback(
                                {
                                    "id": str(uuid.uuid4()),
                                    "method": method,
                                    "title": title,
                                    "detail": detail,
                                }
                            )
                        reply = _build_approval_response(method, params, decision)
                        await _send_json({"jsonrpc": "2.0", "id": req_id, "result": reply})
                        continue
                    elif method == "item/tool/requestUserInput":
                        await _send_json({"jsonrpc": "2.0", "id": req_id, "result": {"answers": {}}})
                        continue

                # 2. Streaming agent text deltas & live reasoning summary deltas
                if method == "item/agentMessage/delta":
                    delta = str(params.get("delta") or "")
                    if delta:
                        got_deltas = True
                        text_parts.append(delta)
                        await on_event({"type": "text_delta", "delta": delta})
                    continue

                if method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
                    r_delta = str(params.get("delta") or "")
                    if r_delta:
                        delta_iid = str(params.get("itemId") or "")
                        matched_th = None
                        if delta_iid:
                            matched_th = next(
                                (te for te in reversed(tool_events) if te.get("item_id") == delta_iid),
                                None,
                            )
                        elif tool_events and tool_events[-1].get("name") == "thinking":
                            matched_th = tool_events[-1]

                        prev_buf = matched_th.get("_raw", "") if matched_th is not None else ""
                        new_buf = prev_buf + r_delta
                        lines = [ln.strip() for ln in new_buf.splitlines() if ln.strip()]
                        snippet = lines[-1][-140:] if lines else "Düşünülüyor..."
                        is_upd = matched_th is not None
                        cur_iid = (matched_th.get("item_id") if matched_th is not None else "") or delta_iid
                        if matched_th is not None:
                            matched_th["summary"] = snippet
                            matched_th["status"] = "running"
                            matched_th["update_last"] = True
                            matched_th["_raw"] = new_buf[-600:]
                        else:
                            tool_events.append(
                                {
                                    "name": "thinking",
                                    "summary": snippet,
                                    "status": "running",
                                    "item_id": cur_iid,
                                    "update_last": False,
                                    "_raw": new_buf[-600:],
                                }
                            )
                        if not is_upd or len(r_delta) >= 30 or "\n" in r_delta or len(new_buf) % 45 < len(r_delta):
                            await on_event(
                                {
                                    "type": "tool_event",
                                    "tool": {
                                        "name": "thinking",
                                        "summary": snippet,
                                        "status": "running",
                                        "item_id": cur_iid,
                                        "update_last": is_upd,
                                    },
                                }
                            )
                    continue

                # 3. Tool calls / steps started or completed
                if method in ("item/started", "item/completed"):
                    item = params.get("item") or {}
                    itype = str(item.get("type") or "")
                    item_id = str(item.get("id") or "")
                    if method == "item/started" and itype == "reasoning":
                        t_entry = {
                            "name": "thinking",
                            "summary": "Düşünülüyor...",
                            "status": "running",
                            "item_id": item_id,
                            "update_last": False,
                            "_raw": "",
                        }
                        tool_events.append(t_entry)
                        await on_event(
                            {
                                "type": "tool_event",
                                "tool": {
                                    "name": "thinking",
                                    "summary": "Düşünülüyor...",
                                    "status": "running",
                                    "item_id": item_id,
                                    "update_last": False,
                                },
                            }
                        )
                    elif method == "item/started" and itype == "agentMessage":
                        # Separate consecutive agentMessage blocks cleanly so previous unfinished
                        # text never glues directly onto the next block (e.g. "\end{bmatrix}Sambo")
                        if text_parts and not text_parts[-1].endswith("\n"):
                            text_parts.append("\n\n")
                            await on_event({"type": "text_delta", "delta": "\n\n"})
                    elif method == "item/started" and itype in (
                        "mcpToolCall",
                        "commandExecution",
                        "fileChange",
                        "webSearch",
                    ):
                        t_name = (
                            str(item.get("tool") or item.get("name") or itype)
                            if itype == "mcpToolCall"
                            else itype
                        )
                        t_sum = str(
                            item.get("server")
                            or item.get("command")
                            or item.get("query")
                            or ""
                        )[:160]
                        t_entry = {"name": t_name, "summary": t_sum, "status": "running", "item_id": item_id}
                        tool_events.append(t_entry)
                        await on_event({"type": "tool_event", "tool": {k: v for k, v in t_entry.items() if not k.startswith("_")}})
                    elif method == "item/completed":
                        if itype == "agentMessage" and not got_deltas:
                            txt = str(item.get("text") or "")
                            if txt:
                                text_parts.append(txt)
                                await on_event({"type": "text_delta", "delta": txt})
                        elif itype == "fileChange":
                            for ch in item.get("changes") or []:
                                if isinstance(ch, dict) and ch.get("path"):
                                    p = str(ch["path"])
                                    if p not in modified_files:
                                        modified_files.append(p)
                        if itype in ("reasoning", "commandExecution", "fileChange", "webSearch", "mcpToolCall"):
                            target_name = (
                                "thinking"
                                if itype == "reasoning"
                                else (str(item.get("tool") or item.get("name") or itype) if itype == "mcpToolCall" else itype)
                            )
                            matched_ev = None
                            if item_id:
                                matched_ev = next(
                                    (te for te in reversed(tool_events) if (te.get("item_id") or te.get("_item_id")) == item_id),
                                    None,
                                )
                            else:
                                matched_ev = next(
                                    (te for te in reversed(tool_events) if te.get("name") == target_name and te.get("status") == "running"),
                                    None,
                                )
                            if matched_ev is not None:
                                matched_ev["status"] = "completed"
                                await on_event(
                                    {
                                        "type": "tool_event",
                                        "tool": {
                                            "name": matched_ev["name"],
                                            "summary": matched_ev.get("summary") or "",
                                            "status": "completed",
                                            "item_id": matched_ev.get("item_id") or matched_ev.get("_item_id") or "",
                                            "update_last": True,
                                        },
                                    }
                                )
                    continue

                if method == "error":
                    err_obj = params.get("error") or {}
                    err_txt = str(err_obj.get("message") or params.get("message") or "")
                    if params.get("willRetry"):
                        # Codex is retrying the response from scratch after a transient stream error:
                        # discard partial half-written output so it never glues onto the fresh reply!
                        if text_parts:
                            text_parts.clear()
                            got_deltas = False
                            await on_event({"type": "text_reset"})
                    elif err_txt:
                        error_msg = err_txt
                    continue

                if method == "turn/completed":
                    turn_completed = True
                    turn_obj = params.get("turn") or {}
                    if turn_obj.get("status") == "failed":
                        err_obj = turn_obj.get("error") or {}
                        error_msg = str(err_obj.get("message") or error_msg or "Codex yanıtı başarısız oldu.")
                    elif turn_obj.get("status") == "interrupted":
                        cancelled = True
                    break

            if not turn_completed and not error_msg and not cancelled:
                if run_id in self._cancelled_runs:
                    cancelled = True
                else:
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                    error_msg = (
                        f"Codex oturumu yanıt tamamlanmadan sonlandı (çıkış kodu: {proc.returncode})."
                    )

        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:
            if run_id in self._cancelled_runs:
                cancelled = True
            else:
                error_msg = str(exc).strip() or f"Codex zaman aşımı veya bağlantı hatası ({type(exc).__name__})"
        finally:
            self._active_procs.pop(run_id, None)
            if run_id in self._cancelled_runs:
                cancelled = True
                self._cancelled_runs.discard(run_id)
            if proc.returncode is None:
                if proc.pid:
                    kill_process_tree(proc.pid)
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass

        final_text = "".join(text_parts).strip()
        rc = 1 if (error_msg is not None or cancelled) else 0
        clean_tools = [{k: v for k, v in t.items() if k not in ("_raw", "update_last")} for t in tool_events]
        return AdapterRunResult(
            text=final_text,
            native_session_id=thread_id,
            tool_events=clean_tools,
            modified_files=modified_files,
            exit_code=rc,
            error=error_msg,
            cancelled=cancelled,
        )
