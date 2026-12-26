from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

MAX_CHECKPOINT_FILE_BYTES = 512 * 1024  # 512 KB per file
MAX_CHECKPOINTS_PER_THREAD = 40


def _sha256_text(text: str | None) -> str | None:
    if text is None:
        return None
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()


def _safe_id(val: str) -> str | None:
    s = str(val or "").strip()
    if not s or "/" in s or "\\" in s or ".." in s or not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", s):
        return None
    return s


class CheckpointService:
    """
    Cline / Roo Code / T3 Code tarzı mesaj bazlı dosya kontrol noktası ve 3-durumlu güvenli geri alma.
    Yalnızca o turda gerçekten değişen dosyaların önceki içeriğini sıkıştırılmış `.json.gz` olarak tutar.
    """

    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "checkpoints"
        self.root.mkdir(parents=True, exist_ok=True)

    def _cp_path(self, thread_id: str, message_id: str) -> Path | None:
        tid = _safe_id(thread_id)
        mid = _safe_id(message_id)
        if not tid or not mid:
            return None
        return self.root / tid / f"{mid}.json.gz"

    def save_turn_checkpoint(
        self,
        *,
        thread_id: str,
        message_id: str,
        project_path: str | None,
        before_snap: dict[str, str],
        after_snap: dict[str, str],
        modified_files: list[str],
    ) -> dict[str, Any] | None:
        if not project_path or not modified_files:
            return None
        cp_path = self._cp_path(thread_id, message_id)
        if not cp_path:
            return None

        root_dir = Path(project_path).resolve()
        if not root_dir.is_dir():
            return None

        records: list[dict[str, Any]] = []
        seen_rel: set[str] = set()
        for raw_f in modified_files:
            p = Path(raw_f)
            if p.is_absolute():
                try:
                    rel = p.resolve().relative_to(root_dir).as_posix()
                except ValueError:
                    continue
            else:
                rel = raw_f.replace("\\", "/").lstrip("./")
            if not rel or ".." in rel.split("/") or rel in seen_rel:
                continue
            seen_rel.add(rel)

            before_exists = rel in before_snap
            before_content = before_snap.get(rel)
            after_content = after_snap.get(rel)

            # Fallback read from disk if file wasn't in snapshot
            full_p = (root_dir / rel).resolve()
            try:
                full_p.relative_to(root_dir)
            except ValueError:
                continue
            if after_content is None and full_p.is_file() and full_p.stat().st_size <= MAX_CHECKPOINT_FILE_BYTES:
                try:
                    after_content = full_p.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    after_content = None

            if before_content is not None and len(before_content.encode("utf-8", errors="ignore")) > MAX_CHECKPOINT_FILE_BYTES:
                continue

            if before_content == after_content and before_exists == full_p.is_file():
                continue

            records.append(
                {
                    "rel_path": rel,
                    "before_exists": before_exists,
                    "before_content": before_content,
                    "after_exists": full_p.is_file(),
                    "after_sha256": _sha256_text(after_content),
                }
            )

        if not records:
            return None

        cp_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "thread_id": thread_id,
            "message_id": message_id,
            "project_path": str(root_dir),
            "created_at": int(time.time() * 1000),
            "files": records,
        }
        with gzip.open(cp_path, "wt", encoding="utf-8") as gz:
            json.dump(payload, gz, ensure_ascii=False)

        # Prune oldest checkpoints for this thread
        try:
            existing = sorted(cp_path.parent.glob("*.json.gz"), key=lambda x: x.stat().st_mtime, reverse=True)
            for old in existing[MAX_CHECKPOINTS_PER_THREAD:]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

        return {"file_count": len(records), "files": [r["rel_path"] for r in records]}

    def load_checkpoint(self, thread_id: str, message_id: str) -> dict[str, Any] | None:
        cp_path = self._cp_path(thread_id, message_id)
        if not cp_path or not cp_path.is_file():
            return None
        try:
            with gzip.open(cp_path, "rt", encoding="utf-8") as gz:
                data = json.load(gz)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def preview_restore(self, thread_id: str, message_id: str) -> dict[str, Any] | None:
        cp = self.load_checkpoint(thread_id, message_id)
        if not cp:
            return None
        root_dir = Path(cp["project_path"]).resolve()
        items: list[dict[str, Any]] = []
        conflicts = 0
        for rec in cp.get("files") or []:
            rel = str(rec["rel_path"])
            target = (root_dir / rel).resolve()
            try:
                target.relative_to(root_dir)
            except ValueError:
                continue
            cur_exists = target.is_file()
            cur_sha = None
            if cur_exists:
                try:
                    cur_sha = _sha256_text(target.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    cur_sha = "unreadable"
            manually_modified = (cur_exists != bool(rec.get("after_exists"))) or (
                cur_exists and rec.get("after_sha256") and cur_sha != rec.get("after_sha256")
            )
            if manually_modified:
                conflicts += 1
            action = "restore" if rec.get("before_exists") else "delete_created"
            items.append(
                {
                    "rel_path": rel,
                    "action": action,
                    "manually_modified": bool(manually_modified),
                }
            )
        return {
            "thread_id": thread_id,
            "message_id": message_id,
            "project_path": str(root_dir),
            "created_at": cp.get("created_at"),
            "files": items,
            "conflict_count": conflicts,
        }

    def restore_checkpoint(
        self, thread_id: str, message_id: str, *, force: bool = False
    ) -> dict[str, Any]:
        cp = self.load_checkpoint(thread_id, message_id)
        if not cp:
            raise FileNotFoundError("Bu mesaj için kayıtlı dosya kontrol noktası (checkpoint) bulunamadı.")
        root_dir = Path(cp["project_path"]).resolve()
        if not root_dir.is_dir():
            raise FileNotFoundError(f"Proje klasörü bulunamadı: {root_dir}")

        preview = self.preview_restore(thread_id, message_id) or {}
        if preview.get("conflict_count", 0) > 0 and not force:
            return {
                "restored": False,
                "needs_force": True,
                "conflict_count": preview["conflict_count"],
                "files": preview.get("files", []),
                "message": (
                    f"{preview['conflict_count']} dosya AI işleminden sonra elle değiştirilmiş. "
                    "Yine de geri almak için onaylayın."
                ),
            }

        restored_files: list[str] = []
        deleted_files: list[str] = []
        for rec in cp.get("files") or []:
            rel = str(rec["rel_path"])
            target = (root_dir / rel).resolve()
            try:
                target.relative_to(root_dir)
            except ValueError:
                continue
            if rec.get("before_exists"):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(rec.get("before_content") or ""), encoding="utf-8", newline="")
                restored_files.append(rel)
            else:
                if target.is_file():
                    target.unlink(missing_ok=True)
                    deleted_files.append(rel)

        return {
            "restored": True,
            "needs_force": False,
            "restored_files": restored_files,
            "deleted_files": deleted_files,
            "total": len(restored_files) + len(deleted_files),
        }

    def delete_thread_checkpoints(self, thread_id: str) -> None:
        tid = _safe_id(thread_id)
        if not tid:
            return
        folder = self.root / tid
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
