from __future__ import annotations

import asyncio
import gc
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any


# Natural Turkish sentence keeps Whisper's Turkish grammar/punctuation natural on the first window
TECH_PROMPT = (
    "Cadence'ta DCO tasarımını yaptım, layout sonrası Spectre ve AMS simülasyonlarını koştum."
)

ALLOWED_WHISPER_MODELS: tuple[str, ...] = (
    "large-v3-turbo",
    "large-v3",
    "medium",
    "small",
)

# Short, focused default technical dictionary (feeds BOTH hotwords <= 25 AND safe alias fixes)
DEFAULT_DICTIONARY_TERMS: list[dict[str, Any]] = [
    {"term": "Cadence", "aliases": ["Keydons", "Keydins", "Keydens", "Kadens"], "context": ""},
    {"term": "Virtuoso", "aliases": ["Virtüozo", "Vırtuozo"], "context": ""},
    {"term": "Spectre", "aliases": ["Spektr", "Spektır"], "context": ""},
    {"term": "AMS", "aliases": ["EMS"], "context": "simülasyon,Cadence,Verilog,DCO,FLL,PLL"},
    {"term": "Verilog-A", "aliases": ["Verilog A", "Verilok A"], "context": ""},
    {"term": "Verilog", "aliases": ["verilok"], "context": ""},
    {"term": "layout", "aliases": ["leyaut", "leavt"], "context": ""},
    {"term": "post-layout", "aliases": [], "context": ""},
    {"term": "DCO", "aliases": [], "context": ""},
    {"term": "FLL", "aliases": [], "context": ""},
    {"term": "PLL", "aliases": [], "context": ""},
    {"term": "VCO", "aliases": [], "context": ""},
    {"term": "dither", "aliases": ["DITR", "diter", "ditır"], "context": ""},
    {"term": "LSB", "aliases": ["LSP"], "context": "DCO,FLL,PLL,VCO,TDC,DAC,ADC,dither,NAND,frekans,kHz,MHz,GHz,jitter,Cadence,Verilog,Spectre"},
    {"term": "Delta-Sigma", "aliases": [], "context": ""},
    {"term": "jitter", "aliases": [], "context": ""},
    {"term": "decoder", "aliases": ["decodur", "dekodur", "dekoder", "dikodır"], "context": ""},
    {"term": "MATLAB", "aliases": ["Metleb", "Metlab", "Matlap"], "context": ""},
    {"term": "CSV", "aliases": [], "context": ""},
]

DEFAULT_HOTWORDS = ", ".join(item["term"] for item in DEFAULT_DICTIONARY_TERMS)

_ELECTRONICS_CTX_RE = re.compile(
    r"\b(?:DCO|FLL|PLL|VCO|TDC|DAC|ADC|dither|NAND|frekans|kHz|MHz|GHz|jitter|Cadence|Verilog|Spectre)\b",
    re.IGNORECASE,
)

_SOFTWARE_LSP_RE = re.compile(
    r"\b(?:server|client|protocol|language|neovim|vscode|ide|editor)\b",
    re.IGNORECASE,
)

# Common Turkish capitalized sentence starters that should NOT be injected into hotwords
_TURKISH_STOP_CAPS = {
    "merhaba", "şimdi", "ama", "çünkü", "bunu", "yani", "burada", "sonra",
    "eğer", "fakat", "ancak", "ayrıca", "yeni", "sohbet", "proje", "agent",
    "genel", "ders", "hafta", "konu", "örnek", "bak", "işte", "peki", "tamam",
    "böyle", "şöyle", "nasıl", "neden", "hangi", "bir", "iki", "üç",
}

# General AI & Turkish ASR post-corrections (NOT duplicating personal dictionary terms!)
VOICE_FIXES: list[tuple[re.Pattern[str], Any]] = [
    # AI & software (avoid real Turkish names like "Cemil")
    (re.compile(r"\b[Cc]emini\b"), "Gemini"),
    (re.compile(r"\b[Gg]eminay\b"), "Gemini"),
    (re.compile(r"\b[Kk]lot\b"), "Claude"),
    (re.compile(r"\b[Kk]lod\b"), "Claude"),
    (re.compile(r"\b[Kk]odeks\b"), "Codex"),
    (re.compile(r"\b[Dd]okling\b"), "Docling"),
    (re.compile(r"\b[Mm]arkitdavn\b"), "MarkItDown"),
    (re.compile(r"\b[Pp]ayton\b"), "Python"),
    (re.compile(r"\b[Ll]ateks\b"), "LaTeX"),
    (re.compile(r"\b[Ss]imülink\b"), "Simulink"),
    # Multi-word & general Turkish ASR slips (context-safe)
    (re.compile(r"\b(?:lead|leyt|leyaut|leavt)\s+sonrası\b", re.IGNORECASE), "layout sonrası"),
    (re.compile(r"\bmodeleme([a-zçğıöşü]*)\b", re.IGNORECASE), r"modelleme\1"),
    (re.compile(r"\bmodeley([a-zçğıöşü]+)\b", re.IGNORECASE), r"modelley\1"),
    (re.compile(r"\bnihayi\b", re.IGNORECASE), "nihai"),
    (re.compile(r"\bprojiyi\b", re.IGNORECASE), "projeyi"),
    (re.compile(r"\b(FLL|PLL|DCO|VCO|devre|sistem|filtre|layout|şematik)\s+tasarı\s+mı\?", re.IGNORECASE), r"\1 tasarımı"),
    (re.compile(r"\bblock(lar[a-zçğıöşü]*)\b", re.IGNORECASE), r"blok\1"),
    (re.compile(r"\bbir\s+çoğu\b", re.IGNORECASE), "birçoğu"),
]

# Bounded Turkish case/plural suffixes for un-apostrophized phonetic aliases (never matches "spektrum"/"spektral")
_TR_SUF = r"(?:l[ae]r)?(?:[ıiuü]n?)?(?:[dt][ae]n?|y?l[ae]|y?[ae]|y[ıiuü])?"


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


def apply_dictionary_fixes(text: str, terms: list[dict[str, Any]] | None) -> str:
    """Apply user-defined dictionary aliases with strict suffix boundaries and optional context guard."""
    out = text
    if not terms:
        return out
    for entry in terms:
        term = str(entry.get("term") or "").strip()
        aliases = entry.get("aliases") or []
        ctx_raw = str(entry.get("context") or "").strip()
        if not term or not aliases:
            continue
        if ctx_raw:
            ctx_words = [c.strip() for c in ctx_raw.split(",") if c.strip()]
            if ctx_words:
                def _ctx_pat(w: str) -> str:
                    return re.escape(w) + (r"\w*" if len(w) >= 5 else "")

                ctx_re = re.compile(
                    r"(?<!\w)(?:" + "|".join(_ctx_pat(w) for w in ctx_words) + r")(?!\w)",
                    re.IGNORECASE,
                )
                if not ctx_re.search(out):
                    continue
        if term.upper() == "LSB" and _SOFTWARE_LSP_RE.search(out):
            continue
        for alias in aliases:
            al = str(alias or "").strip()
            if not al or al.lower() == term.lower():
                continue
            # Multi-word or short (<5) aliases require apostrophe for suffixes (prevents "Verilog AMS" -> "Verilog-A'MS", "Verilog açık" -> "Verilog-A'çık")
            strict = (" " in al) or (len(al) < 5)
            suffix_pat = r"('[a-zçğıöşü]+)?" if strict else rf"('[a-zçğıöşü]+|{_TR_SUF})?"
            pat = re.compile(
                rf"(?<!\w){re.escape(al)}{suffix_pat}(?!\w)",
                re.IGNORECASE if len(al) >= 4 else 0,
            )
            out = pat.sub(
                lambda m, _t=term: f"{_t}'{m.group(1).lstrip(chr(39))}" if m.group(1) else _t,
                out,
            )
    return out


def apply_tech_fixes(text: str, custom_terms: list[dict[str, Any]] | None = None) -> str:
    out = text.strip()
    for pat, repl in VOICE_FIXES:
        out = pat.sub(repl, out)
    # Single source of truth: dictionary rules (default to DEFAULT_DICTIONARY_TERMS only when custom_terms is None)
    terms_to_apply = DEFAULT_DICTIONARY_TERMS if custom_terms is None else custom_terms
    if terms_to_apply:
        out = apply_dictionary_fixes(out, terms_to_apply)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def count_repetition_score(text: str) -> int:
    """Count repeated 3..6-word n-grams (consecutive or within a 32-word window) to detect Whisper loops."""
    tokens = re.findall(r"[\wçğıöşü]+", (text or "").lower())
    n_tok = len(tokens)
    if n_tok < 9:
        return 0
    score = 0
    for n in (3, 4, 5, 6):
        if n_tok < n * 2:
            continue
        last_seen: dict[tuple[str, ...], list[int]] = {}
        for i in range(n_tok - n + 1):
            gram = tuple(tokens[i : i + n])
            # Ignore trivial single-char/number-only grams
            if all(len(w) <= 1 for w in gram):
                continue
            prev_positions = last_seen.setdefault(gram, [])
            # Consecutive repeat (e.g. "bunu 1 khz bunu 1 khz")
            if prev_positions and (i - prev_positions[-1]) == n:
                score += 2
            # Repeated 3+ times within a 32-word window
            recent = [p for p in prev_positions if (i - p) <= 32]
            if len(recent) >= 2:
                score += 3
            prev_positions.append(i)
    return score


_NUM_RE = re.compile(r"(?:(?<!\w)[-−])?\d+(?:[.,]\d+)*")
_UNIT_RE = re.compile(
    r"(?:(?<=\d)|\b)(?:kHz|MHz|GHz|Hz|ms|ns|us|µs|fF|pF|nF|uF|µF|dBm|dBc|dB|mV|mA|uA|µA|nA|mW|kΩ|Ω|°C|ohm|cycle|[VAW%])(?=\b|[^\wçğıöşü]|$)",
    re.IGNORECASE,
)
_NEG_RE = re.compile(
    r"(?<!\w)(?:değil|yok|hayır|olmaz|olmayan|istemiyorum|"
    r"[a-zçğıöşü]{2,}(?:mıyor|miyor|muyor|müyor|madı|medi|maz|mez|may[ıi]n|mey[ıi]n|"
    r"mayaca[kğ]|meyece[kğ]|madan|meden|mas[ıi]n|mesin|mayan|meyen|mam[ıi]ş|memiş|mama|meme)[a-zçğıöşü]*|"
    r"[a-zçğıöşü]{2,}(?:ma|me))(?!\w)",
    re.IGNORECASE,
)


def validate_polished_text(
    original: str,
    polished: str,
    terms: list[str] | None = None,
) -> tuple[bool, str]:
    """Verify optional AI polish preserved ordered numbers, units, negations, technical terms, and length."""
    orig = (original or "").strip()
    pol = (polished or "").strip()
    if not pol:
        return False, "Boş yanıt döndü."

    orig_words = re.findall(r"[\wçğıöşü]+", orig)
    pol_words = re.findall(r"[\wçğıöşü]+", pol)
    if orig_words:
        ratio = len(pol_words) / len(orig_words)
        if ratio < 0.65 or ratio > 1.45:
            return False, "Metin uzunluğu aşırı değişti (özetleme veya ekleme algılandı)."

    # Exact ORDERED preservation of signed numbers (normalize − -> - and , -> .)
    orig_nums = [n.replace("−", "-").replace(",", ".") for n in _NUM_RE.findall(orig)]
    pol_nums = [n.replace("−", "-").replace(",", ".") for n in _NUM_RE.findall(pol)]
    if orig_nums != pol_nums:
        return False, "Sayısal değerler veya sırası değiştiği için düzeltme reddedildi."

    # Exact ORDERED preservation of engineering units (preserve m vs M case for mHz/MHz, mW/MW, mV/MV, mA/MA)
    def _norm_unit(u: str) -> str:
        if len(u) >= 2 and u[0] in ("m", "M") and u[1:].lower() in ("hz", "w", "v", "a", "s", "f", "ω"):
            return u[0] + u[1:].lower()
        return u.lower()

    orig_units = [_norm_unit(u) for u in _UNIT_RE.findall(orig)]
    pol_units = [_norm_unit(u) for u in _UNIT_RE.findall(pol)]
    if orig_units != pol_units:
        return False, "Ölçü birimleri veya sırası değiştiği için düzeltme reddedildi."

    # Negation count must not change
    orig_negs = len(_NEG_RE.findall(orig))
    pol_negs = len(_NEG_RE.findall(pol))
    if orig_negs != pol_negs:
        return False, "Olumsuzluk ifadesi değiştiği için düzeltme reddedildi."

    # Known dictionary technical terms present in original must not disappear (e.g. PLL -> FLL)
    if terms:
        for t in terms:
            ts = str(t or "").strip()
            if len(ts) < 2:
                continue
            pat = re.compile(rf"(?<!\w){re.escape(ts)}(?!\w)", re.IGNORECASE)
            if len(pat.findall(pol)) < len(pat.findall(orig)):
                return False, f"Teknik terim ({ts}) eksildiği için düzeltme reddedildi."

    return True, ""


def detect_repetition_loop(text: str) -> bool:
    """Return True when Whisper enters a noticeable phrase repetition loop."""
    return count_repetition_score(text) >= 4


def _is_technical_context_token(tok: str) -> bool:
    """Only accept real ASCII technical acronyms, hyphenated/alphanumeric IDs, or camelCase terms."""
    low = tok.lower()
    if low in _TURKISH_STOP_CAPS or len(tok) < 2 or not tok.isascii():
        return False
    if tok.isupper() and any(c.isalpha() for c in tok) and len(tok) <= 10:
        return True
    if any(c.isdigit() or c in "-_" for c in tok) and any(c.isalpha() for c in tok):
        return True
    if any(c.isupper() for c in tok[1:]) and any(c.islower() for c in tok):
        return True
    return False


def _merge_hotwords(base_hotwords: str, context_terms: str | None, max_total: int = 25) -> str:
    """Merge short technical acronyms/IDs from active thread into hotwords without exceeding ~25 terms."""
    base_list = [w.strip() for w in base_hotwords.split(",") if w.strip()]
    if not context_terms or not context_terms.strip():
        return ", ".join(base_list[:max_total])
    seen = {w.lower() for w in base_list}
    for tok in re.findall(r"[\w.\-+]+", context_terms):
        if len(base_list) >= max_total:
            break
        if len(tok) <= 20 and _is_technical_context_token(tok) and tok.lower() not in seen:
            seen.add(tok.lower())
            base_list.append(tok)
    return ", ".join(base_list[:max_total])


def _normalize_dictionary_terms(raw_terms: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_terms, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_terms:
        if not isinstance(item, dict):
            continue
        term = str(item.get("term") or "").strip()[:48]
        if not term or term.lower() in seen:
            continue
        seen.add(term.lower())
        raw_aliases = item.get("aliases") or []
        if isinstance(raw_aliases, str):
            raw_aliases = [x.strip() for x in raw_aliases.split(",") if x.strip()]
        aliases = [str(a).strip()[:48] for a in raw_aliases if str(a).strip()][:12]
        ctx = str(item.get("context") or "").strip()[:160]
        out.append({"term": term, "aliases": aliases, "context": ctx})
        if len(out) >= 60:
            break
    return out


class VoiceService:
    """Yerel, ücretsiz ve offline faster-whisper ses -> metin servisi (TR + EN teknik terimler, GPU/CPU otomatik)."""

    def __init__(
        self,
        model_size: str | None = None,
        prewarm: bool = True,
        data_dir: str | Path | None = None,
    ) -> None:
        self._data_dir = Path(data_dir) if data_dir else (Path(__file__).resolve().parent.parent.parent / "data")
        self._dict_path = self._data_dir / "voice_dictionary.json"
        self._dict_terms: list[dict[str, Any]] = [dict(t) for t in DEFAULT_DICTIONARY_TERMS]

        saved_model: str | None = None
        self._load_dictionary_from_disk()
        if self._dict_path.is_file():
            try:
                raw = json.loads(self._dict_path.read_text(encoding="utf-8", errors="ignore"))
                m = str(raw.get("model") or "").strip()
                if m in ALLOWED_WHISPER_MODELS:
                    saved_model = m
            except Exception:
                pass

        self.model_size = (
            model_size
            or os.environ.get("RELAY_WHISPER_MODEL")
            or saved_model
            or "large-v3-turbo"
        ).strip()
        self._target_model: str = self.model_size
        self._model: Any = None
        self._cpu_fallback_model: Any = None
        self._device: str = "cpu"
        self._compute_type: str = "int8"
        self._loading: bool = False
        self._load_error: str | None = None
        self._load_warning: str | None = None
        self._dict_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        if (
            prewarm
            and self.is_available()
            and not os.environ.get("RELAY_SKIP_VOICE_PREWARM")
            and "unittest" not in sys.modules
        ):
            threading.Thread(target=self._safe_prewarm, daemon=True).start()

    def _load_dictionary_from_disk(self) -> None:
        if not self._dict_path.is_file():
            return
        try:
            raw = json.loads(self._dict_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(raw, dict) and isinstance(raw.get("terms"), list):
                self._dict_terms = _normalize_dictionary_terms(raw["terms"])
        except Exception:
            pass

    def get_dictionary(self) -> dict[str, Any]:
        with self._dict_lock:
            terms_copy = [dict(t) for t in self._dict_terms]
            cur_model = self._target_model
        return {
            "model": cur_model,
            "available_models": list(ALLOWED_WHISPER_MODELS),
            "terms": terms_copy,
            "env_model_override": bool(os.environ.get("RELAY_WHISPER_MODEL")),
        }

    def save_dictionary(self, terms: Any, model: str | None = None) -> dict[str, Any]:
        if not isinstance(terms, list):
            raise ValueError("terms bir liste olmalıdır.")
        normalized = _normalize_dictionary_terms(terms)
        if model is not None:
            cand = str(model).strip()
            if cand not in ALLOWED_WHISPER_MODELS:
                raise ValueError(f"Desteklenmeyen model: {cand}")
        else:
            cand = None

        with self._dict_lock:
            target_model = cand if cand is not None else self._target_model
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = {"model": target_model, "terms": normalized}
            tmp = self._dict_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._dict_path)
            if cand is not None:
                self._target_model = cand
            self._dict_terms = normalized

        should_prewarm = False
        if cand is not None:
            with self._inference_lock:
                with self._dict_lock:
                    latest_target = self._target_model
                if latest_target != self.model_size:
                    self.model_size = latest_target
                    self._model = None
                    self._cpu_fallback_model = None
                    self._load_error = None
                    self._load_warning = None
                    gc.collect()
                    should_prewarm = True
        if (
            should_prewarm
            and self.is_available()
            and not os.environ.get("RELAY_SKIP_VOICE_PREWARM")
            and "unittest" not in sys.modules
        ):
            threading.Thread(target=self._safe_prewarm, daemon=True).start()
        return self.get_dictionary()

    def _base_hotwords(self) -> str:
        with self._dict_lock:
            return ", ".join(t["term"] for t in self._dict_terms[:25])

    def _safe_prewarm(self) -> None:
        try:
            with self._inference_lock:
                if self._model is None:
                    self._load_model_unlocked(force_cpu=False)
        except Exception as exc:
            self._load_error = str(exc)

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
            "loading": self._loading,
            "load_error": self._load_error,
            "load_warning": self._load_warning,
        }

    def _preferred_cuda_compute_types(self) -> tuple[str, ...]:
        if "turbo" in self.model_size.lower():
            return ("float16", "int8_float16")
        return ("int8_float16", "float16")

    def _load_cpu_fallback_unlocked(self) -> Any:
        if self._cpu_fallback_model is not None:
            return self._cpu_fallback_model
        from faster_whisper import WhisperModel  # type: ignore

        threads = max(2, min(12, os.cpu_count() or 4))
        self._cpu_fallback_model = WhisperModel(
            self.model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
        )
        return self._cpu_fallback_model

    def _load_model_unlocked(self, force_cpu: bool = False) -> Any:
        from faster_whisper import WhisperModel  # type: ignore

        self._loading = True
        self._load_error = None
        self._load_warning = None
        try:
            _register_nvidia_cuda_dlls()
            threads = max(2, min(12, os.cpu_count() or 4))

            use_cuda = False
            if not force_cpu:
                try:
                    import ctranslate2  # type: ignore

                    use_cuda = ctranslate2.get_cuda_device_count() > 0
                except Exception:
                    use_cuda = False

            cuda_errors: list[str] = []
            if use_cuda:
                for ctype in self._preferred_cuda_compute_types():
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
                    except Exception as exc:
                        cuda_errors.append(f"{ctype}: {exc}")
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
            if cuda_errors:
                self._load_warning = f"GPU başlatılamadı, CPU kullanılıyor ({cuda_errors[-1]})."
            return m
        except Exception as exc:
            self._load_error = str(exc)
            raise
        finally:
            self._loading = False

    def _get_model(self) -> Any:
        with self._inference_lock:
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
        hotwords: str | None = None,
        device_hint: str | None = None,
        temperatures: list[float] | None = None,
    ) -> tuple[list[str], Any]:
        dev = device_hint or self._device
        beam = 5 if dev == "cuda" else 3
        kwargs: dict[str, Any] = {
            "language": lang_arg,
            "beam_size": beam,
            "best_of": 3,
            "temperature": temperatures or [0.0, 0.2, 0.4],
            "condition_on_previous_text": False,
            "compression_ratio_threshold": 2.2,
            "no_speech_threshold": 0.6,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 1000, "speech_pad_ms": 400},
            "initial_prompt": prompt,
        }
        if hotwords:
            kwargs["hotwords"] = hotwords
        try:
            segments, info = model.transcribe(audio_np, **kwargs)
        except TypeError:
            kwargs.pop("hotwords", None)
            segments, info = model.transcribe(audio_np, **kwargs)
        parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return parts, info

    def _transcribe_sync(
        self,
        audio_bytes: bytes,
        suffix: str = ".webm",
        language: str | None = "tr",
        context_terms: str | None = None,
        use_hotwords: bool = True,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        if not self.is_available():
            raise RuntimeError("faster-whisper paketi kurulu değil.")
        if not audio_bytes:
            return {"text": "", "engine": "faster-whisper"}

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
                    "device": self._device,
                }

            lang_arg = language if language in ("tr", "en") else None
            with self._dict_lock:
                terms_snapshot = [dict(t) for t in self._dict_terms]
            if use_hotwords:
                base_hw = ", ".join(t["term"] for t in terms_snapshot[:25])
                hotwords = _merge_hotwords(base_hw, context_terms) if base_hw or context_terms else ""
            else:
                hotwords = ""

            warnings: list[str] = []
            retry_reason: str | None = None

            # Serialize inference with model loading/switching so two models never collide in 6 GB VRAM
            with self._inference_lock:
                if self._model is None:
                    self._load_model_unlocked(force_cpu=False)
                active_model = self._model
                used_device = self._device
                used_model_name = self.model_size
                if self._load_warning:
                    warnings.append(self._load_warning)

                try:
                    parts, info = self._run_transcribe(
                        active_model,
                        audio_np,
                        lang_arg,
                        TECH_PROMPT,
                        hotwords=hotwords or None,
                        device_hint=used_device,
                    )
                except RuntimeError as cuda_err:
                    if used_device == "cuda":
                        gc.collect()
                        active_model = self._load_cpu_fallback_unlocked()
                        used_device = "cpu"
                        warnings.append(
                            f"GPU geçici hata verdiği için bu kayıt CPU ile çözümlendi ({cuda_err})."
                        )
                        parts, info = self._run_transcribe(
                            active_model,
                            audio_np,
                            lang_arg,
                            TECH_PROMPT,
                            hotwords=hotwords or None,
                            device_hint="cpu",
                        )
                    else:
                        raise

                raw_text = " ".join(parts).strip()

                # Repetition / hallucination loop detector: if detected while hotwords was active,
                # retry once WITHOUT hotwords, but ONLY accept retry if it retains >= 50% of word count!
                if hotwords and detect_repetition_loop(raw_text):
                    orig_score = count_repetition_score(raw_text)
                    orig_words = len(re.findall(r"[\wçğıöşü]+", raw_text))
                    try:
                        retry_parts, retry_info = self._run_transcribe(
                            active_model,
                            audio_np,
                            lang_arg,
                            TECH_PROMPT,
                            hotwords=None,
                            device_hint=used_device,
                            temperatures=[0.2, 0.4, 0.6],
                        )
                        retry_raw = " ".join(retry_parts).strip()
                        retry_words = len(re.findall(r"[\wçğıöşü]+", retry_raw))
                        if (
                            retry_raw
                            and retry_words >= max(3, int(orig_words * 0.5))
                            and count_repetition_score(retry_raw) < orig_score
                        ):
                            raw_text = retry_raw
                            info = retry_info
                            retry_reason = "repetition_loop"
                    except Exception:
                        pass
                    if detect_repetition_loop(raw_text):
                        warnings.append("Uzun kayıtta tekrar algılandı; sonucu kontrol edin.")

            cleaned = apply_tech_fixes(raw_text, custom_terms=terms_snapshot)
            out: dict[str, Any] = {
                "text": cleaned,
                "language": getattr(info, "language", lang_arg or "auto"),
                "engine": f"faster-whisper ({used_model_name}, {used_device})",
                "model": used_model_name,
                "device": used_device,
            }
            if warnings:
                out["warning"] = " ".join(warnings)
            if retry_reason:
                out["retry_reason"] = retry_reason
            if include_raw:
                out["raw_text"] = raw_text
                out["repetition_score"] = count_repetition_score(raw_text)
            return out
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    def _transcribe_preview_pcm16_sync(
        self,
        pcm_bytes: bytes,
        language: str | None = "tr",
        context_terms: str | None = None,
    ) -> dict[str, Any]:
        """Lightweight GPU-only live preview on 16 kHz mono Int16 PCM; never blocks final transcription."""
        if not self.is_available() or not pcm_bytes or len(pcm_bytes) < 3200:
            return {"text": "", "skipped": True}
        # Non-blocking lock: if final transcription or model switch is running, drop this preview chunk!
        if not self._inference_lock.acquire(blocking=False):
            return {"text": "", "skipped": True}
        try:
            if self._model is None or self._device != "cuda":
                return {"text": "", "skipped": True}
            import numpy as np  # type: ignore

            usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
            if usable < 3200:
                return {"text": "", "skipped": True}
            audio_np = np.frombuffer(pcm_bytes[:usable], dtype=np.int16).astype(np.float32) / 32768.0
            # Cap preview window to last 15 seconds so GPU stays sub-250ms
            max_samples = 15 * 16000
            if len(audio_np) > max_samples:
                audio_np = audio_np[-max_samples:]

            lang_arg = language if language in ("tr", "en") else None
            with self._dict_lock:
                terms_snapshot = [dict(t) for t in self._dict_terms]
            base_hw = ", ".join(t["term"] for t in terms_snapshot[:25])
            hotwords = _merge_hotwords(base_hw, context_terms) if (base_hw or context_terms) else ""

            kwargs: dict[str, Any] = {
                "language": lang_arg,
                "beam_size": 1,
                "best_of": 1,
                "temperature": 0.0,
                "condition_on_previous_text": False,
                "compression_ratio_threshold": 2.2,
                "no_speech_threshold": 0.65,
                "vad_filter": True,
                "vad_parameters": {"min_silence_duration_ms": 800, "speech_pad_ms": 250},
                "initial_prompt": TECH_PROMPT,
            }
            if hotwords:
                kwargs["hotwords"] = hotwords
            try:
                segments, _info = self._model.transcribe(audio_np, **kwargs)
            except TypeError:
                kwargs.pop("hotwords", None)
                segments, _info = self._model.transcribe(audio_np, **kwargs)
            except Exception:
                return {"text": "", "skipped": True}

            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
            raw_text = " ".join(parts).strip()
            cleaned = apply_tech_fixes(raw_text, custom_terms=terms_snapshot) if raw_text else ""
            return {"text": cleaned, "skipped": False}
        finally:
            self._inference_lock.release()

    async def transcribe_preview_pcm16(
        self,
        pcm_bytes: bytes,
        language: str | None = "tr",
        context_terms: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._transcribe_preview_pcm16_sync, pcm_bytes, language, context_terms
        )

    async def transcribe(
        self,
        audio_bytes: bytes,
        suffix: str = ".webm",
        language: str | None = "tr",
        context_terms: str | None = None,
        use_hotwords: bool = True,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._transcribe_sync,
            audio_bytes,
            suffix,
            language,
            context_terms,
            use_hotwords,
            include_raw,
        )
