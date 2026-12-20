from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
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
        self._markitdown_instance: Any = None
        self._docling_instance: Any = None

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
        item_dir = self.uploads_root / upload_id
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

        md_text = await asyncio.to_thread(self._convert_path_sync, src_path, engine)
        md_text = (md_text or "").strip()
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
        if ext == ".zip":
            return self._convert_zip_sync(src_path, engine)
        if ext in PLAIN_TEXT_EXTS and ext not in (".html", ".htm"):
            raw = src_path.read_text(encoding="utf-8", errors="replace")
            return f"# {src_path.name}\n\n```\n{raw}\n```"
        if engine == "markitdown":
            return self._run_markitdown(src_path)
        return self._run_docling(src_path)

    def _convert_zip_sync(self, zip_path: Path, engine: str) -> str:
        sections: list[str] = [f"# ZIP Arşivi: {zip_path.name}\n"]
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir).resolve()
            with zipfile.ZipFile(zip_path, "r") as zf:
                extracted_count = 0
                for info in zf.infolist():
                    if info.is_dir() or extracted_count >= 30:
                        continue
                    target = (tmp_root / info.filename).resolve()
                    # Zip-slip protection
                    if not str(target).startswith(str(tmp_root)):
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = zf.read(info)
                    if len(data) > 25 * 1024 * 1024:
                        continue
                    target.write_bytes(data)
                    extracted_count += 1

                    ext = target.suffix.lower()
                    try:
                        if ext in (".pdf", ".pptx", ".docx", ".xlsx", ".html", ".htm"):
                            body = (
                                self._run_markitdown(target)
                                if engine == "markitdown"
                                else self._run_docling(target)
                            )
                            sections.append(f"## {info.filename}\n\n{body.strip()}\n")
                        elif ext in PLAIN_TEXT_EXTS:
                            txt = target.read_text(encoding="utf-8", errors="replace")
                            sections.append(f"## {info.filename}\n\n```\n{txt[:20000]}\n```\n")
                    except Exception as exc:
                        sections.append(f"## {info.filename}\n*(Dönüştürülemedi: {exc})*\n")
        return "\n\n---\n\n".join(sections)

    def _run_markitdown(self, path: Path) -> str:
        if self._markitdown_instance is None:
            from markitdown import MarkItDown

            self._markitdown_instance = MarkItDown()
        res = self._markitdown_instance.convert(str(path))
        return str(getattr(res, "text_content", "") or getattr(res, "markdown", "") or "")

    def _run_docling(self, path: Path) -> str:
        if self._docling_instance is None:
            from docling.document_converter import DocumentConverter

            self._docling_instance = DocumentConverter()
        res = self._docling_instance.convert(str(path))
        doc = getattr(res, "document", None)
        if doc is not None and hasattr(doc, "export_to_markdown"):
            return str(doc.export_to_markdown())
        return str(res)

    @staticmethod
    def _write_meta(item_dir: Path, meta: dict[str, Any]) -> None:
        (item_dir / "_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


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
            if len(md_text) <= 18000:
                blocks.append(
                    f'<ek_belge ad="{md_name}" kaynak="{name}" donusturucu="{conv}">\n'
                    f"{md_text}\n"
                    f"</ek_belge>"
                )
            else:
                blocks.append(
                    f'<ek_belge ad="{md_name}" kaynak="{name}" donusturucu="{conv}" '
                    f'dosya_yolu="{md_path}" kisaltildi="evet">\n'
                    f"{md_text[:14000]}\n\n"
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

        # 4. Raw unconverted binary file (PDF / PPTX / XLSX / ZIP)
        if raw_path and Path(raw_path).is_file():
            _track_dir(raw_path)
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
