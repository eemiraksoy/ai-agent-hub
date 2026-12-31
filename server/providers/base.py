from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

StreamCallback = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class ProviderHealth:
    provider: str
    label: str
    installed: bool
    executable: str | None
    version: str | None = None
    note: str | None = None
    install_command: str | None = None
    login_command: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "label": self.label,
            "installed": self.installed,
            "executable": self.executable,
            "version": self.version,
            "note": self.note,
            "install_command": self.install_command,
            "login_command": self.login_command,
        }


@dataclass
class AdapterRunResult:
    text: str
    native_session_id: str | None = None
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    exit_code: int = 0
    error: str | None = None
    cancelled: bool = False


def find_executable(candidates: list[str | Path], custom_path: str | None = None) -> str | None:
    if custom_path:
        p = Path(os.path.expandvars(custom_path)).expanduser()
        if p.is_file() and p.stat().st_size > 1024:
            return str(p)
        found = shutil.which(custom_path)
        if found:
            return found

    for item in candidates:
        s = os.path.expandvars(str(item))
        p = Path(s).expanduser()
        if p.is_absolute():
            if p.is_file():
                # Avoid corrupted/tiny stub files (except .cmd/.bat wrappers)
                if p.suffix.lower() in (".cmd", ".bat", ".ps1") or p.stat().st_size > 10_000:
                    return str(p)
        else:
            found = shutil.which(s)
            if found:
                fp = Path(found)
                if fp.suffix.lower() in (".cmd", ".bat", ".ps1") or (fp.exists() and fp.stat().st_size > 1024):
                    return found
    return None


def hidden_subprocess_kwargs() -> dict[str, Any]:
    """Windows'ta siyah CMD/konsol penceresinin anlık açılıp kapanmasını tamamen engeller."""
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
    si.wShowWindow = 0  # SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": si,
    }


def kill_process_tree(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        else:
            os.kill(pid, 9)
    except Exception:
        pass


class BaseCLIAdapter(ABC):
    provider_id: str = ""
    label: str = ""

    def __init__(self, get_custom_path: Callable[[], str | None] | None = None) -> None:
        self._get_custom_path = get_custom_path
        self._active_procs: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled_runs: set[str] = set()
        self._run_extra_env: dict[str, dict[str, str]] = {}

    def set_run_env(self, run_id: str, extra_env: dict[str, str]) -> None:
        self._run_extra_env[run_id] = dict(extra_env)

    def get_custom_binary(self) -> str | None:
        return self._get_custom_path() if self._get_custom_path else None

    @abstractmethod
    def resolve_binary(self) -> str | None:
        raise NotImplementedError

    @abstractmethod
    async def check_health(self) -> ProviderHealth:
        raise NotImplementedError

    @abstractmethod
    def get_model_catalog(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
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
        raise NotImplementedError

    def cancel_run(self, run_id: str) -> bool:
        self._cancelled_runs.add(run_id)
        proc = self._active_procs.pop(run_id, None)
        if not proc:
            return False
        if proc.pid:
            kill_process_tree(proc.pid)
        return True

    async def _spawn_and_stream_lines(
        self,
        run_id: str,
        cmd: list[str],
        cwd: str,
        stdin_text: str | None,
        on_stdout_line: Callable[[str], Awaitable[None]],
    ) -> tuple[int, str, bool]:
        """
        Windows .cmd/.exe uyumlu alt süreç başlatıcı.
        Prompt'u stdin üzerinden UTF-8 olarak ileterek 8191 karakter komut satırı sınırını aşar.
        """
        exe = cmd[0]
        if sys.platform == "win32" and exe.lower().endswith((".cmd", ".bat")):
            spawn_cmd = ["cmd.exe", "/d", "/s", "/c", subprocess.list2cmdline(cmd)]
        else:
            spawn_cmd = cmd

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        # Prevent nested Claude Code session rejection if user ever launches hub from a terminal
        env.pop("CLAUDECODE", None)
        extra_env = self._run_extra_env.pop(run_id, None)
        if extra_env:
            env.update(extra_env)

        if sys.platform == "win32":
            # Auto-inject newly installed Git Bash & Claude/user bin paths without requiring server restart
            git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
            if git_bash.is_file() and "CLAUDE_CODE_GIT_BASH_PATH" not in env:
                env["CLAUDE_CODE_GIT_BASH_PATH"] = str(git_bash)
            extra_dirs = [
                os.path.expandvars(r"%USERPROFILE%\.local\bin"),
                r"C:\Program Files\Git\cmd",
                r"C:\Program Files\Git\bin",
            ]
            existing_path = env.get("PATH", "")
            add_paths = [d for d in extra_dirs if os.path.isdir(d) and d.lower() not in existing_path.lower()]
            if add_paths:
                env["PATH"] = ";".join(add_paths) + ";" + existing_path

        if run_id in self._cancelled_runs:
            self._cancelled_runs.discard(run_id)
            return 1, "", True

        proc = await asyncio.create_subprocess_exec(
            *spawn_cmd,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=8 * 1024 * 1024,  # 8MB line buffer for large tool outputs
            **hidden_subprocess_kwargs(),
        )
        self._active_procs[run_id] = proc
        if run_id in self._cancelled_runs:
            self._active_procs.pop(run_id, None)
            self._cancelled_runs.discard(run_id)
            if proc.pid:
                kill_process_tree(proc.pid)
            return 1, "", True
        cancelled = False

        try:
            if stdin_text is not None and proc.stdin is not None:
                proc.stdin.write(stdin_text.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()

            stderr_chunks: list[str] = []

            async def _read_stdout() -> None:
                assert proc.stdout is not None
                while True:
                    line_bytes = await proc.stdout.readline()
                    if not line_bytes:
                        break
                    line = line_bytes.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line:
                        await on_stdout_line(line)

            async def _read_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    chunk = await proc.stderr.readline()
                    if not chunk:
                        break
                    stderr_chunks.append(chunk.decode("utf-8", errors="replace"))

            await asyncio.gather(_read_stdout(), _read_stderr())
            rc = await proc.wait()
            cancelled = (run_id not in self._active_procs) or (run_id in self._cancelled_runs)
            return rc, "".join(stderr_chunks).strip(), cancelled
        finally:
            if proc.returncode is None and proc.pid:
                try:
                    kill_process_tree(proc.pid)
                except Exception:
                    pass
            self._active_procs.pop(run_id, None)
            self._cancelled_runs.discard(run_id)
