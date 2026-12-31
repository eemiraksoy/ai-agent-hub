from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".heif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".tgz"}
CONVERTIBLE_DOC_EXTS = {
    ".pdf",
    ".pptx",
    ".ppt",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".html",
    ".htm",
    ".rtf",
    ".epub",
    ".zip",
    ".rar",
    ".7z",
}
PLAIN_TEXT_EXTS = {
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".css",
    ".m",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".java",
    ".rs",
    ".go",
    ".sql",
    ".sh",
    ".ps1",
    ".bat",
    ".tex",
    ".bib",
    ".cls",
    ".sty",
    ".cfg",
    ".ini",
    ".log",
}

SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9._\-\u00C0-\u024F\u011E\u011F\u0130\u0131\u015E\u015F ]+")


def _sanitize_filename(name: str) -> str:
    base = Path(name or "dosya").name
    cleaned = SAFE_FILENAME_RE.sub("_", base).strip(" .")
    return cleaned or "dosya"


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, round(len(text) / 3.8))


class AttachmentService:
    """
    Kullanıcının yüklediği PDF, PPTX, DOCX, XLSX, ZIP, görsel ve kod dosyalarını yönetir;
    Microsoft MarkItDown ve IBM Docling ile temiz Markdown (.md) dosyasına dönüştürür.
    """

    def __init__(self, uploads_root: Path | None = None) -> None:
        base_dir = Path(__file__).resolve().parent.parent.parent / "data"
        self.uploads_root = uploads_root or (base_dir / "uploads")
        self.uploads_root.mkdir(parents=True, exist_ok=True)
        self.md_cache_dir = self.uploads_root / "_md_cache"
        self.md_cache_dir.mkdir(parents=True, exist_ok=True)
        self._markitdown_instance: Any = None
        self._docling_instance: Any = None
        self._docling_ocr_instance: Any = None

    def get_plugin_status(self) -> dict[str, bool]:
        return {
            "markitdown": bool(importlib.util.find_spec("markitdown")),
            "docling": bool(importlib.util.find_spec("docling")),
        }

    def save_upload(self, filename: str, raw_bytes: bytes) -> dict[str, Any]:
        uid = str(uuid.uuid4())
        safe_name = _sanitize_filename(filename)
        item_dir = self.uploads_root / uid
        item_dir.mkdir(parents=True, exist_ok=True)
        file_path = item_dir / safe_name
        file_path.write_bytes(raw_bytes)

        ext = file_path.suffix.lower()
        if ext in IMAGE_EXTS:
            kind = "image"
        elif ext in VIDEO_EXTS:
            kind = "video"
        elif ext in CONVERTIBLE_DOC_EXTS:
            kind = "document"
        elif ext in PLAIN_TEXT_EXTS:
            kind = "text"
        else:
            kind = "file"

        meta = {
            "id": uid,
            "name": safe_name,
            "ext": ext,
            "kind": kind,
            "size_bytes": len(raw_bytes),
            "path": str(file_path),
            "convertible": ext in CONVERTIBLE_DOC_EXTS,
            "converted": False,
            "converter": None,
            "md_name": None,
            "md_path": None,
            "md_size_bytes": None,
            "estimated_tokens": None,
            "error": None,
        }
        self._write_meta(item_dir, meta)
        return meta

    def get_attachment(self, upload_id: str) -> dict[str, Any] | None:
        uid = str(upload_id or "").strip()
        if not uid or "/" in uid or "\\" in uid or ".." in uid or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", uid):
            return None
        root_resolved = self.uploads_root.resolve()
        item_dir = (self.uploads_root / uid).resolve()
        try:
            item_dir.relative_to(root_resolved)
        except ValueError:
            return None
        meta_path = item_dir / "_meta.json"
        if not meta_path.is_file():
            return None
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def get_attachments(self, upload_ids: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for uid in upload_ids:
            meta = self.get_attachment(uid)
            if meta:
                out.append(meta)
        return out

    def get_markdown_content(self, upload_id: str) -> str | None:
        meta = self.get_attachment(upload_id)
        if not meta or not meta.get("md_path"):
            return None
        p = Path(meta["md_path"])
        if not p.is_file():
            return None
        return p.read_text(encoding="utf-8", errors="replace")

    async def convert_to_markdown(self, upload_id: str, engine: str) -> dict[str, Any]:
        meta = self.get_attachment(upload_id)
        if not meta:
            raise FileNotFoundError("Yüklenen dosya bulunamadı.")
        if engine not in ("markitdown", "docling"):
            raise ValueError("Geçersiz dönüştürücü (markitdown veya docling olmalı).")

        # Return cached conversion if already converted with same engine
        if meta.get("converted") and meta.get("converter") == engine and meta.get("md_path"):
            if Path(meta["md_path"]).is_file():
                return meta

        src_path = Path(meta["path"])
        if not src_path.is_file():
            raise FileNotFoundError("Kaynak dosya diskte bulunamadı.")

        # Global SHA-256 content cache so re-uploading the same PDF/PPTX is instant!
        import hashlib

        file_hash = hashlib.sha256(src_path.read_bytes()).hexdigest()[:24]
        global_cache_path = self.md_cache_dir / f"{file_hash}.{engine}.md"
        if global_cache_path.is_file():
            md_text = global_cache_path.read_text(encoding="utf-8", errors="replace").strip()
        else:
            md_text = await asyncio.to_thread(self._convert_path_sync, src_path, engine)
            md_text = (md_text or "").strip()
            if md_text:
                try:
                    global_cache_path.write_text(md_text, encoding="utf-8")
                except Exception:
                    pass
        if not md_text:
            raise RuntimeError(f"{engine} çıktısı boş döndü.")

        md_name = f"{src_path.stem}.md"
        md_path = src_path.parent / f"{src_path.stem}.{engine}.md"
        md_path.write_text(md_text, encoding="utf-8")

        meta["converted"] = True
        meta["converter"] = engine
        meta["md_name"] = md_name
        meta["md_path"] = str(md_path)
        meta["md_size_bytes"] = len(md_text.encode("utf-8"))
        meta["estimated_tokens"] = estimate_tokens(md_text)
        meta["error"] = None
        self._write_meta(src_path.parent, meta)
        return meta

    def revert_to_raw(self, upload_id: str) -> dict[str, Any] | None:
        meta = self.get_attachment(upload_id)
        if not meta:
            return None
        meta["converted"] = False
        meta["converter"] = None
        meta["md_name"] = None
        meta["md_path"] = None
        meta["md_size_bytes"] = None
        meta["estimated_tokens"] = None
        meta["error"] = None
        self._write_meta(Path(meta["path"]).parent, meta)
        return meta

    def _convert_path_sync(self, src_path: Path, engine: str) -> str:
        ext = src_path.suffix.lower()
        if ext in ARCHIVE_EXTS:
            return self._convert_archive_sync(src_path, engine)
        if ext in PLAIN_TEXT_EXTS and ext not in (".html", ".htm"):
            raw = src_path.read_text(encoding="utf-8", errors="replace")
            return f"# {src_path.name}\n\n```\n{raw}\n```"
        if engine == "markitdown":
            return self._run_markitdown(src_path)
        return self._run_docling(src_path)

    @staticmethod
    def _extract_archive_to_dir(archive_path: Path, tmp_root: Path) -> None:
        ext = archive_path.suffix.lower()
        if ext == ".zip":
            resolved_root = tmp_root.resolve()
            max_file = 25 * 1024 * 1024
            max_total = 100 * 1024 * 1024
            total_written = 0
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    # Pre-check declared uncompressed size BEFORE reading into memory (zip-bomb guard)
                    if info.file_size > max_file or (total_written + info.file_size) > max_total:
                        continue
                    target = (resolved_root / info.filename).resolve()
                    if not target.is_relative_to(resolved_root):
                        continue
                    # Stream-read with hard cap so forged ZipInfo.file_size headers cannot bypass limit
                    with zf.open(info, "r") as src_f:
                        data = src_f.read(max_file + 1)
                    if len(data) > max_file or (total_written + len(data)) > max_total:
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    total_written += len(data)
            return

        # Try external extractors for .rar / .7z / .tar / .tgz
        candidates: list[list[str]] = []
        if ext == ".rar":
            unrar = (
                shutil.which("unrar")
                or next(
                    (
                        p
                        for p in (
                            r"C:\Program Files\WinRAR\UnRAR.exe",
                            r"C:\Program Files (x86)\WinRAR\UnRAR.exe",
                        )
                        if Path(p).is_file()
                    ),
                    None,
                )
            )
            if unrar:
                candidates.append([unrar, "x", "-o+", "-y", str(archive_path), str(tmp_root) + "\\"])
        seven_z = (
            shutil.which("7z")
            or next(
                (
                    p
                    for p in (
                        r"C:\Program Files\7-Zip\7z.exe",
                        r"C:\Program Files (x86)\7-Zip\7z.exe",
                    )
                    if Path(p).is_file()
                ),
                None,
            )
        )
        if seven_z:
            candidates.append([seven_z, "x", "-y", f"-o{tmp_root}", str(archive_path)])
        tar_bin = shutil.which("tar")
        if tar_bin:
            candidates.append([tar_bin, "-xf", str(archive_path), "-C", str(tmp_root)])

        last_err = ""
        for cmd in candidates:
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0 and any(tmp_root.rglob("*")):
                    return
                last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            except Exception as exc:
                last_err = str(exc)
        raise RuntimeError(
            f"Arşiv açılamadı ({archive_path.name}): {last_err or 'uygun arşiv aracı bulunamadı'}"
        )

    def _convert_archive_sync(
        self, archive_path: Path, engine: str = "markitdown", _depth: int = 0
    ) -> str:
        sections: list[str] = [f"# Arşiv Dosyası: {archive_path.name}\n"]
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir).resolve()
            self._extract_archive_to_dir(archive_path, tmp_root)

            def _is_safe_extracted_file(p: Path) -> bool:
                try:
                    if p.is_symlink() or not p.is_file():
                        return False
                    resolved = p.resolve()
                    return resolved.is_relative_to(tmp_root) and resolved.is_file()
                except Exception:
                    return False

            all_files = sorted(
                (p for p in tmp_root.rglob("*") if _is_safe_extracted_file(p)),
                key=lambda p: str(p.relative_to(tmp_root)).lower(),
            )
            file_list = [str(p.relative_to(tmp_root)).replace("\\", "/") for p in all_files]
            if file_list:
                sections.append("## İçerik Listesi\n" + "\n".join(f"- `{f}`" for f in file_list[:80]))

            converted_count = 0
            for target in all_files:
                if converted_count >= 30:
                    break
                if target.stat().st_size > 25 * 1024 * 1024:
                    continue
                rel = str(target.relative_to(tmp_root)).replace("\\", "/")
                ext = target.suffix.lower()
                try:
                    if ext in ARCHIVE_EXTS and _depth < 2:
                        nested = self._convert_archive_sync(target, engine, _depth=_depth + 1)
                        if nested.strip():
                            sections.append(f"## {rel}\n\n{nested.strip()}\n")
                            converted_count += 1
                    elif ext in (".pdf", ".pptx", ".ppt", ".docx", ".doc", ".xlsx", ".xls", ".html", ".htm", ".rtf"):
                        body = (
                            self._run_markitdown(target)
                            if engine == "markitdown"
                            else self._run_docling(target)
                        )
                        if body.strip():
                            sections.append(f"## {rel}\n\n{body.strip()}\n")
                            converted_count += 1
                    elif ext in PLAIN_TEXT_EXTS:
                        txt = target.read_text(encoding="utf-8", errors="replace")
                        if txt.strip():
                            sections.append(f"## {rel}\n\n```\n{txt[:20000]}\n```\n")
                            converted_count += 1
                except Exception as exc:
                    sections.append(f"## {rel}\n*(Dönüştürülemedi: {exc})*\n")
        return "\n\n---\n\n".join(sections)

    def _run_markitdown(self, path: Path) -> str:
        if self._markitdown_instance is None:
            from markitdown import MarkItDown

            self._markitdown_instance = MarkItDown()
        res = self._markitdown_instance.convert(str(path))
        return str(getattr(res, "text_content", "") or getattr(res, "markdown", "") or "")

    def _run_docling(self, path: Path) -> str:
        import os
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            AcceleratorDevice,
            AcceleratorOptions,
            PdfPipelineOptions,
            TableFormerMode,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption

        threads = min(12, os.cpu_count() or 8)

        # 1) Fast digital-PDF pipeline (do_ocr=False + TableFormerMode.FAST + multi-core CPU)
        #    5x–10x faster on academic/IEEE digital PDFs without losing tables or headings!
        if self._docling_instance is None:
            fast_opts = PdfPipelineOptions(
                do_ocr=False,
                do_table_structure=True,
            )
            fast_opts.table_structure_options.mode = TableFormerMode.FAST
            fast_opts.accelerator_options = AcceleratorOptions(
                num_threads=threads,
                device=AcceleratorDevice.AUTO,
            )
            self._docling_instance = DocumentConverter(
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=fast_opts)
                }
            )

        res = self._docling_instance.convert(str(path))
        doc = getattr(res, "document", None)
        md_out = (
            str(doc.export_to_markdown())
            if (doc is not None and hasattr(doc, "export_to_markdown"))
            else str(res)
        ).strip()

        # 2) Automatic OCR fallback ONLY if this was a scanned/image-only PDF (< 120 chars extracted)
        if path.suffix.lower() == ".pdf" and len(md_out) < 120:
            if self._docling_ocr_instance is None:
                ocr_opts = PdfPipelineOptions(
                    do_ocr=True,
                    do_table_structure=True,
                )
                ocr_opts.table_structure_options.mode = TableFormerMode.FAST
                ocr_opts.accelerator_options = AcceleratorOptions(
                    num_threads=threads,
                    device=AcceleratorDevice.AUTO,
                )
                self._docling_ocr_instance = DocumentConverter(
                    format_options={
                        InputFormat.PDF: PdfFormatOption(pipeline_options=ocr_opts)
                    }
                )
            res_ocr = self._docling_ocr_instance.convert(str(path))
            doc_ocr = getattr(res_ocr, "document", None)
            md_ocr = (
                str(doc_ocr.export_to_markdown())
                if (doc_ocr is not None and hasattr(doc_ocr, "export_to_markdown"))
                else str(res_ocr)
            ).strip()
            if len(md_ocr) > len(md_out):
                return md_ocr

        return md_out

    @staticmethod
    def _write_meta(item_dir: Path, meta: dict[str, Any]) -> None:
        (item_dir / "_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


_SHARED_MARKITDOWN: Any = None


def _get_shared_markitdown() -> Any:
    global _SHARED_MARKITDOWN
    if _SHARED_MARKITDOWN is None:
        from markitdown import MarkItDown

        _SHARED_MARKITDOWN = MarkItDown()
    return _SHARED_MARKITDOWN


def build_attachment_prompt_block(
    attachments: list[dict[str, Any]],
) -> tuple[str, list[str], list[str]]:
    """
    Yüklenen eklerden:
      1) Prompt'a eklenecek temiz Markdown / metin / dosya referans bloğunu,
      2) CLI'a geçirilecek görsel yollarını (`image_paths`),
      3) CLI'ın okuyabilmesi gereken ek klasörleri (`extra_dirs`)
    döndürür.

    Önemli: Bir dosya MarkItDown veya Docling ile `.md` formatına çevrildiyse,
    orijinal ağır PDF/PPTX/DOCX yerine YALNIZCA temiz `.md` içeriği/dosyası gönderilir!
    """
    if not attachments:
        return "", [], []

    blocks: list[str] = []
    image_paths: list[str] = []
    extra_dirs: list[str] = []

    def _track_dir(p: str) -> None:
        parent = str(Path(p).parent)
        if parent not in extra_dirs:
            extra_dirs.append(parent)

    for att in attachments:
        name = att.get("name", "dosya")
        kind = att.get("kind", "file")
        raw_path = att.get("path", "")

        # 1. Converted to Markdown via MarkItDown or Docling -> send ONLY clean .md!
        if att.get("converted") and att.get("md_path") and Path(att["md_path"]).is_file():
            md_path = Path(att["md_path"])
            _track_dir(str(md_path))
            md_text = md_path.read_text(encoding="utf-8", errors="replace").strip()
            conv = att.get("converter", "markdown")
            md_name = att.get("md_name") or md_path.name
            if len(md_text) <= 45000:
                blocks.append(
                    f'<ek_belge ad="{md_name}" kaynak="{name}" donusturucu="{conv}">\n'
                    f"{md_text}\n"
                    f"</ek_belge>"
                )
            else:
                blocks.append(
                    f'<ek_belge ad="{md_name}" kaynak="{name}" donusturucu="{conv}" '
                    f'dosya_yolu="{md_path}" kisaltildi="evet">\n'
                    f"{md_text[:40000]}\n\n"
                    f"... [Kalan kısım uzun olduğu için kesildi. Tam Markdown dosyası: {md_path}]\n"
                    f"</ek_belge>"
                )
            continue

        # 2. Image attachment
        if kind == "image" and raw_path and Path(raw_path).is_file():
            image_paths.append(raw_path)
            _track_dir(raw_path)
            blocks.append(
                f'<ek_gorsel ad="{name}" dosya_yolu="{raw_path}">'
                f"Kullanıcı bu görseli ekledi; görseli inceleyerek yanıtla."
                f"</ek_gorsel>"
            )
            continue

        # 2b. Video attachment -> auto-transcode compact <10 MB audio+video MP4 preview for Gemini read_file
        if (kind == "video" or (raw_path and Path(raw_path).suffix.lower() in VIDEO_EXTS)) and raw_path and Path(raw_path).is_file():
            raw_p = Path(raw_path)
            _track_dir(raw_path)
            watch_path = raw_p
            size_mb = raw_p.stat().st_size / (1024 * 1024)
            if size_mb > 12.0 or raw_p.suffix.lower() != ".mp4":
                preview_p = raw_p.with_name(f"{raw_p.stem}_ai_preview.mp4")
                if not preview_p.is_file():
                    try:
                        from server.scripts.make_video_preview import make_video_preview

                        make_video_preview(raw_p, preview_p)
                    except Exception:
                        preview_p = raw_p
                if preview_p.is_file():
                    watch_path = preview_p
                    size_mb = preview_p.stat().st_size / (1024 * 1024)
            blocks.append(
                f'<ek_video ad="{name}" dosya_yolu="{raw_path}" onizleme_yolu="{watch_path}" boyut_mb="{size_mb:.2f}">'
                f"Kullanıcı bu videoyu ekledi. Videoyu ses ve görüntü olarak doğrudan incelemek için read_file aracıyla `{watch_path}` dosyasını açabilirsin."
                f"</ek_video>"
            )
            continue

        # 3. Plain text / code file
        if kind == "text" and raw_path and Path(raw_path).is_file():
            _track_dir(raw_path)
            txt = Path(raw_path).read_text(encoding="utf-8", errors="replace")
            if len(txt) <= 18000:
                blocks.append(f'<ek_dosya ad="{name}">\n{txt}\n</ek_dosya>')
            else:
                blocks.append(
                    f'<ek_dosya ad="{name}" dosya_yolu="{raw_path}">\n'
                    f"{txt[:12000]}\n... [Tam dosya yolu: {raw_path}]\n</ek_dosya>"
                )
            continue

        # 4. Raw unconverted archive (.zip / .rar / .7z / .tar) -> auto-extract so Chat mode can read it!
        if raw_path and Path(raw_path).is_file() and Path(raw_path).suffix.lower() in ARCHIVE_EXTS:
            raw_p = Path(raw_path)
            _track_dir(raw_path)
            cache_md = raw_p.parent / f"{raw_p.stem}.auto_archive.md"
            extracted_md = ""
            if cache_md.is_file():
                extracted_md = cache_md.read_text(encoding="utf-8", errors="replace").strip()
            else:
                try:
                    svc = AttachmentService(uploads_root=raw_p.parent.parent)
                    extracted_md = svc._convert_archive_sync(raw_p, "markitdown").strip()
                    if extracted_md:
                        cache_md.write_text(extracted_md, encoding="utf-8")
                except Exception as exc:
                    extracted_md = f"(Arşiv içeriği otomatik çıkarılamadı: {exc})"
            if len(extracted_md) <= 18000:
                blocks.append(
                    f'<ek_arsiv ad="{name}" dosya_yolu="{raw_path}">\n'
                    f"{extracted_md}\n"
                    f"</ek_arsiv>"
                )
            else:
                blocks.append(
                    f'<ek_arsiv ad="{name}" dosya_yolu="{raw_path}" tam_ozet_yolu="{cache_md}" kisaltildi="evet">\n'
                    f"{extracted_md[:14000]}\n\n"
                    f"... [Kalan kısım uzun olduğu için kesildi. Tam arşiv içeriği: {cache_md}]\n"
                    f"</ek_arsiv>"
                )
            continue

        # 5. Raw unconverted document (PDF / DOCX / PPTX / XLSX / etc.) -> auto-extract text so Chat mode reads it!
        if raw_path and Path(raw_path).is_file():
            raw_p = Path(raw_path)
            _track_dir(raw_path)
            if raw_p.suffix.lower() in CONVERTIBLE_DOC_EXTS:
                cache_md = raw_p.parent / f"{raw_p.stem}.auto_doc.md"
                extracted_txt = ""
                if cache_md.is_file():
                    extracted_txt = cache_md.read_text(encoding="utf-8", errors="replace").strip()
                else:
                    try:
                        res_md = _get_shared_markitdown().convert(str(raw_p))
                        extracted_txt = str(
                            getattr(res_md, "text_content", "") or getattr(res_md, "markdown", "") or ""
                        ).strip()
                        if extracted_txt:
                            cache_md.write_text(extracted_txt, encoding="utf-8")
                    except Exception:
                        extracted_txt = ""
                if extracted_txt:
                    if len(extracted_txt) <= 45000:
                        blocks.append(
                            f'<ek_belge ad="{name}" dosya_yolu="{raw_path}" otomatik_okuma="evet">\n'
                            f"{extracted_txt}\n"
                            f"</ek_belge>"
                        )
                    else:
                        blocks.append(
                            f'<ek_belge ad="{name}" dosya_yolu="{raw_path}" tam_metin_yolu="{cache_md}" otomatik_okuma="evet" kisaltildi="evet">\n'
                            f"{extracted_txt[:40000]}\n\n"
                            f"... [Kalan kısım uzun olduğu için kesildi. Tam metin dosyası: {cache_md}]\n"
                            f"</ek_belge>"
                        )
                    continue
            blocks.append(
                f'<ek_dosya ad="{name}" dosya_yolu="{raw_path}">'
                f"Kullanıcı bu ham dosyayı ekledi: {raw_path}"
                f"</ek_dosya>"
            )

    if not blocks:
        return "", image_paths, extra_dirs

    joined = (
        "<eklenen_dosyalar>\n"
        + "\n\n".join(blocks)
        + "\n</eklenen_dosyalar>"
    )
    return joined, image_paths, extra_dirs
