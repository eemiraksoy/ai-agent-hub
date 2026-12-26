from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Any

from server.providers.base import hidden_subprocess_kwargs


def _run_git(cwd: Path, args: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **hidden_subprocess_kwargs(),
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "git kurulu değil."
    except Exception as exc:
        return 1, "", str(exc)


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "gorev").lower()).strip("-")
    return (s[:28] or "gorev") + "-" + str(int(time.time()) % 10000)


class WorktreeService:
    """
    T3 Code tarzı izole Git Worktree yönetimi.
    Paralel Agent görevlerinde ana çalışma klasörünü bozmadan ayrı dal/klasörde
    çalışmayı ve iş bitince tek tıkla ana dala birleştirmeyi (Merge) sağlar.
    """

    def __init__(self, data_dir: Path) -> None:
        self.worktrees_root = Path(data_dir) / "worktrees"
        self.worktrees_root.mkdir(parents=True, exist_ok=True)

    def get_status(self, project_path: str | None) -> dict[str, Any]:
        if not project_path:
            return {"is_git": False, "is_worktree": False}
        p = Path(project_path)
        if not p.is_dir():
            return {"is_git": False, "is_worktree": False}

        rc, top, _ = _run_git(p, ["rev-parse", "--show-toplevel"])
        if rc != 0 or not top:
            return {"is_git": False, "is_worktree": False}

        _, branch, _ = _run_git(p, ["rev-parse", "--abbrev-ref", "HEAD"])
        _, git_dir, _ = _run_git(p, ["rev-parse", "--git-dir"])
        _, common_dir, _ = _run_git(p, ["rev-parse", "--git-common-dir"])

        top_path = Path(top).resolve()
        git_dir_p = (p / git_dir).resolve() if not Path(git_dir).is_absolute() else Path(git_dir).resolve()
        common_p = (p / common_dir).resolve() if not Path(common_dir).is_absolute() else Path(common_dir).resolve()
        is_worktree = git_dir_p != common_p
        main_repo = str(common_p.parent) if common_p.name == ".git" else str(top_path)

        # List existing worktrees
        _, wt_raw, _ = _run_git(p, ["worktree", "list", "--porcelain"])
        worktrees: list[dict[str, str]] = []
        cur: dict[str, str] = {}
        for line in wt_raw.splitlines():
            if line.startswith("worktree "):
                if cur:
                    worktrees.append(cur)
                cur = {"path": line[9:].strip()}
            elif line.startswith("branch "):
                cur["branch"] = line[7:].strip().replace("refs/heads/", "")
        if cur:
            worktrees.append(cur)

        return {
            "is_git": True,
            "is_worktree": is_worktree,
            "branch": branch or "HEAD",
            "repo_root": str(top_path),
            "main_repo": main_repo,
            "worktrees": worktrees,
        }

    def create_worktree(self, project_path: str, label: str = "gorev") -> dict[str, Any]:
        st = self.get_status(project_path)
        if not st.get("is_git"):
            raise ValueError("Bu klasör bir Git deposu değil; izole worktree yalnızca Git projelerinde kullanılabilir.")

        base_repo = Path(st["main_repo"]).resolve()
        slug = _slugify(label)
        branch = f"relay/{slug}"
        target_dir = (self.worktrees_root / f"{base_repo.name}-{slug}").resolve()
        target_dir.parent.mkdir(parents=True, exist_ok=True)

        rc, out, err = _run_git(base_repo, ["worktree", "add", "-b", branch, str(target_dir)])
        if rc != 0:
            raise RuntimeError(err or out or "Git worktree oluşturulamadı.")

        return {
            "worktree_path": str(target_dir),
            "branch": branch,
            "main_repo": str(base_repo),
            "status": self.get_status(str(target_dir)),
        }

    def merge_worktree(self, worktree_path: str, commit_message: str | None = None) -> dict[str, Any]:
        st = self.get_status(worktree_path)
        if not st.get("is_git") or not st.get("is_worktree"):
            raise ValueError("Bu klasör aktif bir izole Git worktree değil.")

        wt_dir = Path(st["repo_root"]).resolve()
        main_dir = Path(st["main_repo"]).resolve()
        wt_branch = str(st["branch"])

        # Auto-commit uncommitted worktree edits so merge captures everything cleanly
        _, status_porcelain, _ = _run_git(wt_dir, ["status", "--porcelain"])
        auto_committed = False
        if status_porcelain:
            rc_a, _, err_a = _run_git(wt_dir, ["add", "-A"])
            if rc_a != 0:
                raise RuntimeError(f"Değişiklikler eklenemedi: {err_a}")
            msg = (commit_message or f"Relay worktree ({wt_branch}) değişiklikleri").strip()
            rc_c, out_c, err_c = _run_git(wt_dir, ["commit", "-m", msg])
            if rc_c != 0:
                raise RuntimeError(f"Worktree commit hatası: {err_c or out_c}")
            auto_committed = True

        # Merge worktree branch into main repo's current branch
        _, main_branch, _ = _run_git(main_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        rc_m, out_m, err_m = _run_git(main_dir, ["merge", "--no-edit", wt_branch])
        if rc_m != 0:
            # Abort broken merge cleanly so main repo stays healthy
            _run_git(main_dir, ["merge", "--abort"])
            raise RuntimeError(
                f"Birleştirme çakışması oluştu ({wt_branch} -> {main_branch}); ana dal korundu:\n{err_m or out_m}"
            )

        return {
            "merged": True,
            "source_branch": wt_branch,
            "target_branch": main_branch,
            "main_repo": str(main_dir),
            "auto_committed": auto_committed,
            "output": out_m,
        }

    def remove_worktree(self, worktree_path: str, *, force: bool = False) -> dict[str, Any]:
        st = self.get_status(worktree_path)
        if not st.get("is_git") or not st.get("is_worktree"):
            raise ValueError("Bu klasör aktif bir izole Git worktree değil.")

        wt_dir = Path(st["repo_root"]).resolve()
        main_dir = Path(st["main_repo"]).resolve()
        wt_branch = str(st["branch"])

        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(wt_dir))
        rc, out, err = _run_git(main_dir, args)
        if rc != 0:
            raise RuntimeError(err or out or "Worktree kaldırılamadı (kaydedilmemiş değişiklik olabilir).")

        # Clean up branch if merged (safe -d)
        if wt_branch.startswith("relay/"):
            _run_git(main_dir, ["branch", "-d" if not force else "-D", wt_branch])

        return {
            "removed": True,
            "main_repo": str(main_dir),
            "removed_branch": wt_branch,
        }
