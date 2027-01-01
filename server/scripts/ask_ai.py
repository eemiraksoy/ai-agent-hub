#!/usr/bin/env python3
"""
Relay Universal Cross-AI Consultation CLI (`ask_ai.py`).

Lets any AI (Gemini, Claude, Codex) consult any other AI model using existing
local CLI subscriptions (ZERO paid API keys):
  - Codex / GPT: astra (gpt-6.3-astra), sol (gpt-6.2-sol), codex, gpt
  - Claude Pro:  opus (claude-opus-5-6), sonnet (claude-sonnet-5-6),
                 fable (claude-fable-5-2), haiku (claude-haiku-5-5), claude
  - Gemini:      neon (gemini-4-neon), carbon (gemini-4-carbon),
                 hydrogen (gemini-4-hydrogen), gemini

Read-only by default and guarded against recursive consultation loops via
RELAY_CONSULT_DEPTH.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TARGET_ALIASES: dict[str, tuple[str, str]] = {
    # Codex / GPT
    "codex": ("codex", "gpt-6.3-astra"),
    "gpt": ("codex", "gpt-6.3-astra"),
    "chatgpt": ("codex", "gpt-6.3-astra"),
    "astra": ("codex", "gpt-6.3-astra"),
    "gpt-6.3-astra": ("codex", "gpt-6.3-astra"),
    "gpt-6.2-astra": ("codex", "gpt-6.2-astra"),
    "sol": ("codex", "gpt-6.2-sol"),
    "gpt-6.2-sol": ("codex", "gpt-6.2-sol"),
    # Claude Pro
    "claude": ("claude", "claude-sonnet-5-6"),
    "sonnet": ("claude", "claude-sonnet-5-6"),
    "sonnet-5.6": ("claude", "claude-sonnet-5-6"),
    "claude-sonnet-5-6": ("claude", "claude-sonnet-5-6"),
    "sonnet-5.5": ("claude", "claude-sonnet-5-5"),
    "claude-sonnet-5-5": ("claude", "claude-sonnet-5-5"),
    "opus": ("claude", "claude-opus-5-6"),
    "opus-5.6": ("claude", "claude-opus-5-6"),
    "claude-opus-5-6": ("claude", "claude-opus-5-6"),
    "opus-5.5": ("claude", "claude-opus-5-5"),
    "claude-opus-5-5": ("claude", "claude-opus-5-5"),
    "fable": ("claude", "claude-fable-5-2"),
    "fable-5.2": ("claude", "claude-fable-5-2"),
    "claude-fable-5-2": ("claude", "claude-fable-5-2"),
    "haiku": ("claude", "claude-haiku-5-5"),
    "haiku-5.5": ("claude", "claude-haiku-5-5"),
    "claude-haiku-5-5": ("claude", "claude-haiku-5-5"),
    # Gemini (Antigravity)
    "gemini": ("gemini", "gemini-4-neon"),
    "neon": ("gemini", "gemini-4-neon"),
    "gemini-4-neon": ("gemini", "gemini-4-neon"),
    "carbon": ("gemini", "gemini-4-carbon"),
    "gemini-4-carbon": ("gemini", "gemini-4-carbon"),
    "hydrogen": ("gemini", "gemini-4-hydrogen"),
    "gemini-4-hydrogen": ("gemini", "gemini-4-hydrogen"),
}

PROVIDER_BINARIES: dict[str, list[str]] = {
    "codex": [
        "codex.cmd",
        "codex.exe",
        "codex",
        r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe",
    ],
    "claude": [
        r"%USERPROFILE%\.local\bin\claude.exe",
        r"%USERPROFILE%\.claude\bin\claude.exe",
        "claude.exe",
        "claude.cmd",
        "claude",
    ],
    "gemini": [
        r"%LOCALAPPDATA%\agy\bin\agy.exe",
        "agy.exe",
        "agy",
    ],
}


def find_bin(provider: str) -> str:
    for cand in PROVIDER_BINARIES.get(provider, []):
        expanded = os.path.expandvars(cand)
        if os.path.sep in expanded or "/" in expanded:
            if Path(expanded).is_file():
                return expanded
        else:
            found = shutil.which(expanded)
            if found:
                return found
    raise FileNotFoundError(f"'{provider}' CLI bulunamadi.")


def resolve_target(target: str, model_override: str | None) -> tuple[str, str]:
    key = target.strip().lower()
    if key in TARGET_ALIASES:
        prov, default_model = TARGET_ALIASES[key]
        return prov, (model_override.strip() if model_override else default_model)
    if key.startswith("gpt-"):
        return "codex", key
    if key.startswith("claude-"):
        return "claude", key
    if key.startswith("gemini-"):
        return "gemini", key
    raise ValueError(
        f"Bilinmeyen hedef '{target}'. Ornekler: astra, opus, sonnet, fable, haiku, neon, carbon, hydrogen"
    )


def run_codex(
    exe: str,
    model: str,
    effort: str,
    prompt: str,
    cwd: str | None,
    resume: str | None,
    timeout: int,
    env: dict[str, str],
) -> tuple[int, str, str | None]:
    # Codex accepts low, medium, high, xhigh
    cx_effort = "xhigh" if effort == "max" else effort
    with tempfile.NamedTemporaryFile(prefix="relay_consult_", suffix=".txt", delete=False) as tf:
        out_file = Path(tf.name)
    try:
        if resume:
            cmd = [
                exe,
                "exec",
                "resume",
                resume,
                "-m",
                model,
                "-c",
                f'model_reasoning_effort="{cx_effort}"',
                "-c",
                'approval_policy="never"',
                "-c",
                'sandbox_mode="read-only"',
                "--skip-git-repo-check",
                "-o",
                str(out_file),
                "-",
            ]
        else:
            cmd = [
                exe,
                "exec",
                "-m",
                model,
                "-c",
                f'model_reasoning_effort="{cx_effort}"',
                "-c",
                'approval_policy="never"',
                "--sandbox",
                "read-only",
                "--skip-git-repo-check",
                "-o",
                str(out_file),
                "-",
            ]
        if cwd:
            cmd.extend(["-C", cwd])
        proc = subprocess.run(
            cmd,
            input=prompt,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m_sid = re.search(r"session id:\s*([0-9a-fA-F-]+)", combined)
        sid = m_sid.group(1) if m_sid else resume
        reply = out_file.read_text(encoding="utf-8", errors="replace").strip() if out_file.exists() else ""
        if not reply:
            reply = (proc.stdout or proc.stderr or "").strip()
        return proc.returncode, reply, sid
    finally:
        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass


def _parse_stream_json_reply(stdout_text: str) -> tuple[str, str | None, str | None]:
    sid: str | None = None
    result_text: str | None = None
    err_text: str | None = None
    parts: list[str] = []

    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if (obj.get("session_id") or obj.get("conversation_id")) and not sid:
            sid = str(obj.get("session_id") or obj.get("conversation_id"))
        # Antigravity (agy.exe) stream-json schema
        ev_name = obj.get("event")
        if ev_name == "step_update":
            su = obj.get("step_update") or {}
            if su.get("conversation_id") and not sid:
                sid = str(su["conversation_id"])
            if su.get("step_type") == "agent_response" and su.get("text_delta"):
                parts.append(str(su["text_delta"]))
            continue
        if ev_name == "result":
            res_obj = obj.get("result") or {}
            if res_obj.get("conversation_id") and not sid:
                sid = str(res_obj["conversation_id"])
            if str(res_obj.get("status") or "").upper() not in ("", "SUCCESS"):
                err_text = str(res_obj.get("error") or res_obj.get("response") or "Hata")
            elif isinstance(res_obj.get("response"), str) and res_obj["response"].strip():
                result_text = res_obj["response"].strip()
            continue

        etype = obj.get("type")
        if etype == "assistant":
            msg = obj.get("message") or {}
            for blk in msg.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                    parts.append(str(blk["text"]))
        elif etype == "message" and obj.get("role") == "assistant" and obj.get("content"):
            parts.append(str(obj["content"]))
        elif etype == "result":
            res = obj.get("result")
            if obj.get("is_error"):
                err_text = str(res or obj.get("error") or "Hata")
            elif isinstance(res, str) and res.strip():
                result_text = res.strip()

    final = result_text or "".join(parts).strip()
    return final, sid, err_text


def run_claude(
    exe: str,
    model: str,
    effort: str,
    prompt: str,
    cwd: str | None,
    add_dirs: list[str],
    resume: str | None,
    timeout: int,
    env: dict[str, str],
) -> tuple[int, str, str | None]:
    cmd = [
        exe,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model,
        "--effort",
        effort,
        "--tools",
        "Read,Glob,Grep",
    ]
    for d in add_dirs:
        if d and Path(d).exists():
            cmd.extend(["--add-dir", d])
    if resume:
        cmd.extend(["--resume", resume])

    proc = subprocess.run(
        cmd,
        input=prompt,
        cwd=cwd or None,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
        env=env,
    )
    reply, sid, err = _parse_stream_json_reply(proc.stdout or "")
    if err and not reply:
        reply = err
    if not reply:
        reply = (proc.stderr or proc.stdout or "").strip()
    return proc.returncode, reply, sid or resume


def run_gemini(
    exe: str,
    model: str,
    effort: str,
    prompt: str,
    cwd: str | None,
    add_dirs: list[str],
    resume: str | None,
    timeout: int,
    env: dict[str, str],
) -> tuple[int, str, str | None]:
    # agy supports low, medium, high, xhigh (depending on model)
    gm_effort = "high" if effort == "max" else effort
    cmd = [
        exe,
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--model",
        model,
        "--effort",
        gm_effort,
        "--sandbox",
    ]
    for d in add_dirs:
        if d and Path(d).exists():
            cmd.extend(["--add-dir", d])
    if resume:
        cmd.extend(["--resume", resume])

    # Avoid Windows 32KB command-line overflow for long prompts using an isolated per-call temp dir
    tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    try:
        if len(prompt) > 6000:
            tmp_dir_obj = tempfile.TemporaryDirectory(prefix="relay_gem_prompt_")
            tmp_prompt_file = Path(tmp_dir_obj.name) / "prompt.md"
            tmp_prompt_file.write_text(prompt, encoding="utf-8")
            cmd.extend(["--add-dir", tmp_dir_obj.name])
            cmd.extend(
                [
                    "-p",
                    f"Lütfen şu dosyadaki talimatı okuyup doğrudan yanıtla: {tmp_prompt_file}",
                ]
            )
        else:
            cmd.extend(["-p", prompt])

        proc = subprocess.run(
            cmd,
            cwd=cwd or None,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        reply, sid, err = _parse_stream_json_reply(proc.stdout or "")
        if err and not reply:
            reply = err
        if not reply:
            reply = (proc.stderr or proc.stdout or "").strip()
        return proc.returncode, reply, sid or resume
    finally:
        if tmp_dir_obj is not None:
            try:
                tmp_dir_obj.cleanup()
            except OSError:
                pass


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    depth = int(os.environ.get("RELAY_CONSULT_DEPTH", "0") or "0")
    if depth >= 1:
        print(
            "Hata: Ic ice (recursive) AI danismasi kota korumasi geregi engellendi.",
            file=sys.stderr,
        )
        return 3

    parser = argparse.ArgumentParser(
        description="Consult any local CLI AI (Astra/Codex, Claude Opus/Sonnet/Fable/Haiku, Gemini Neon/Carbon/Hydrogen)."
    )
    parser.add_argument(
        "target",
        help="Target AI or model alias: astra, sol, opus, sonnet, fable, haiku, neon, carbon, hydrogen, codex, claude, gemini, or exact model ID.",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        default="-",
        help="Prompt text, or '-' to read UTF-8 prompt from stdin.",
    )
    parser.add_argument("--model", default=None, help="Explicit model slug override")
    parser.add_argument(
        "--effort",
        default="medium",
        choices=("low", "medium", "high", "xhigh", "max"),
        help="Reasoning effort (default: medium)",
    )
    parser.add_argument("--cwd", default=None, help="Working directory for file inspection")
    parser.add_argument("--add-dir", action="append", default=[], help="Extra readable directories")
    parser.add_argument("--resume", default=None, help="Previous session_id to continue")
    parser.add_argument("--fresh", action="store_true", help="Ignore current thread's saved session and start fresh")
    parser.add_argument("--timeout", type=int, default=240, help="Timeout in seconds (default: 240)")
    parser.add_argument("--role", default=None, help="Sub-agent role name for Relay live workflow graph (e.g. Araştırmacı, Denetçi)")
    parser.add_argument("--icon", default=None, help="Optional emoji icon for this sub-agent node")
    args = parser.parse_intermixed_args()

    if args.prompt == "-":
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        prompt_text = sys.stdin.read().strip()
    else:
        prompt_text = args.prompt.strip()

    if not prompt_text:
        print("Hata: Bos mesaj gonderilemez.", file=sys.stderr)
        return 2

    try:
        provider, model = resolve_target(args.target, args.model)
        exe = find_bin(provider)
    except Exception as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["RELAY_CONSULT_DEPTH"] = str(depth + 1)

    # Best-effort live workflow graph reporting back to Relay when invoked by a Main Agent
    team_token = (os.environ.get("RELAY_TEAM_TOKEN") or "").strip()
    relay_url = (os.environ.get("RELAY_API_URL") or "").strip().rstrip("/")
    node_id = f"sub_{os.getpid()}_{abs(hash((args.target, prompt_text[:40]))) % 100000}"

    def _guess_icon(role_str: str) -> str:
        low = role_str.lower()
        if any(k in low for k in ("araştır", "research", "incele")):
            return "🔍"
        if any(k in low for k in ("denet", "audit", "kontrol", "review", "test")):
            return "🛡️"
        if any(k in low for k in ("kod", "code", "yaz", "dev", "build")):
            return "⚙️"
        if any(k in low for k in ("analiz", "hesap", "simül", "math")):
            return "📐"
        return "🤖"

    def _report_live(status: str, activity: str, output: str = "", error: str | None = None) -> None:
        if not team_token or not relay_url:
            return
        try:
            import urllib.request as _ur

            role_name = (args.role or f"{provider.title()} ({model})").strip()
            icon = (args.icon or _guess_icon(role_name)).strip()
            payload = {
                "node_id": node_id,
                "role": role_name,
                "icon": icon,
                "provider": provider,
                "model": model,
                "effort": args.effort,
                "task": prompt_text[:600],
                "status": status,
                "activity": activity,
                "output": output[:12000] if output else None,
                "error": error,
            }
            req = _ur.Request(
                f"{relay_url}/api/team/live-node",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Relay-Team-Token": team_token,
                    "X-Relay-Client": "1",
                },
                method="POST",
            )
            with _ur.urlopen(req, timeout=2.5):
                pass
        except Exception:
            pass

    _report_live("running", f"⚡ {args.role or model} görevi işliyor...")

    auto_thread_sid = (
        None
        if (args.resume or args.fresh)
        else ((os.environ.get(f"RELAY_THREAD_SESSION_{provider.upper()}") or "").strip() or None)
    )
    effective_resume = args.resume or auto_thread_sid

    def _invoke_provider(res_sid: str | None) -> tuple[int, str, str | None]:
        if provider == "codex":
            return run_codex(exe, model, args.effort, prompt_text, args.cwd, res_sid, args.timeout, env)
        if provider == "claude":
            return run_claude(
                exe, model, args.effort, prompt_text, args.cwd, args.add_dir, res_sid, args.timeout, env
            )
        return run_gemini(
            exe, model, args.effort, prompt_text, args.cwd, args.add_dir, res_sid, args.timeout, env
        )

    try:
        rc, reply, sid = _invoke_provider(effective_resume)
        # If auto-resuming the thread's saved session failed (e.g. expired/different cwd), retry fresh once
        if auto_thread_sid and rc != 0 and not reply.strip():
            rc, reply, sid = _invoke_provider(None)
    except subprocess.TimeoutExpired:
        _report_live("failed", f"❌ Zaman aşımı ({args.timeout} sn)", error=f"Timeout after {args.timeout}s")
        print(f"Hata: Alt agent zaman asimina ugradi ({args.timeout} sn).", file=sys.stderr)
        return 124
    except Exception as exc:
        _report_live("failed", f"❌ Hata: {str(exc)[:100]}", error=str(exc))
        print(f"Hata: {exc}", file=sys.stderr)
        return 1

    if rc == 0:
        _report_live("completed", f"✅ Tamamlandı ({len(reply)} kr)", output=reply)
    else:
        _report_live("failed", f"❌ Hata kodu: {rc}", output=reply, error=f"Hata kodu: {rc}")

    header = f"[provider={provider} | model={model} | effort={args.effort}"
    if sid:
        header += f" | session_id={sid}"
    header += "]"
    print(header)
    print(reply)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
