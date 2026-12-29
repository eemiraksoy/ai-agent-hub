from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from server.services.diff_service import BINARY_EXTENSIONS, IGNORED_DIRS, MAX_FILE_BYTES

MAX_CHECKPOINT_FILE_BYTES = 512 * 1024  # 512 KB per file
MAX_HASH_FILE_BYTES = 64 * 1024 * 1024  # 64 MB streaming conflict hash cap
MAX_CHECKPOINTS_PER_THREAD = 40


def _sha256_text(text: str | None) -> str | None:
    if text is None:
        return None
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()


def _sha256_bytes(data: bytes | None) -> str | None:
    if data is None:
        return None
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        st = path.stat()
        if st.st_size > MAX_HASH_FILE_BYTES:
            return None
        h = hashlib.sha256()
        with path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def _normalize_rel_path(raw_f: str, root_dir: Path) -> str | None:
    p = Path(raw_f)
    if p.is_absolute():
        try:
            rel = p.resolve().relative_to(root_dir).as_posix()
        except ValueError:
            return None
    else:
        # Preserve leading dots on dotfiles like .env and .gitignore!
        rel = re.sub(r"^(?:\./)+", "", raw_f.replace("\\", "/"))
    if not rel or rel == "." or ".." in rel.split("/"):
        return None
    return rel


def _has_ignored_dir_component(rel: str) -> bool:
    parts = rel.split("/")[:-1]
    return any(part in IGNORED_DIRS or part.startswith(".git") for part in parts)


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

        before_existing: set[str] | None = getattr(before_snap, "existing_paths", None)
        before_raw_map: dict[str, bytes] = getattr(before_snap, "raw_bytes", None) or {}
        before_inv_complete: bool = bool(getattr(before_snap, "inventory_complete", False))
        after_raw_map: dict[str, bytes] = getattr(after_snap, "raw_bytes", None) or {}

        is_win = sys.platform == "win32" or os.name == "nt"
        _key = (lambda s: s.casefold()) if is_win else (lambda s: s)
        before_snap_ci = {_key(k): (k, v) for k, v in before_snap.items()}
        before_raw_ci = {_key(k): v for k, v in before_raw_map.items()}
        before_existing_ci = {_key(k) for k in before_existing} if before_existing is not None else None
        after_raw_ci = {_key(k): v for k, v in after_raw_map.items()}
        after_snap_ci = {_key(k): v for k, v in after_snap.items()}

        records: list[dict[str, Any]] = []
        seen_rel: set[str] = set()
        for raw_f in modified_files:
            rel_norm = _normalize_rel_path(raw_f, root_dir)
            if not rel_norm:
                continue

            full_p = (root_dir / rel_norm).resolve()
            try:
                rel = full_p.relative_to(root_dir).as_posix()
            except ValueError:
                continue
            rel_k = _key(rel)
            if not rel or rel_k in seen_rel:
                continue
            seen_rel.add(rel_k)

            after_exists = full_p.is_file()
            in_ignored_dir = _has_ignored_dir_component(rel)

            # Determine exact pre-turn state:
            #   "captured"            -> existed before turn & we have exact before content
            #   "absent"              -> provably did NOT exist before turn (safe to delete on undo)
            #   "uncaptured_existing" -> existed before turn (or cannot prove absent: binary, >384KB,
            #                            ignored dir, or inventory cap hit) -> NEVER delete on undo!
            before_raw = before_raw_ci.get(rel_k)
            snap_hit = before_snap_ci.get(rel_k)
            before_content = snap_hit[1] if snap_hit is not None else None

            if snap_hit is not None or before_raw is not None:
                before_state = "captured"
                before_exists = True
            elif in_ignored_dir:
                before_state = "uncaptured_existing"
                before_exists = True
            elif before_existing_ci is not None:
                if rel_k in before_existing_ci or not before_inv_complete:
                    before_state = "uncaptured_existing"
                    before_exists = True
                else:
                    before_state = "absent"
                    before_exists = False
            else:
                # Legacy plain-dict caller (no TurnSnapshot inventory):
                # Only treat as "absent" if it could have been captured by snapshot (non-binary & <= MAX_FILE_BYTES)
                is_binary_ext = Path(rel).suffix.lower() in BINARY_EXTENSIONS
                too_large = False
                if after_exists:
                    try:
                        too_large = full_p.stat().st_size > MAX_FILE_BYTES
                    except Exception:
                        too_large = True
                if is_binary_ext or too_large:
                    before_state = "uncaptured_existing"
                    before_exists = True
                else:
                    before_state = "absent"
                    before_exists = False

            if before_raw is not None and len(before_raw) > MAX_CHECKPOINT_FILE_BYTES:
                before_state = "uncaptured_existing"
                before_raw = None
                before_content = None
            elif (
                before_raw is None
                and before_content is not None
                and len(before_content.encode("utf-8", errors="ignore")) > MAX_CHECKPOINT_FILE_BYTES
            ):
                before_state = "uncaptured_existing"
                before_content = None

            after_raw = after_raw_ci.get(rel_k)
            after_sha_bytes = _sha256_bytes(after_raw) if after_raw is not None else (_sha256_file(full_p) if after_exists else None)

            if before_state == "captured":
                before_sha = (
                    _sha256_bytes(before_raw)
                    if before_raw is not None
                    else _sha256_text(before_content)
                )
                after_cmp = (
                    after_sha_bytes
                    if before_raw is not None
                    else _sha256_text(after_snap_ci.get(rel_k))
                )
                if before_sha is not None and before_sha == after_cmp and after_exists:
                    continue

            before_b64 = (
                base64.b64encode(before_raw).decode("ascii")
                if before_state == "captured" and before_raw is not None
                else None
            )
            records.append(
                {
                    "rel_path": rel,
                    "before_state": before_state,
                    "before_exists": before_exists,
                    "before_content": before_content if (before_state == "captured" and before_b64 is None) else None,
                    "before_bytes_b64": before_b64,
                    "after_exists": after_exists,
                    "after_sha256": after_sha_bytes,
                    "hash_mode": "bytes",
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
                if rec.get("hash_mode") == "bytes":
                    cur_sha = _sha256_file(target) or "unreadable"
                else:
                    try:
                        cur_sha = _sha256_text(target.read_text(encoding="utf-8", errors="replace"))
                    except Exception:
                        cur_sha = "unreadable"
            manually_modified = (cur_exists != bool(rec.get("after_exists"))) or (
                cur_exists and rec.get("after_sha256") and cur_sha != rec.get("after_sha256")
            )
            before_state = rec.get("before_state")
            if before_state is None:
                before_state = "captured" if rec.get("before_exists") else "absent"
            if before_state == "uncaptured_existing":
                action = "skip_uncaptured"
            elif before_state == "captured":
                action = "restore"
            else:
                action = "delete_created"
            if manually_modified and action != "skip_uncaptured":
                conflicts += 1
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
        skipped_files: list[str] = []
        for rec in cp.get("files") or []:
            rel = str(rec["rel_path"])
            target = (root_dir / rel).resolve()
            try:
                target.relative_to(root_dir)
            except ValueError:
                continue
            before_state = rec.get("before_state")
            if before_state is None:
                before_state = "captured" if rec.get("before_exists") else "absent"

            if before_state == "uncaptured_existing":
                # NEVER delete or overwrite a pre-existing file whose before-bytes weren't captured!
                skipped_files.append(rel)
            elif before_state == "captured":
                target.parent.mkdir(parents=True, exist_ok=True)
                if rec.get("before_bytes_b64") is not None:
                    raw_bytes = base64.b64decode(rec["before_bytes_b64"].encode("ascii"))
                    target.write_bytes(raw_bytes)
                else:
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
            "skipped_files": skipped_files,
            "total": len(restored_files) + len(deleted_files),
        }

    def delete_thread_checkpoints(self, thread_id: str) -> None:
        tid = _safe_id(thread_id)
        if not tid:
            return
        folder = self.root / tid
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
