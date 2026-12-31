"""
Compact Audio+Video MP4 Preview Generator for Gemini (`agy.exe` `read_file`).

Transcodes large videos (e.g. 70 MB 1080p MP4) into a compact <10 MB H.264 + AAC MP4
(max 540px long edge, ~12 fps) using bundled PyAV — zero external ffmpeg binary needed.

CLI Usage:
    python server/scripts/make_video_preview.py <input_video> [output_mp4]
"""
from __future__ import annotations

import os
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any


def _even(val: int) -> int:
    v = max(2, int(val))
    return v if v % 2 == 0 else v - 1


def make_video_preview(
    src_path: str | Path,
    dst_path: str | Path | None = None,
    max_dim: int = 540,
    target_fps: int = 12,
    target_mb: float = 9.0,
) -> Path:
    """Create a compact H.264 + AAC preview MP4 suitable for Gemini `read_file`."""
    import av  # type: ignore

    src = Path(src_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Video bulunamadi: {src}")

    dst = Path(dst_path).resolve() if dst_path else src.with_name(f"{src.stem}_ai_preview.mp4")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.tmp.mp4")

    try:
        with av.open(str(src)) as in_c:
            v_in = next((s for s in in_c.streams if s.type == "video"), None)
            if v_in is None:
                raise ValueError("Video akisi bulunamadi.")
            a_in = next((s for s in in_c.streams if s.type == "audio"), None)

            src_w = int(v_in.codec_context.width or 640)
            src_h = int(v_in.codec_context.height or 360)
            long_edge = max(src_w, src_h)
            if long_edge > max_dim:
                scale = max_dim / float(long_edge)
                out_w = _even(round(src_w * scale))
                out_h = _even(round(src_h * scale))
            else:
                out_w = _even(src_w)
                out_h = _even(src_h)

            dur_sec = 0.0
            if in_c.duration:
                dur_sec = float(in_c.duration) / float(av.time_base)
            elif v_in.duration and v_in.time_base:
                dur_sec = float(v_in.duration * v_in.time_base)
            if dur_sec <= 0.1:
                dur_sec = 60.0

            src_fps = float(v_in.average_rate or v_in.guessed_rate or target_fps)
            out_fps = max(1, min(int(round(src_fps)), int(target_fps)))

            audio_bps = 64_000 if a_in is not None else 0
            budget_bps = int((target_mb * 8.0 * 1024 * 1024) / dur_sec) - audio_bps
            video_bps = max(160_000, min(900_000, budget_bps))

            with av.open(str(tmp), mode="w", format="mp4", options={"movflags": "faststart"}) as out_c:
                v_out = out_c.add_stream("libx264", rate=Fraction(out_fps, 1))
                v_out.width = out_w
                v_out.height = out_h
                v_out.pix_fmt = "yuv420p"
                v_out.bit_rate = video_bps
                v_out.options = {"preset": "veryfast", "crf": "28"}

                a_out: Any = None
                resampler: Any = None
                if a_in is not None:
                    a_out = out_c.add_stream("aac", rate=24000)
                    a_out.bit_rate = audio_bps
                    resampler = av.AudioResampler(format="fltp", layout="mono", rate=24000)

                min_step = 1.0 / float(out_fps)
                next_t = 0.0
                v_idx = 0
                last_pts = -1
                t0: float | None = None

                demux_streams = [s for s in (v_in, a_in) if s is not None]
                for packet in in_c.demux(*demux_streams):
                    if packet.dts is None:
                        continue
                    if packet.stream.type == "video":
                        for frame in packet.decode():
                            raw_t = float(frame.time) if frame.time is not None else (v_idx * min_step)
                            if t0 is None:
                                t0 = raw_t
                            t = max(0.0, raw_t - t0)
                            if t + 1e-4 < next_t:
                                continue
                            next_t = t + min_step
                            vf = frame.reformat(width=out_w, height=out_h, format="yuv420p")
                            # Derive exact PTS from source timestamp relative to t0 so A/V stays synced
                            pts = int(round(t * out_fps))
                            if pts <= last_pts:
                                pts = last_pts + 1
                            last_pts = pts
                            vf.pts = pts
                            vf.time_base = Fraction(1, out_fps)
                            v_idx += 1
                            for out_pkt in v_out.encode(vf):
                                out_c.mux(out_pkt)
                    elif packet.stream.type == "audio" and a_out is not None and resampler is not None:
                        for aframe in packet.decode():
                            resampled = resampler.resample(aframe)
                            if not isinstance(resampled, list):
                                resampled = [resampled]
                            for rf in resampled:
                                if rf is not None:
                                    rf.pts = None
                                    for out_pkt in a_out.encode(rf):
                                        out_c.mux(out_pkt)

                # Flush video & audio encoders
                for out_pkt in v_out.encode(None):
                    out_c.mux(out_pkt)
                if a_out is not None and resampler is not None:
                    flushed = resampler.resample(None)
                    if flushed:
                        if not isinstance(flushed, list):
                            flushed = [flushed]
                        for rf in flushed:
                            if rf is not None:
                                rf.pts = None
                                for out_pkt in a_out.encode(rf):
                                    out_c.mux(out_pkt)
                    for out_pkt in a_out.encode(None):
                        out_c.mux(out_pkt)

        os.replace(tmp, dst)
        # Enforce target_mb size cap: if first pass exceeded budget, retry once with tighter settings
        max_bytes = int(target_mb * 1024 * 1024)
        if dst.stat().st_size > max_bytes and (max_dim > 360 or target_fps > 6):
            return make_video_preview(
                src,
                dst,
                max_dim=min(max_dim, 360),
                target_fps=min(target_fps, 6),
                target_mb=max(4.0, target_mb * 0.7),
            )
        return dst
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Kullanim: python make_video_preview.py <giris_video> [cikis_mp4]", file=sys.stderr)
        sys.exit(2)
    src_arg = sys.argv[1]
    dst_arg = sys.argv[2] if len(sys.argv) > 2 else None
    out_p = make_video_preview(src_arg, dst_arg)
    size_mb = out_p.stat().st_size / (1024 * 1024)
    print(f"PREVIEW_OK: {out_p} ({size_mb:.2f} MB)")
