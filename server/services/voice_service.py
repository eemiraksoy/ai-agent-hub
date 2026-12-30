from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any


TECH_PROMPT = (
    "Cadence, Virtuoso, Spectre, AMS, Verilog, Verilog-A, layout, post-layout, "
    "DCO, FLL, PLL, VCO, dither, LSB, Delta-Sigma, jitter, cycle, decoder, NAND cap, "
    "CSV, MATLAB, Gemini, Claude, ChatGPT, Codex, Python, LaTeX."
)

# Post-corrections for common Turkish phonetics of AI, IC/RF, and electronics terms
VOICE_FIXES: list[tuple[re.Pattern[str], Any]] = [
    # AI & software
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
    (re.compile(r"\b[Mm]etle[bp]\b|\b[Mm]atlap\b"), "MATLAB"),
    (re.compile(r"\b[Ss]imülink\b"), "Simulink"),
    # EDA / IC / RF / Verilog
    (re.compile(r"\b[Kk](?:eyd[oıiu]ns|eyd[eıi]nz|adens)('?[a-zçğıöşü]+)?\b", re.IGNORECASE),
     lambda m: f"Cadence'{m.group(1).lstrip(chr(39))}" if m.group(1) else "Cadence"),
    (re.compile(r"\b[Vv]erilo[gk]\s*[-]?\s*[Aa]\b"), "Verilog-A"),
    (re.compile(r"\b[Vv]erilok('?(?:la|ta|tan|da|dan|u|a|un))?\b", re.IGNORECASE),
     lambda m: f"Verilog'{m.group(1).lstrip(chr(39))}" if m.group(1) else "Verilog"),
    (re.compile(r"\b[Dd][ei][ck]od[uıe]r('?[a-zçğıöşü]+)?\b", re.IGNORECASE),
     lambda m: f"Decoder'{m.group(1).lstrip(chr(39))}" if m.group(1) else "Decoder"),
    (re.compile(r"\b(?:DITR|dit[eı]r)('?[a-zçğıöşü]+)?\b", re.IGNORECASE),
     lambda m: f"dither'{m.group(1).lstrip(chr(39))}" if m.group(1) else "dither"),
    (re.compile(r"\bLSP('?[a-zçğıöşü]+)?\b"),
     lambda m: f"LSB'{m.group(1).lstrip(chr(39))}" if m.group(1) else "LSB"),
    (re.compile(r"\b[Ss]pekt[ıi]?r\b"), "Spectre"),
    (re.compile(r"\b[Vv][iı]rt[üu]ozo\b"), "Virtuoso"),
    (re.compile(r"\b(?:lead|leyt|leyaut|leavt)\s+sonrası\b", re.IGNORECASE), "layout sonrası"),
    (re.compile(r"\b(?:leyaut|leavt)\b", re.IGNORECASE), "layout"),
    (re.compile(r"\bEMS(\s+simülasyon[a-zçğıöşü]*)\b"), r"AMS\1"),
    # Common Turkish ASR slips in engineering dictation
    (re.compile(r"\bmodeleme([a-zçğıöşü]*)\b", re.IGNORECASE), r"modelleme\1"),
    (re.compile(r"\bmodeley([a-zçğıöşü]+)\b", re.IGNORECASE), r"modelley\1"),
    (re.compile(r"\bnihayi\b", re.IGNORECASE), "nihai"),
    (re.compile(r"\bprojiyi\b", re.IGNORECASE), "projeyi"),
    (re.compile(r"\btasarı\s+mı\?", re.IGNORECASE), "tasarımı"),
    (re.compile(r"\bblock(lar[a-zçğıöşü]*)\b", re.IGNORECASE), r"blok\1"),
    (re.compile(r"\bbir\s+çoğu\b", re.IGNORECASE), "birçoğu"),
]


def _register_nvidia_cuda_dlls() -> None:
    """Windows'ta pip ile kurulan nvidia-cublas-cu12 / nvidia-cudnn-cu12 DLL klasörlerini yükler."""
    if os.name != "nt":
        return
    seen: set[str] = set()
    for base in list(sys.path):
        if not base:
            continue
        nv_root = Path(base) / "nvidia"
        if not nv_root.is_dir():
            continue
        for bin_dir in nv_root.glob("*/bin"):
            if not bin_dir.is_dir():
                continue
            s = str(bin_dir)
            if s in seen:
                continue
            seen.add(s)
            try:
                os.add_dll_directory(s)
            except Exception:
                pass
            if s not in os.environ.get("PATH", ""):
                os.environ["PATH"] = s + os.pathsep + os.environ.get("PATH", "")


def apply_tech_fixes(text: str) -> str:
    out = text.strip()
    for pat, repl in VOICE_FIXES:
        out = pat.sub(repl, out)
    # Collapse double spaces left by chunk joining
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def _merge_context_terms(base_prompt: str, context_terms: str | None) -> str:
    """Append only short technical acronyms/identifiers (max 8) to initial_prompt without bloating it."""
    if not context_terms or not context_terms.strip():
        return base_prompt
    extras: list[str] = []
    seen = {w.lower() for w in re.findall(r"[A-Za-z0-9_.\-+]+", base_prompt)}
    # Only pick uppercase/mixed-case technical tokens (e.g. ELE514, TDC, MUX, Varactor, Kalman)
    for tok in re.findall(r"\b[A-Z][A-Za-z0-9_.\-+]{1,20}\b", context_terms):
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            extras.append(tok)
        if len(extras) >= 8:
            break
    if not extras:
        return base_prompt
    return f"{base_prompt} {', '.join(extras)}."


class VoiceService:
    """Yerel, ücretsiz ve offline faster-whisper ses -> metin servisi (TR + EN teknik terimler, GPU/CPU otomatik)."""

    def __init__(self, model_size: str | None = None, prewarm: bool = True) -> None:
        self.model_size = (model_size or os.environ.get("RELAY_WHISPER_MODEL") or "large-v3-turbo").strip()
        self._model: Any = None
        self._device: str = "cpu"
        self._compute_type: str = "int8"
        self._lock = threading.Lock()
        if (
            prewarm
            and self.is_available()
            and not os.environ.get("RELAY_SKIP_VOICE_PREWARM")
            and "unittest" not in sys.modules
        ):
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
            "device": self._device if (avail and self._model is not None) else None,
            "compute_type": self._compute_type if (avail and self._model is not None) else None,
            "loaded": self._model is not None,
        }

    def _load_model_unlocked(self, force_cpu: bool = False) -> Any:
        from faster_whisper import WhisperModel  # type: ignore

        _register_nvidia_cuda_dlls()
        threads = max(2, min(12, os.cpu_count() or 4))

        use_cuda = False
        if not force_cpu:
            try:
                import ctranslate2  # type: ignore

                use_cuda = ctranslate2.get_cuda_device_count() > 0
            except Exception:
                use_cuda = False

        if use_cuda:
            for ctype in ("int8_float16", "float16"):
                try:
                    m = WhisperModel(
                        self.model_size,
                        device="cuda",
                        compute_type=ctype,
                    )
                    self._model = m
                    self._device = "cuda"
                    self._compute_type = ctype
                    return m
                except Exception:
                    continue

        m = WhisperModel(
            self.model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
        )
        self._model = m
        self._device = "cpu"
        self._compute_type = "int8"
        return m

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                return self._load_model_unlocked(force_cpu=False)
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

    def _run_transcribe(
        self,
        model: Any,
        audio_np: Any,
        lang_arg: str | None,
        prompt: str,
    ) -> tuple[list[str], Any]:
        beam = 5 if self._device == "cuda" else 3
        kwargs: dict[str, Any] = {
            "language": lang_arg,
            "beam_size": beam,
            "best_of": 3,
            "temperature": [0.0, 0.2, 0.4],
            "condition_on_previous_text": False,
            "compression_ratio_threshold": 2.2,
            "no_speech_threshold": 0.6,
            "hallucination_silence_threshold": 1.5,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 400, "speech_pad_ms": 300},
            "initial_prompt": prompt,
        }
        try:
            segments, info = model.transcribe(audio_np, **kwargs)
        except TypeError:
            kwargs.pop("hallucination_silence_threshold", None)
            segments, info = model.transcribe(audio_np, **kwargs)
        parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return parts, info

    def _transcribe_sync(
        self,
        audio_bytes: bytes,
        suffix: str = ".webm",
        language: str | None = "tr",
        context_terms: str | None = None,
    ) -> dict[str, Any]:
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
                return {
                    "text": "",
                    "language": language or "tr",
                    "engine": f"faster-whisper ({self.model_size}, {self._device})",
                }

            lang_arg = language if language in ("tr", "en") else None
            prompt = _merge_context_terms(TECH_PROMPT, context_terms)
            try:
                parts, info = self._run_transcribe(model, audio_np, lang_arg, prompt)
            except RuntimeError:
                if self._device == "cuda":
                    with self._lock:
                        model = self._load_model_unlocked(force_cpu=True)
                    parts, info = self._run_transcribe(model, audio_np, lang_arg, prompt)
                else:
                    raise
            raw_text = " ".join(parts).strip()
            cleaned = apply_tech_fixes(raw_text)
            return {
                "text": cleaned,
                "language": getattr(info, "language", lang_arg or "auto"),
                "engine": f"faster-whisper ({self.model_size}, {self._device})",
            }
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def transcribe(
        self,
        audio_bytes: bytes,
        suffix: str = ".webm",
        language: str | None = "tr",
        context_terms: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._transcribe_sync, audio_bytes, suffix, language, context_terms
        )
