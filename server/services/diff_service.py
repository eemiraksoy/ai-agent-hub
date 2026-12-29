from __future__ import annotations

from collections import OrderedDict
import difflib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    "dist",
    "build",
    ".idea",
    ".vscode",
    "target",
    "coverage",
}

BINARY_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".7z",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".sqlite",
    ".db",
    ".pyc",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp4",
    ".mp3",
}

MAX_FILE_BYTES = 384 * 1024  # 384 KB per file for fast snapshot
MAX_TRACKED_FILES = 1200
MAX_INVENTORY_PATHS = 25000  # Full pre-turn file existence inventory (prevents deleting uncaptured files!)
MAX_CACHED_BASELINES = 5


class TurnSnapshot(dict):
    """
    Backward-compatible dict[str, str] snapshot carrying:
      - existing_paths: set of ALL relative file paths that existed on disk (including binary & >384KB)
      - raw_bytes: exact raw bytes of captured files (preserves non-UTF-8 files on checkpoint restore)
      - inventory_complete: True only if the directory walk did not hit MAX_INVENTORY_PATHS
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.existing_paths: set[str] = set()
        self.raw_bytes: dict[str, bytes] = {}
        self.inventory_complete: bool = True


class WorkspaceDiffService:
    """
    Hem Git kurulu olan klasörlerde (`git status` + `git diff`)
    hem de Git kurulu OLMAYAN bilgisayarlarda/klasörlerde yerleşik Python `difflib`
    snapshot karşılaştırması ile canlı dosya farklarını (Unified Diff) üretir.
    """

    def __init__(self) -> None:
        self._baselines: OrderedDict[str, dict[str, str]] = OrderedDict()

    def capture_baseline(self, thread_id: str, project_path: str | None, force: bool = False) -> None:
        if not project_path:
            return
        root = Path(project_path)
        if not root.is_dir():
            return
        if thread_id in self._baselines and not force:
            self._baselines.move_to_end(thread_id)
            return
        self._baselines[thread_id] = self._read_workspace_snapshot(root)
        self._baselines.move_to_end(thread_id)
        while len(self._baselines) > MAX_CACHED_BASELINES:
            self._baselines.popitem(last=False)

    def drop_baseline(self, thread_id: str) -> None:
        self._baselines.pop(thread_id, None)

    def reset_baseline(self, thread_id: str, project_path: str | None) -> None:
        self.capture_baseline(thread_id, project_path, force=True)

    def snapshot_single_turn(self, project_path: str | None) -> dict[str, str]:
        if not project_path:
            return {}
        root = Path(project_path)
        if not root.is_dir():
            return {}
        return self._read_workspace_snapshot(root)

    def diff_between_snapshots(
        self, before: dict[str, str], after: dict[str, str]
    ) -> list[str]:
        before_raw = getattr(before, "raw_bytes", None)
        after_raw = getattr(after, "raw_bytes", None)
        changed: list[str] = []
        all_paths = sorted(set(before.keys()) | set(after.keys()))
        for rel in all_paths:
            if isinstance(before_raw, dict) and isinstance(after_raw, dict) and (rel in before_raw or rel in after_raw):
                if before_raw.get(rel) != after_raw.get(rel):
                    changed.append(rel)
            elif before.get(rel) != after.get(rel):
                changed.append(rel)
        return changed

    def get_workspace_diff(self, thread_id: str, project_path: str | None) -> dict[str, Any]:
        if not project_path:
            return {
                "engine": "none",
                "project_path": None,
                "branch": None,
                "files": [],
                "unified_diff": "",
            }
        root = Path(project_path)
        if not root.is_dir():
            return {
                "engine": "none",
                "project_path": project_path,
                "branch": None,
                "files": [],
                "unified_diff": "",
                "error": "Proje klasörü bulunamadı.",
            }

        git_exe = shutil.which("git")
        if git_exe and (root / ".git").exists():
            git_res = self._try_git_diff(git_exe, root)
            if git_res is not None:
                return git_res

        # Fallback: Pure-Python Snapshot Diff
        if thread_id not in self._baselines:
            self.capture_baseline(thread_id, project_path, force=True)
        baseline = self._baselines.get(thread_id, {})
        current = self._read_workspace_snapshot(root)
        return self._compute_snapshot_diff(project_path, baseline, current)

    def _try_git_diff(self, git_exe: str, root: Path) -> dict[str, Any] | None:
        from server.providers.base import hidden_subprocess_kwargs

        win_kw = hidden_subprocess_kwargs()
        try:
            branch_proc = subprocess.run(
                [git_exe, "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                **win_kw,
            )
            branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None

            status_proc = subprocess.run(
                [git_exe, "-c", "core.quotepath=false", "status", "--porcelain", "-z"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                **win_kw,
            )
            if status_proc.returncode != 0:
                return None

            diff_proc = subprocess.run(
                [git_exe, "-c", "core.quotepath=false", "diff", "HEAD"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
                **win_kw,
            )
            unified = diff_proc.stdout if diff_proc.returncode == 0 else ""

            files: list[dict[str, Any]] = []
            entries = status_proc.stdout.split("\0")
            idx = 0
            while idx < len(entries):
                ent = entries[idx]
                idx += 1
                if len(ent) < 4:
                    continue
                xy = ent[:2]
                code = xy.strip()
                rel_path = ent[3:]
                # In -z mode, renames/copies ('R'/'C') emit a second NUL-delimited old path entry
                if ("R" in xy or "C" in xy) and idx < len(entries):
                    idx += 1
                st = "added" if "?" in code or "A" in code else ("deleted" if "D" in code else "modified")
                files.append({"path": rel_path, "status": st, "additions": 0, "deletions": 0})

            return {
                "engine": "git",
                "project_path": str(root),
                "branch": branch,
                "files": files,
                "unified_diff": unified[:200_000],
            }
        except Exception:
            return None

    def _read_workspace_snapshot(self, root: Path) -> TurnSnapshot:
        snapshot = TurnSnapshot()
        captured_count = 0
        inventory_count = 0
        def _on_walk_err(_exc: OSError) -> None:
            snapshot.inventory_complete = False

        for dirpath, dirnames, filenames in os.walk(root, onerror=_on_walk_err):
            dirnames[:] = [
                d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".git")
            ]
            for fn in filenames:
                full = Path(dirpath) / fn
                try:
                    rel = full.relative_to(root).as_posix()
                except Exception:
                    continue
                if inventory_count < MAX_INVENTORY_PATHS:
                    snapshot.existing_paths.add(rel)
                    inventory_count += 1
                else:
                    snapshot.inventory_complete = False

                if captured_count >= MAX_TRACKED_FILES:
                    continue
                ext = Path(fn).suffix.lower()
                if ext in BINARY_EXTENSIONS:
                    continue
                try:
                    st = full.stat()
                    if st.st_size > MAX_FILE_BYTES:
                        continue
                    raw = full.read_bytes()
                    if b"\x00" in raw[:2048]:
                        continue
                    snapshot.raw_bytes[rel] = raw
                    snapshot[rel] = raw.decode("utf-8", errors="replace")
                    captured_count += 1
                except Exception:
                    continue
        return snapshot

    def _compute_snapshot_diff(
        self,
        project_path: str,
        baseline: dict[str, str],
        current: dict[str, str],
    ) -> dict[str, Any]:
        files: list[dict[str, Any]] = []
        diff_chunks: list[str] = []

        all_paths = sorted(set(baseline.keys()) | set(current.keys()))
        for rel in all_paths:
            old_txt = baseline.get(rel)
            new_txt = current.get(rel)
            if old_txt == new_txt:
                continue

            if old_txt is None:
                status = "added"
                old_lines: list[str] = []
                new_lines = (new_txt or "").splitlines()
            elif new_txt is None:
                status = "deleted"
                old_lines = (old_txt or "").splitlines()
                new_lines = []
            else:
                status = "modified"
                old_lines = old_txt.splitlines()
                new_lines = new_txt.splitlines()

            udiff = list(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                    lineterm="",
                )
            )
            adds = sum(1 for ln in udiff if ln.startswith("+") and not ln.startswith("+++"))
            dels = sum(1 for ln in udiff if ln.startswith("-") and not ln.startswith("---"))
            files.append(
                {
                    "path": rel,
                    "status": status,
                    "additions": adds,
                    "deletions": dels,
                }
            )
            if udiff:
                diff_chunks.append("\n".join(udiff))

        return {
            "engine": "snapshot",
            "project_path": project_path,
            "branch": "Yerel Snapshot Takibi",
            "files": files,
            "unified_diff": "\n\n".join(diff_chunks)[:200_000],
        }
