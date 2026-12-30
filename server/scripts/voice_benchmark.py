"""
Offline Whisper Dictation Benchmark & A/B Comparison Tool for Relay.

Usage:
  0. IMPORTANT: Stop the live Relay server before running this benchmark so `large-v3`
     does not compete for 6 GB laptop VRAM and fall back to CPU!
  1. Put audio clips (`.webm`, `.wav`, `.mp3`, `.ogg`, `.m4a`) and matching ground-truth
     `.txt` files (same stem, e.g. `clip01.webm` + `clip01.txt`) inside:
       `data/voice_bench/`  (git-ignored for privacy)
  2. Run:
       python server/scripts/voice_benchmark.py
  3. Compares `large-v3-turbo` and `large-v3` with `hotwords=True` and `hotwords=False`
     using Relay's exact `VoiceService` code path, excluding warmup runs and flagging CPU fallbacks.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.services.voice_service import VoiceService

AUDIO_EXTS = {".webm", ".wav", ".mp3", ".ogg", ".m4a", ".flac"}


def _norm_words(text: str) -> list[str]:
    return re.findall(r"[\wçğıöşü]+", (text or "").lower())


def compute_wer(reference: str, hypothesis: str) -> float:
    """Standard Levenshtein Word Error Rate (0.0 = perfect, lower is better)."""
    ref = _norm_words(reference)
    hyp = _norm_words(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    dp = list(range(len(hyp) + 1))
    for i, r_tok in enumerate(ref, 1):
        prev = dp[0]
        dp[0] = i
        for j, h_tok in enumerate(hyp, 1):
            cur = dp[j]
            cost = 0 if r_tok == h_tok else 1
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
            prev = cur
    return round(dp[-1] / len(ref), 4)


def compute_term_accuracy(reference: str, hypothesis: str, terms: list[str]) -> tuple[int, int]:
    """Return (matched_terms, expected_terms) for technical terms present in reference."""
    ref_low = (reference or "").lower()
    hyp_low = (hypothesis or "").lower()
    expected = 0
    matched = 0
    for term in terms:
        t = term.strip().lower()
        if not t:
            continue
        pat = re.compile(rf"(?<!\w){re.escape(t)}(?!\w)", re.IGNORECASE)
        ref_hits = len(pat.findall(ref_low))
        if ref_hits > 0:
            expected += ref_hits
            hyp_hits = len(pat.findall(hyp_low))
            matched += min(ref_hits, hyp_hits)
    return matched, expected


def discover_clips(bench_dir: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    if not bench_dir.is_dir():
        return pairs
    for p in sorted(bench_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
            txt = p.with_suffix(".txt")
            if txt.is_file():
                pairs.append((p, txt))
    return pairs


def run_benchmark(
    bench_dir: Path | None = None,
    models: tuple[str, ...] = ("large-v3-turbo", "large-v3"),
) -> dict[str, Any]:
    bdir = bench_dir or (ROOT / "data" / "voice_bench")
    bdir.mkdir(parents=True, exist_ok=True)
    clips = discover_clips(bdir)
    if not clips:
        print(f"Test kaydi bulunamadi: {bdir}")
        print("Kullanim: Ses (.webm/.wav) + ayni adda dogru metin (.txt) dosyalarini bu klasore koyun.")
        return {"clips": 0, "configs": []}

    summary_rows: list[dict[str, Any]] = []
    for model_name in models:
        vs = VoiceService(model_size=model_name, prewarm=False, data_dir=ROOT / "data")
        dict_terms = [t["term"] for t in vs.get_dictionary()["terms"]]

        # Warmup (excluded from timing)
        first_audio = clips[0][0].read_bytes()
        _ = vs._transcribe_sync(
            first_audio,
            suffix=clips[0][0].suffix,
            language="tr",
            use_hotwords=True,
            include_raw=True,
        )

        for use_hw in (True, False):
            wer_raw_sum = 0.0
            wer_clean_sum = 0.0
            term_ok = 0
            term_tot = 0
            rep_sum = 0
            retry_cnt = 0
            gpu_elapsed_sum = 0.0
            gpu_clips = 0
            cpu_fallbacks = 0
            clip_results: list[dict[str, Any]] = []

            for audio_p, txt_p in clips:
                ref = txt_p.read_text(encoding="utf-8", errors="ignore").strip()
                t0 = time.perf_counter()
                res = vs._transcribe_sync(
                    audio_p.read_bytes(),
                    suffix=audio_p.suffix,
                    language="tr",
                    use_hotwords=use_hw,
                    include_raw=True,
                )
                dt = round(time.perf_counter() - t0, 3)
                raw_txt = res.get("raw_text", res.get("text", ""))
                clean_txt = res.get("text", "")
                w_raw = compute_wer(ref, raw_txt)
                w_clean = compute_wer(ref, clean_txt)
                m_ok, m_tot = compute_term_accuracy(ref, clean_txt, dict_terms)
                dev = res.get("device") or "unknown"
                if dev != "cuda":
                    cpu_fallbacks += 1
                else:
                    gpu_elapsed_sum += dt
                    gpu_clips += 1

                wer_raw_sum += w_raw
                wer_clean_sum += w_clean
                term_ok += m_ok
                term_tot += m_tot
                rep_sum += int(res.get("repetition_score") or 0)
                if res.get("retry_reason"):
                    retry_cnt += 1
                clip_results.append(
                    {
                        "clip": audio_p.name,
                        "device": dev,
                        "elapsed_sec": dt,
                        "wer_raw": w_raw,
                        "wer_clean": w_clean,
                        "term_matched": m_ok,
                        "term_expected": m_tot,
                        "repetition_score": int(res.get("repetition_score") or 0),
                        "retry_reason": res.get("retry_reason"),
                        "raw_text": raw_txt,
                        "clean_text": clean_txt,
                    }
                )

            n = len(clips)
            row = {
                "model": model_name,
                "hotwords": use_hw,
                "clips": n,
                "avg_wer_raw": round(wer_raw_sum / n, 4),
                "avg_wer_clean": round(wer_clean_sum / n, 4),
                "term_accuracy": round(term_ok / term_tot, 4) if term_tot else None,
                "total_rep_score": rep_sum,
                "retries": retry_cnt,
                "avg_sec": round(gpu_elapsed_sum / gpu_clips, 3) if gpu_clips else None,
                "cpu_fallbacks": cpu_fallbacks,
                "details": clip_results,
            }
            summary_rows.append(row)
            # Save incrementally after every configuration so partial results survive crashes/OOM
            out_path = bdir / "results.json"
            out_path.write_text(
                json.dumps({"clips": len(clips), "configs": summary_rows}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    report = {"clips": len(clips), "configs": summary_rows}
    out_path = bdir / "results.json"

    print("\n| Model | Hotwords | WER (Ham) | WER (Temiz) | Terim Dogr. | Tekrar | Retry | Ort. GPU Sure | CPU Fallback |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in summary_rows:
        ta = f"%{round(r['term_accuracy'] * 100, 1)}" if r["term_accuracy"] is not None else "—"
        sec_str = f"{r['avg_sec']}s" if r["avg_sec"] is not None else "CPU"
        print(
            f"| {r['model']} | {'acik' if r['hotwords'] else 'kapali'} | "
            f"{r['avg_wer_raw']} | {r['avg_wer_clean']} | {ta} | "
            f"{r['total_rep_score']} | {r['retries']} | {sec_str} | {r['cpu_fallbacks']} |"
        )
    print(f"\nRapor kaydedildi: {out_path}")
    return report


if __name__ == "__main__":
    run_benchmark()
