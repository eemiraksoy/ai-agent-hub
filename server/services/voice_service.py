from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any


TECH_PROMPT = (
    "Gemini, Claude, ChatGPT, Codex, Antigravity, MarkItDown, Docling, "
    "compact, LaTeX, Python, GitHub, PDF, Markdown, Mermaid, Matris, Gramian, "
    "RF filtre, LTI, LTV, DCO, AWR."
)

# Subtle post-corrections for common Turkish phonetics of AI / tech terms
VOICE_FIXES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[Cc]emil\b"), "Gemini"),
    (re.compile(r"\b[Cc]emini\b"), "Gemini"),
    (re.compile(r"\b[Gg]eminay\b"), "Gemini"),
    (re.compile(r"\b[Kk]lot\b"), "Claude"),
    (re.compile(r"\b[Kk]lod\b"), "Claude"),
    (re.compile(r"\b[Kk]odeks\b"), "Codex"),
    (re.compile(r"\b[Dd]okling\b"), "Docling"),
    (re.compile(r"\b[Mm]arkitdavn\b"), "MarkItDown"),
    (re.compile(r"\b[Pp]ayton\b"), "Python"),
    (re.compile(r"\b[Ll]ateks\b"), "LaTeX"),
]


def apply_tech_fixes(text: str) -> str:
    out = text.strip()
    for pat, repl in VOICE_FIXES:
        out = pat.sub(repl, out)
    return out


class VoiceService:
    """Yerel, ücretsiz ve offline faster-whisper ses -> metin servisi (TR + EN teknik terimler)."""

    def __init__(self, model_size: str = "small", prewarm: bool = True) -> None:
        self.model_size = model_size
        self._model: Any = None
        self._lock = threading.Lock()
        if prewarm and self.is_available():
            threading.Thread(target=self._safe_prewarm, daemon=True).start()

    def _safe_prewarm(self) -> None:
        try:
            self._get_model()
        except Exception:
            pass

    def is_available(self) -> bool:
        return importlib.util.find_spec("faster_whisper") is not None

    def get_status(self) -> dict[str, Any]:
        avail = self.is_available()
        return {
            "whisper_available": avail,
            "model": self.model_size if avail else None,
            "loaded": self._model is not None,
        }

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel  # type: ignore

                threads = max(2, min(8, os.cpu_count() or 4))
                self._model = WhisperModel(
                    self.model_size,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=threads,
                )
        return self._model

    @staticmethod
    def _decode_audio_to_16k_mono(audio_path: Path) -> Any:
        """PyAV 19+ uyumlu şekilde (metadata_errors olmadan) herhangi bir WebM/Ogg/WAV sesini 16kHz mono float32 numpy dizisine çevirir."""
        import av  # type: ignore
        import numpy as np  # type: ignore

        chunks: list[Any] = []
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        with av.open(str(audio_path)) as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if not audio_streams:
                return np.zeros((0,), dtype=np.float32)
            for frame in container.decode(audio_streams[0]):
                resampled = resampler.resample(frame)
                if not isinstance(resampled, list):
                    resampled = [resampled]
                for rf in resampled:
                    if rf is not None:
                        arr = rf.to_ndarray()
                        if arr.ndim > 1:
                            arr = arr[0]
                        chunks.append(arr.astype(np.float32, copy=False))
            # Flush resampler
            flushed = resampler.resample(None)
            if flushed:
                if not isinstance(flushed, list):
                    flushed = [flushed]
                for rf in flushed:
                    if rf is not None:
                        arr = rf.to_ndarray()
                        if arr.ndim > 1:
                            arr = arr[0]
                        chunks.append(arr.astype(np.float32, copy=False))

        if not chunks:
            return np.zeros((0,), dtype=np.float32)
        return np.concatenate(chunks)

    def _transcribe_sync(self, audio_bytes: bytes, suffix: str = ".webm", language: str | None = "tr") -> dict[str, Any]:
        if not self.is_available():
            raise RuntimeError("faster-whisper paketi kurulu değil.")
        if not audio_bytes:
            return {"text": "", "engine": "faster-whisper"}

        model = self._get_model()
        clean_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        with tempfile.NamedTemporaryFile(delete=False, suffix=clean_suffix) as tf:
            tf.write(audio_bytes)
            tmp_path = Path(tf.name)

        try:
            audio_np = self._decode_audio_to_16k_mono(tmp_path)
            if len(audio_np) == 0:
                return {"text": "", "language": language or "tr", "engine": f"faster-whisper ({self.model_size})"}

            lang_arg = language if language in ("tr", "en") else None
            segments, info = model.transcribe(
                audio_np,
                language=lang_arg,
                beam_size=1,
                best_of=1,
                condition_on_previous_text=False,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
                initial_prompt=TECH_PROMPT,
            )
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
            raw_text = " ".join(parts).strip()
            cleaned = apply_tech_fixes(raw_text)
            return {
                "text": cleaned,
                "language": getattr(info, "language", lang_arg or "auto"),
                "engine": f"faster-whisper ({self.model_size})",
            }
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def transcribe(self, audio_bytes: bytes, suffix: str = ".webm", language: str | None = "tr") -> dict[str, Any]:
        return await asyncio.to_thread(self._transcribe_sync, audio_bytes, suffix, language)
