from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any


SAFE_ROOT_FILES = {
    "run.py",
    "version.json",
    "requirements.txt",
    "Baslat.bat",
    "Durdur.bat",
    "Kurulum.bat",
    "OKU_BENI.txt",
    ".gitignore",
}
SAFE_ROOT_DIRS = ("client", "server")
PROTECTED_PREFIXES = ("data/", ".git/", ".venv/", "venv/")


def _parse_version(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(v or "0"))
    return tuple(int(n) for n in nums) if nums else (0,)


def is_newer_version(remote_ver: str, local_ver: str) -> bool:
    r = _parse_version(remote_ver)
    l = _parse_version(local_ver)
    max_len = max(len(r), len(l))
    r_pad = r + (0,) * (max_len - len(r))
    l_pad = l + (0,) * (max_len - len(l))
    return r_pad > l_pad


def _normalize_repo(raw: str | None) -> str:
    if not raw:
        return ""
    s = raw.strip()
    s = re.sub(r"^https?://github\.com/", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\.git$", "", s, flags=re.IGNORECASE)
    return s.strip("/")


class UpdateService:
    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = base_dir or Path(__file__).resolve().parent.parent.parent

    def get_local_manifest(self) -> dict[str, Any]:
        vf = self.base_dir / "version.json"
        default = {
            "version": "1.0.0",
            "repo": "eemiraksoy/ai-agent-hub",
            "branch": "main",
            "notes": "",
        }
        if not vf.is_file():
            return default
        try:
            data = json.loads(vf.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                default.update(data)
        except Exception:
            pass
        return default

    def _http_get_bytes(self, url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> bytes:
        req_headers = {"User-Agent": "AI-Agent-Hub-Updater/1.0"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def _check_sync(
        self,
        repo_override: str | None = None,
        branch_override: str | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        local = self.get_local_manifest()
        repo = _normalize_repo(repo_override) or _normalize_repo(local.get("repo"))
        branch = (branch_override or local.get("branch") or "main").strip()
        local_ver = str(local.get("version") or "1.0.0")

        if not repo or "/" not in repo:
            return {
                "ok": False,
                "current_version": local_ver,
                "repo": repo,
                "branch": branch,
                "update_available": False,
                "error": "GitHub depo adresi (kullanici/repo) ayarlanmamış.",
            }

        clean_token = (token or "").strip()
        headers: dict[str, str] = {}
        if clean_token:
            url = f"https://api.github.com/repos/{repo}/contents/version.json?ref={branch}"
            headers["Authorization"] = f"Bearer {clean_token}"
            headers["Accept"] = "application/vnd.github.raw+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        else:
            url = f"https://raw.githubusercontent.com/{repo}/{branch}/version.json"

        try:
            raw = self._http_get_bytes(url, headers=headers, timeout=12)
            remote = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                msg = (
                    "GitHub deposu veya version.json bulunamadı (Depo gizliyse Ayarlar'dan GitHub Token girin "
                    "veya deponun oluşturulduğundan emin olun)."
                )
            elif exc.code in (401, 403):
                msg = "GitHub erişim yetkisi reddedildi (Token geçersiz veya süre dolmuş)."
            else:
                msg = f"GitHub kontrol hatası (HTTP {exc.code})."
            return {
                "ok": False,
                "current_version": local_ver,
                "repo": repo,
                "branch": branch,
                "update_available": False,
                "error": msg,
            }
        except Exception as exc:
            return {
                "ok": False,
                "current_version": local_ver,
                "repo": repo,
                "branch": branch,
                "update_available": False,
                "error": f"Güncelleme kontrol edilemedi: {exc}",
            }

        remote_ver = str(remote.get("version") or local_ver)
        remote_notes = str(remote.get("notes") or "")
        avail = is_newer_version(remote_ver, local_ver)

        return {
            "ok": True,
            "current_version": local_ver,
            "latest_version": remote_ver,
            "notes": remote_notes,
            "repo": repo,
            "branch": branch,
            "update_available": avail,
        }

    async def check_for_updates(
        self,
        repo_override: str | None = None,
        branch_override: str | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._check_sync, repo_override, branch_override, token
        )

    def _create_pre_update_backup(self, keep_count: int = 5) -> Path | None:
        """Güncelleme öncesi mevcut uygulama kodlarının geri yükleme noktasını (zip) oluşturur."""
        import time as _time

        backup_dir = self.base_dir / "data" / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        cur_ver = str(self.get_local_manifest().get("version") or "unknown").replace("/", "_")
        stamp = int(_time.time())
        bak_path = backup_dir / f"pre_update_v{cur_ver}_{stamp}.zip"
        try:
            with zipfile.ZipFile(bak_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for fname in SAFE_ROOT_FILES:
                    fp = self.base_dir / fname
                    if fp.is_file():
                        zf.write(fp, fname)
                for dname in SAFE_ROOT_DIRS:
                    dp = self.base_dir / dname
                    if not dp.is_dir():
                        continue
                    for root, dirs, files in os.walk(dp):
                        dirs[:] = [d for d in dirs if d != "__pycache__"]
                        for f in files:
                            if f.endswith(".pyc"):
                                continue
                            full = Path(root) / f
                            rel = full.relative_to(self.base_dir).as_posix()
                            zf.write(full, rel)
            # Prune old pre-update backups
            old_baks = sorted(
                backup_dir.glob("pre_update_*.zip"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for ob in old_baks[max(1, keep_count):]:
                ob.unlink(missing_ok=True)
            return bak_path
        except Exception:
            bak_path.unlink(missing_ok=True)
            return None

    def _restore_backup_zip(self, bak_path: Path) -> None:
        with zipfile.ZipFile(bak_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = info.filename.replace("\\", "/").lstrip("/")
                if not rel or ".." in rel.split("/") or any(rel.startswith(p) for p in PROTECTED_PREFIXES):
                    continue
                target = self.base_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info.filename))

    def _apply_zip_bytes(self, zip_bytes: bytes) -> dict[str, Any]:
        """ZIP içeriğini data/ ve .git/ klasörlerine HİÇ dokunmadan güvenli şekilde uygular; hata halinde geri yükler."""
        backup_path = self._create_pre_update_backup()
        updated_files: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                members = [m for m in zf.infolist() if not m.is_dir()]
                if not members:
                    raise RuntimeError("İndirilen güncelleme arşivi boş.")

                # Detect top-level folder prefix from GitHub archive (e.g. "ai-agent-hub-main/")
                first_parts = [m.filename.split("/", 1)[0] for m in members if "/" in m.filename]
                top_prefix = (first_parts[0] + "/") if first_parts and all(
                    m.filename.startswith(first_parts[0] + "/") for m in members
                ) else ""

                for info in members:
                    rel = info.filename[len(top_prefix):] if top_prefix else info.filename
                    rel = rel.replace("\\", "/").lstrip("/")
                    if not rel or ".." in rel.split("/"):
                        continue
                    if any(rel.startswith(p) for p in PROTECTED_PREFIXES):
                        continue

                    is_safe_file = rel in SAFE_ROOT_FILES
                    is_safe_dir = any(rel.startswith(d + "/") for d in SAFE_ROOT_DIRS)
                    if not (is_safe_file or is_safe_dir):
                        continue
                    if "__pycache__" in rel.split("/") or rel.endswith(".pyc"):
                        continue

                    target = self.base_dir / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = zf.read(info.filename)
                    target.write_bytes(data)
                    updated_files.append(rel)

            if not updated_files:
                raise RuntimeError("Arşivde güncellenecek geçerli uygulama dosyası bulunamadı.")
        except Exception:
            if backup_path and backup_path.is_file() and updated_files:
                try:
                    self._restore_backup_zip(backup_path)
                except Exception:
                    pass
            raise

        new_manifest = self.get_local_manifest()
        return {
            "updated": True,
            "updated_files_count": len(updated_files),
            "new_version": new_manifest.get("version", "1.0.0"),
            "notes": new_manifest.get("notes", ""),
            "backup_path": str(backup_path) if backup_path else None,
        }

    def _download_and_apply_sync(
        self,
        repo_override: str | None = None,
        branch_override: str | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        local = self.get_local_manifest()
        repo = _normalize_repo(repo_override) or _normalize_repo(local.get("repo"))
        branch = (branch_override or local.get("branch") or "main").strip()
        if not repo or "/" not in repo:
            raise RuntimeError("GitHub depo adresi geçersiz.")

        clean_token = (token or "").strip()
        headers: dict[str, str] = {}
        if clean_token:
            url = f"https://api.github.com/repos/{repo}/zipball/{branch}"
            headers["Authorization"] = f"Bearer {clean_token}"
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        else:
            url = f"https://github.com/{repo}/archive/refs/heads/{branch}.zip"

        zip_bytes = self._http_get_bytes(url, headers=headers, timeout=45)
        return self._apply_zip_bytes(zip_bytes)

    async def apply_update(
        self,
        repo_override: str | None = None,
        branch_override: str | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._download_and_apply_sync, repo_override, branch_override, token
        )

    def trigger_self_restart(self) -> None:
        """Güncelleme uygulandıktan sonra sunucuyu temizce yeniden başlatır."""
        py_exe = sys.executable
        run_py = str(self.base_dir / "run.py")
        cwd = str(self.base_dir)
        if sys.platform == "win32":
            # Spawn a tiny detached helper that waits 1s for current process to exit and starts the new server
            ps_script = (
                f"Start-Sleep -Milliseconds 1200; "
                f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
                f"-Arguments @{{ CommandLine = '\"{py_exe}\" \"{run_py}\"'; CurrentDirectory = '{cwd}' }} | Out-Null"
            )
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
                cwd=cwd,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
        else:
            subprocess.Popen(
                [py_exe, run_py],
                cwd=cwd,
                start_new_session=True,
                close_fds=True,
            )
