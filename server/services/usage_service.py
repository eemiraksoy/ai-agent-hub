from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Built-in API-equivalent pricing (USD per 1M tokens) so cost analytics work 100% offline.
# Values match official public API pricing / LiteLLM model_prices_and_context_window.json.
BUILTIN_MODEL_RATES_PER_M: dict[str, dict[str, float]] = {
    # OpenAI / Codex
    "gpt-6.3-astra": {"input": 8.00, "cached_input": 0.40, "cache_write": 10.00, "output": 40.00},
    "gpt-6.2-sol": {"input": 2.00, "cached_input": 0.10, "cache_write": 2.50, "output": 10.00},
    "gpt-5.4": {"input": 2.50, "cached_input": 0.25, "cache_write": 2.50, "output": 15.00},
    "gpt-5.3-codex": {"input": 1.75, "cached_input": 0.175, "cache_write": 1.75, "output": 14.00},
    "gpt-5.2-codex": {"input": 1.75, "cached_input": 0.175, "cache_write": 1.75, "output": 14.00},
    "gpt-5.1-codex": {"input": 1.25, "cached_input": 0.125, "cache_write": 1.25, "output": 10.00},
    "gpt-5.1-codex-mini": {"input": 0.25, "cached_input": 0.025, "cache_write": 0.25, "output": 2.00},
    "gpt-5-codex": {"input": 1.25, "cached_input": 0.125, "cache_write": 1.25, "output": 10.00},
    "gpt-5": {"input": 1.25, "cached_input": 0.125, "cache_write": 1.25, "output": 10.00},
    "gpt-5-mini": {"input": 0.25, "cached_input": 0.025, "cache_write": 0.25, "output": 2.00},
    "gpt-4.1": {"input": 2.00, "cached_input": 0.50, "cache_write": 2.00, "output": 8.00},
    "gpt-4o": {"input": 2.50, "cached_input": 1.25, "cache_write": 2.50, "output": 10.00},
    "o3": {"input": 2.00, "cached_input": 0.50, "cache_write": 2.00, "output": 8.00},
    "o4-mini": {"input": 1.10, "cached_input": 0.275, "cache_write": 1.10, "output": 4.40},
    # Claude
    "claude-opus-5-6": {"input": 5.00, "cached_input": 0.25, "cache_write": 6.25, "output": 25.00},
    "claude-sonnet-5-6": {"input": 3.00, "cached_input": 0.15, "cache_write": 3.75, "output": 15.00},
    "claude-fable-5-2": {"input": 10.00, "cached_input": 0.50, "cache_write": 12.50, "output": 50.00},
    "claude-opus-5-5": {"input": 4.00, "cached_input": 0.20, "cache_write": 5.00, "output": 20.00},
    "claude-sonnet-5-5": {"input": 2.00, "cached_input": 0.10, "cache_write": 2.50, "output": 10.00},
    "claude-haiku-5-5": {"input": 1.00, "cached_input": 0.05, "cache_write": 1.25, "output": 5.00},
    "claude-opus-4-6": {"input": 5.00, "cached_input": 0.50, "cache_write": 6.25, "output": 25.00},
    "claude-sonnet-4-6": {"input": 3.00, "cached_input": 0.30, "cache_write": 3.75, "output": 15.00},
    "claude-opus-4-5": {"input": 5.00, "cached_input": 0.50, "cache_write": 6.25, "output": 25.00},
    "claude-sonnet-4-5": {"input": 3.00, "cached_input": 0.30, "cache_write": 3.75, "output": 15.00},
    "claude-sonnet-4": {"input": 3.00, "cached_input": 0.30, "cache_write": 3.75, "output": 15.00},
    "claude-haiku-4-5": {"input": 1.00, "cached_input": 0.10, "cache_write": 1.25, "output": 5.00},
    # Gemini
    "gemini-4-carbon": {"input": 4.00, "cached_input": 0.20, "cache_write": 4.00, "output": 20.00},
    "gemini-4-neon": {"input": 3.00, "cached_input": 0.15, "cache_write": 3.00, "output": 15.00},
    "gemini-4-hydrogen": {"input": 1.50, "cached_input": 0.075, "cache_write": 1.50, "output": 7.50},
    "gemini-3.1-pro": {"input": 2.00, "cached_input": 0.20, "cache_write": 2.00, "output": 12.00},
    "gemini-3-pro": {"input": 2.00, "cached_input": 0.20, "cache_write": 2.00, "output": 12.00},
    "gemini-3-flash": {"input": 0.50, "cached_input": 0.05, "cache_write": 0.50, "output": 3.00},
    "gemini-2.5-pro": {"input": 1.25, "cached_input": 0.125, "cache_write": 1.25, "output": 10.00},
    "gemini-2.5-flash": {"input": 0.30, "cached_input": 0.03, "cache_write": 0.30, "output": 2.50},
}

LITELLM_RATES_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)

_EFFORT_SUFFIX_RE = re.compile(
    r"(?:-tiered)?-(?:low|medium|high|xhigh|max|minimal|ultra|thinking|preview|latest)$",
    re.IGNORECASE,
)
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")


def _normalize_model_key(model: str) -> str:
    m = (model or "").strip().lower()
    if "/" in m:
        m = m.split("/")[-1]
    # Strip trailing date or thinking/tier suffixes repeatedly
    for _ in range(3):
        prev = m
        m = _DATE_SUFFIX_RE.sub("", m)
        m = _EFFORT_SUFFIX_RE.sub("", m)
        if m == prev:
            break
    return m


def _iso_to_epoch_ms(ts: Any) -> int:
    if isinstance(ts, (int, float)):
        v = int(ts)
        return v if v > 10_000_000_000 else v * 1000
    if not isinstance(ts, str) or not ts.strip():
        return 0
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return int(datetime.fromisoformat(s).timestamp() * 1000)
    except Exception:
        return 0


# ------------------------------------------------------------------
# Pure-Python Protobuf Wire Reader (for Antigravity SQLite blobs)
# ------------------------------------------------------------------
def _decode_varint(buf: bytes, idx: int) -> tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while idx < n:
        b = buf[idx]
        idx += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, idx
        shift += 7
        if shift > 70:
            break
    return val, idx


def _iter_pb_fields(buf: bytes):
    idx = 0
    n = len(buf)
    while idx < n:
        try:
            tag, idx = _decode_varint(buf, idx)
        except Exception:
            break
        fn = tag >> 3
        wt = tag & 7
        if fn <= 0:
            break
        if wt == 0:
            val, idx = _decode_varint(buf, idx)
            yield fn, 0, val
        elif wt == 1:
            if idx + 8 > n:
                break
            yield fn, 1, buf[idx : idx + 8]
            idx += 8
        elif wt == 2:
            ln, idx = _decode_varint(buf, idx)
            if ln < 0 or idx + ln > n:
                break
            yield fn, 2, buf[idx : idx + ln]
            idx += ln
        elif wt == 5:
            if idx + 4 > n:
                break
            yield fn, 5, buf[idx : idx + 4]
            idx += 4
        else:
            break


def _parse_agy_usage_msg(raw: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {
        "uncached_input": 0,
        "cached_input": 0,
        "cache_write": 0,
        "output": 0,
        "reasoning": 0,
        "resp_id": "",
    }
    for fn, wt, val in _iter_pb_fields(raw):
        if wt == 0:
            if fn == 2:
                out["uncached_input"] = int(val)
            elif fn == 3:
                out["output"] = int(val)
            elif fn == 4:
                out["cache_write"] = int(val)
            elif fn == 5:
                out["cached_input"] = int(val)
            elif fn == 9:
                out["reasoning"] = int(val)
        elif wt == 2 and fn in (7, 11, 12) and not out["resp_id"]:
            try:
                s = val.decode("utf-8", errors="ignore").strip()
                if s and len(s) < 120:
                    out["resp_id"] = s
            except Exception:
                pass
    return out


def _parse_agy_step_timestamp_and_id(raw: bytes) -> tuple[int, str]:
    """Extracts (epoch_ms, response_id) from Antigravity `steps.metadata` blob."""
    ts_sec = 0
    resp_id = ""
    for fn, wt, val in _iter_pb_fields(raw):
        if wt != 2:
            continue
        if fn in (7, 8, 6, 1) and not ts_sec:
            for sfn, swt, sval in _iter_pb_fields(val):
                if sfn == 1 and swt == 0 and 1_500_000_000 < int(sval) < 2_500_000_000:
                    ts_sec = int(sval)
                    break
        elif fn == 9 and not resp_id:
            u = _parse_agy_usage_msg(val)
            if u["resp_id"]:
                resp_id = u["resp_id"]
    return (ts_sec * 1000 if ts_sec else 0), resp_id


def _provider_from_model(model: str, fallback: str) -> str:
    ml = (model or "").lower()
    if "claude" in ml or "anthropic" in ml:
        return "claude"
    if "gemini" in ml or "gemma" in ml:
        return "gemini"
    if any(k in ml for k in ("gpt-", "codex", "o1", "o3", "o4")):
        return "codex"
    return fallback


# ------------------------------------------------------------------
# Main Service
# ------------------------------------------------------------------
class UsageAnalyticsService:
    """
    T3 Code tarzı yerel CLI kullanım & API-eşdeğer maliyet analiz servisi.
    Codex (`~/.codex/sessions`), Claude Code (`~/.claude/projects`) ve
    Antigravity (`~/.gemini/antigravity/conversations`) yerel kayıtlarını
    salt-okunur ve artımlı önbellekle tarar — sıfır API çağrısı, sıfır ek token.
    """

    CACHE_VERSION = 1

    def __init__(
        self,
        data_dir: Path,
        *,
        codex_sessions_dir: Path | None = None,
        claude_projects_dir: Path | None = None,
        agy_conversations_dir: Path | None = None,
        retention_days: int = 92,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_path = self.data_dir / "usage_scan_cache.json"
        self.rates_path = self.data_dir / "usage_model_rates.json"
        self.retention_days = max(7, int(retention_days))

        home = Path.home()
        codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex"))
        claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (home / ".claude"))
        agy_home = Path(os.environ.get("ANTIGRAVITY_DATA_DIR") or (home / ".gemini" / "antigravity"))

        self.codex_sessions_dir = codex_sessions_dir if codex_sessions_dir is not None else (codex_home / "sessions")
        self.claude_projects_dir = claude_projects_dir if claude_projects_dir is not None else (claude_home / "projects")
        self.agy_conversations_dir = (
            agy_conversations_dir if agy_conversations_dir is not None else (agy_home / "conversations")
        )

        self._external_rates: dict[str, dict[str, float]] = {}
        self._rates_loaded = False
        self._rates_updated_at: int | None = None

    # ------------------------------------------------------------------
    # Rates lookup (Built-in + optional cached LiteLLM rates)
    # ------------------------------------------------------------------
    def _ensure_external_rates(self) -> None:
        if self._rates_loaded:
            return
        self._rates_loaded = True
        if not self.rates_path.is_file():
            return
        try:
            raw = json.loads(self.rates_path.read_text(encoding="utf-8", errors="ignore"))
            self._rates_updated_at = raw.get("fetched_at_ms")
            doc = raw.get("rates") or {}
            if isinstance(doc, dict):
                self._external_rates = doc
        except Exception:
            self._external_rates = {}

    def refresh_external_rates(self, timeout: float = 12.0) -> dict[str, Any]:
        """LiteLLM açık kaynak fiyat tablosunu indirip yerel önbelleğe kaydeder."""
        req = urllib.request.Request(
            LITELLM_RATES_URL,
            headers={"User-Agent": "Relay-UsageAnalytics/1.6.3"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            doc = json.loads(resp.read().decode("utf-8", errors="ignore"))
        compact: dict[str, dict[str, float]] = {}
        if isinstance(doc, dict):
            for key, entry in doc.items():
                if not isinstance(entry, dict):
                    continue
                inp = entry.get("input_cost_per_token")
                out = entry.get("output_cost_per_token")
                if not isinstance(inp, (int, float)) or not isinstance(out, (int, float)):
                    continue
                if inp <= 0 and out <= 0:
                    continue
                # Prefer canonical unprefixed or primary provider keys
                norm = key.lower()
                if "/" in norm:
                    prefix, base = norm.split("/", 1)
                    if prefix not in ("openai", "anthropic", "gemini", "vertex_ai"):
                        continue
                    norm = base
                if norm in compact:
                    continue
                cr = entry.get("cache_read_input_token_cost")
                cw = entry.get("cache_creation_input_token_cost")
                compact[norm] = {
                    "input": round(float(inp) * 1_000_000, 6),
                    "cached_input": round(float(cr) * 1_000_000, 6) if isinstance(cr, (int, float)) else round(float(inp) * 100_000, 6),
                    "cache_write": round(float(cw) * 1_000_000, 6) if isinstance(cw, (int, float)) else round(float(inp) * 1_000_000, 6),
                    "output": round(float(out) * 1_000_000, 6),
                }
        now_ms = int(time.time() * 1000)
        payload = {"fetched_at_ms": now_ms, "count": len(compact), "rates": compact}
        self.rates_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self._external_rates = compact
        self._rates_updated_at = now_ms
        self._rates_loaded = True
        return {"ok": True, "count": len(compact), "fetched_at_ms": now_ms}

    def resolve_model_rate(self, model: str) -> tuple[dict[str, float] | None, str]:
        self._ensure_external_rates()
        raw = (model or "").strip().lower()
        norm = _normalize_model_key(raw)
        candidates = [raw, norm]
        if "/" in raw:
            candidates.append(raw.split("/")[-1])

        for c in candidates:
            if c in BUILTIN_MODEL_RATES_PER_M:
                return BUILTIN_MODEL_RATES_PER_M[c], "builtin"
        for c in candidates:
            if c in self._external_rates:
                return self._external_rates[c], "litellm"

        # Prefix fallback (e.g. "claude-sonnet-4-6-20260201" -> "claude-sonnet-4-6")
        for key, rate in BUILTIN_MODEL_RATES_PER_M.items():
            if norm.startswith(key) or key.startswith(norm) and len(norm) >= 6:
                return rate, "builtin"
        for key, rate in self._external_rates.items():
            if norm and (norm.startswith(key) and len(key) >= 6):
                return rate, "litellm"
        return None, "unpriced"

    def compute_record_cost(self, rec: dict[str, Any]) -> tuple[float, float, str]:
        """Returns (cost_usd, cache_savings_usd, rate_source)."""
        rate, src = self.resolve_model_rate(rec.get("model") or "")
        if not rate:
            return 0.0, 0.0, "unpriced"
        uncached = max(0, int(rec.get("uncached_input") or 0))
        cached = max(0, int(rec.get("cached_input") or 0))
        cache_write = max(0, int(rec.get("cache_write") or 0))
        output = max(0, int(rec.get("output") or 0))

        in_rate = float(rate["input"]) / 1_000_000.0
        cr_rate = float(rate.get("cached_input", rate["input"] * 0.1)) / 1_000_000.0
        cw_rate = float(rate.get("cache_write", rate["input"])) / 1_000_000.0
        out_rate = float(rate["output"]) / 1_000_000.0

        cost = (uncached * in_rate) + (cached * cr_rate) + (cache_write * cw_rate) + (output * out_rate)
        savings = max(0.0, cached * (in_rate - cr_rate))
        return cost, savings, src

    # ------------------------------------------------------------------
    # Parsers for each local CLI telemetry source
    # ------------------------------------------------------------------
    def _parse_codex_jsonl(self, path: Path) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        session_id = path.stem
        current_model = ""
        prev_total = {"in": 0, "cached": 0, "cw": 0, "out": 0, "reason": 0}
        fallback_ms = int(path.stat().st_mtime * 1000)

        try:
            with path.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    ev_type = obj.get("type")
                    pl = obj.get("payload") or {}
                    if not isinstance(pl, dict):
                        continue

                    if ev_type == "session_meta":
                        sid = pl.get("session_id") or pl.get("id")
                        if sid:
                            session_id = str(sid)
                        if pl.get("model"):
                            current_model = str(pl["model"])
                    elif ev_type == "turn_context":
                        if pl.get("model"):
                            current_model = str(pl["model"])
                    elif ev_type == "event_msg" and pl.get("type") == "token_count":
                        info = pl.get("info") or {}
                        if not isinstance(info, dict):
                            continue
                        tot = info.get("total_token_usage") or {}
                        last = info.get("last_token_usage") or {}
                        if isinstance(tot, dict) and tot:
                            cur_in = int(tot.get("input_tokens") or 0)
                            cur_cached = int(tot.get("cached_input_tokens") or 0)
                            cur_cw = int(tot.get("cache_write_input_tokens") or 0)
                            cur_out = int(tot.get("output_tokens") or 0)
                            cur_reason = int(tot.get("reasoning_output_tokens") or 0)

                            d_in = cur_in - prev_total["in"]
                            d_cached = cur_cached - prev_total["cached"]
                            d_cw = cur_cw - prev_total["cw"]
                            d_out = cur_out - prev_total["out"]
                            d_reason = cur_reason - prev_total["reason"]

                            if d_in == 0 and d_cached == 0 and d_cw == 0 and d_out == 0:
                                continue  # duplicate token_count snapshot
                            if d_in < 0 or d_out < 0:
                                # Session counter reset — fall back to last_token_usage
                                d_in = int(last.get("input_tokens") or 0)
                                d_cached = int(last.get("cached_input_tokens") or 0)
                                d_cw = int(last.get("cache_write_input_tokens") or 0)
                                d_out = int(last.get("output_tokens") or 0)
                                d_reason = int(last.get("reasoning_output_tokens") or 0)

                            prev_total = {
                                "in": cur_in,
                                "cached": cur_cached,
                                "cw": cur_cw,
                                "out": cur_out,
                                "reason": cur_reason,
                            }
                        elif isinstance(last, dict) and last:
                            d_in = int(last.get("input_tokens") or 0)
                            d_cached = int(last.get("cached_input_tokens") or 0)
                            d_cw = int(last.get("cache_write_input_tokens") or 0)
                            d_out = int(last.get("output_tokens") or 0)
                            d_reason = int(last.get("reasoning_output_tokens") or 0)
                        else:
                            continue

                        uncached = max(0, d_in - d_cached - d_cw)
                        if uncached == 0 and d_cached == 0 and d_cw == 0 and d_out == 0:
                            continue
                        ts_ms = _iso_to_epoch_ms(obj.get("timestamp")) or fallback_ms
                        model = current_model or "codex-unknown"
                        records.append(
                            {
                                "ts": ts_ms,
                                "provider": _provider_from_model(model, "codex"),
                                "source": "codex",
                                "model": model,
                                "session_id": f"codex:{session_id}",
                                "uncached_input": uncached,
                                "cached_input": max(0, d_cached),
                                "cache_write": max(0, d_cw),
                                "output": max(0, d_out),
                                "reasoning": max(0, d_reason),
                            }
                        )
        except Exception:
            return []
        return records

    def _parse_claude_jsonl(self, path: Path) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        session_id = path.stem
        seen_ids: set[str] = set()
        fallback_ms = int(path.stat().st_mtime * 1000)

        try:
            with path.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if '"usage"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    model = str(msg.get("model") or "").strip()
                    if not model or model == "<synthetic>":
                        continue
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue

                    dedup_key = str(msg.get("id") or obj.get("requestId") or "")
                    if dedup_key:
                        if dedup_key in seen_ids:
                            continue
                        seen_ids.add(dedup_key)

                    uncached = max(0, int(usage.get("input_tokens") or 0))
                    cached = max(0, int(usage.get("cache_read_input_tokens") or 0))
                    cache_write = max(0, int(usage.get("cache_creation_input_tokens") or 0))
                    output = max(0, int(usage.get("output_tokens") or 0))
                    if uncached == 0 and cached == 0 and cache_write == 0 and output == 0:
                        continue

                    ts_ms = _iso_to_epoch_ms(obj.get("timestamp")) or fallback_ms
                    records.append(
                        {
                            "ts": ts_ms,
                            "provider": _provider_from_model(model, "claude"),
                            "source": "claude_cli",
                            "model": model,
                            "session_id": f"claude:{session_id}",
                            "dedup_id": f"claude:{dedup_key}" if dedup_key else "",
                            "uncached_input": uncached,
                            "cached_input": cached,
                            "cache_write": cache_write,
                            "output": output,
                            "reasoning": 0,
                        }
                    )
        except Exception:
            return []
        return records

    def _parse_antigravity_db(self, path: Path) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        session_id = path.stem
        fallback_ms = int(path.stat().st_mtime * 1000)
        conn: sqlite3.Connection | None = None
        try:
            uri = f"file:{path.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "gen_metadata" not in tables:
                return []

            # Build response_id -> timestamp map from `steps.metadata`
            resp_ts: dict[str, int] = {}
            first_step_ts = 0
            if "steps" in tables:
                for (meta_blob,) in conn.execute("SELECT metadata FROM steps WHERE metadata IS NOT NULL"):
                    if not isinstance(meta_blob, (bytes, bytearray)):
                        continue
                    ts_ms, rid = _parse_agy_step_timestamp_and_id(bytes(meta_blob))
                    if ts_ms and not first_step_ts:
                        first_step_ts = ts_ms
                    if rid and ts_ms and rid not in resp_ts:
                        resp_ts[rid] = ts_ms

            seen_resp_ids: set[str] = set()
            for (data_blob,) in conn.execute("SELECT data FROM gen_metadata WHERE data IS NOT NULL"):
                if not isinstance(data_blob, (bytes, bytearray)):
                    continue
                gen_msg = None
                for fn, wt, val in _iter_pb_fields(bytes(data_blob)):
                    if fn == 1 and wt == 2:
                        gen_msg = val
                        break
                if not gen_msg:
                    continue

                model = ""
                usage_raw = None
                for fn, wt, val in _iter_pb_fields(gen_msg):
                    if fn == 19 and wt == 2 and not model:
                        try:
                            model = val.decode("utf-8", errors="ignore").strip()
                        except Exception:
                            pass
                    elif fn == 4 and wt == 2 and usage_raw is None:
                        usage_raw = val

                if not usage_raw:
                    continue
                u = _parse_agy_usage_msg(usage_raw)
                rid = u["resp_id"]
                if rid:
                    if rid in seen_resp_ids:
                        continue
                    seen_resp_ids.add(rid)

                if (
                    u["uncached_input"] == 0
                    and u["cached_input"] == 0
                    and u["cache_write"] == 0
                    and u["output"] == 0
                ):
                    continue

                ts_ms = resp_ts.get(rid) or first_step_ts or fallback_ms
                m_clean = model or "gemini-unknown"
                records.append(
                    {
                        "ts": ts_ms,
                        "provider": _provider_from_model(m_clean, "gemini"),
                        "source": "antigravity",
                        "model": m_clean,
                        "session_id": f"agy:{session_id}",
                        "dedup_id": f"agy:{rid}" if rid else "",
                        "uncached_input": u["uncached_input"],
                        "cached_input": u["cached_input"],
                        "cache_write": u["cache_write"],
                        "output": u["output"],
                        "reasoning": u["reasoning"],
                    }
                )
        except Exception:
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        return records

    # ------------------------------------------------------------------
    # Incremental cache + retention (92 days)
    # ------------------------------------------------------------------
    def _load_cache(self) -> dict[str, Any]:
        if not self.cache_path.is_file():
            return {"version": self.CACHE_VERSION, "files": {}}
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict) and data.get("version") == self.CACHE_VERSION:
                files = data.get("files")
                if isinstance(files, dict):
                    return data
        except Exception:
            pass
        return {"version": self.CACHE_VERSION, "files": {}}

    def _save_cache(self, cache: dict[str, Any]) -> None:
        try:
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)
        except Exception:
            pass

    def _scan_all_records(self, force_rescan: bool = False) -> tuple[list[dict[str, Any]], dict[str, int]]:
        cache = {"version": self.CACHE_VERSION, "files": {}} if force_rescan else self._load_cache()
        files_cache: dict[str, Any] = cache.setdefault("files", {})
        dirty = force_rescan

        sources: list[tuple[str, Path, str]] = [
            ("codex", self.codex_sessions_dir, "*.jsonl"),
            ("claude", self.claude_projects_dir, "*.jsonl"),
            ("antigravity", self.agy_conversations_dir, "*.db"),
        ]
        source_file_counts = {"codex": 0, "claude": 0, "antigravity": 0}
        seen_paths: set[str] = set()

        for kind, root, pattern in sources:
            if not root or not root.is_dir():
                continue
            iterator = root.rglob(pattern) if kind != "antigravity" else root.glob(pattern)
            for p in iterator:
                if not p.is_file():
                    continue
                source_file_counts[kind] += 1
                key = str(p)
                seen_paths.add(key)
                try:
                    st = p.stat()
                    sig = f"{st.st_size}:{st.st_mtime_ns}"
                except Exception:
                    continue
                cached_entry = files_cache.get(key)
                if cached_entry and cached_entry.get("sig") == sig:
                    continue

                if kind == "codex":
                    recs = self._parse_codex_jsonl(p)
                elif kind == "claude":
                    recs = self._parse_claude_jsonl(p)
                else:
                    recs = self._parse_antigravity_db(p)

                files_cache[key] = {
                    "kind": kind,
                    "sig": sig,
                    "last_seen_ms": int(time.time() * 1000),
                    "records": recs,
                }
                dirty = True

        # Retain records from deleted native files up to `retention_days` (like T3 Code's 92-day retention)
        cutoff_ms = int((time.time() - self.retention_days * 86400) * 1000)
        stale_keys: list[str] = []
        all_records: list[dict[str, Any]] = []
        for key, entry in files_cache.items():
            recs = entry.get("records") or []
            if key not in seen_paths:
                # Keep only records within retention window
                kept = [r for r in recs if int(r.get("ts") or 0) >= cutoff_ms]
                if not kept:
                    stale_keys.append(key)
                    dirty = True
                    continue
                if len(kept) != len(recs):
                    entry["records"] = kept
                    dirty = True
                all_records.extend(kept)
            else:
                all_records.extend(recs)

        for k in stale_keys:
            files_cache.pop(k, None)

        if dirty:
            self._save_cache(cache)

        return all_records, source_file_counts

    # ------------------------------------------------------------------
    # Public Summary API
    # ------------------------------------------------------------------
    def get_summary(
        self,
        *,
        range_key: str = "30d",
        provider_filter: str = "all",
        force_rescan: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        all_records, source_counts = self._scan_all_records(force_rescan=force_rescan)

        now_dt = datetime.now().astimezone()
        range_clean = (range_key or "30d").lower().strip()
        range_days_map = {"24h": 1, "7d": 7, "30d": 30, "90d": 90, "all": 0}
        if range_clean not in range_days_map:
            range_clean = "30d"

        if range_clean == "24h":
            since_ms = int((now_dt - timedelta(hours=24)).timestamp() * 1000)
        elif range_days_map[range_clean] > 0:
            since_dt = (now_dt - timedelta(days=range_days_map[range_clean] - 1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            since_ms = int(since_dt.timestamp() * 1000)
        else:
            since_ms = 0

        prov_filter = (provider_filter or "all").lower().strip()
        if prov_filter not in ("all", "gemini", "claude", "codex"):
            prov_filter = "all"

        totals = {
            "cost_usd": 0.0,
            "cache_savings_usd": 0.0,
            "uncached_input_tokens": 0,
            "cached_input_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
            "unpriced_requests": 0,
        }
        all_sessions: set[str] = set()

        by_provider: dict[str, dict[str, Any]] = {}
        by_model: dict[str, dict[str, Any]] = {}
        by_day: dict[str, dict[str, Any]] = {}
        by_session: dict[str, dict[str, Any]] = {}

        local_tz = now_dt.tzinfo or timezone.utc
        seen_global_ids: set[str] = set()

        for rec in all_records:
            did = str(rec.get("dedup_id") or "")
            if did:
                if did in seen_global_ids:
                    continue
                seen_global_ids.add(did)
            ts_ms = int(rec.get("ts") or 0)
            if since_ms and ts_ms < since_ms:
                continue
            prov = str(rec.get("provider") or "codex")
            if prov_filter != "all" and prov != prov_filter:
                continue

            cost, savings, rate_src = self.compute_record_cost(rec)
            uncached = int(rec.get("uncached_input") or 0)
            cached = int(rec.get("cached_input") or 0)
            cw = int(rec.get("cache_write") or 0)
            out = int(rec.get("output") or 0)
            reason = int(rec.get("reasoning") or 0)
            rec_total_tok = uncached + cached + cw + out
            sid = str(rec.get("session_id") or "")
            model = str(rec.get("model") or "unknown")
            day_str = (
                datetime.fromtimestamp(ts_ms / 1000.0, tz=local_tz).strftime("%Y-%m-%d")
                if ts_ms > 0
                else now_dt.strftime("%Y-%m-%d")
            )

            totals["cost_usd"] += cost
            totals["cache_savings_usd"] += savings
            totals["uncached_input_tokens"] += uncached
            totals["cached_input_tokens"] += cached
            totals["cache_write_tokens"] += cw
            totals["output_tokens"] += out
            totals["reasoning_tokens"] += reason
            totals["total_tokens"] += rec_total_tok
            totals["requests"] += 1
            if rate_src == "unpriced":
                totals["unpriced_requests"] += 1
            if sid:
                all_sessions.add(sid)

            # Provider bucket
            pb = by_provider.setdefault(
                prov,
                {
                    "provider": prov,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "uncached_input_tokens": 0,
                    "cached_input_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_tokens": 0,
                    "total_tokens": 0,
                    "requests": 0,
                    "sessions": set(),
                },
            )
            pb["cost_usd"] += cost
            pb["cache_savings_usd"] += savings
            pb["uncached_input_tokens"] += uncached
            pb["cached_input_tokens"] += cached
            pb["cache_write_tokens"] += cw
            pb["output_tokens"] += out
            pb["reasoning_tokens"] += reason
            pb["total_tokens"] += rec_total_tok
            pb["requests"] += 1
            if sid:
                pb["sessions"].add(sid)

            # Model bucket
            mkey = f"{prov}::{model}"
            mb = by_model.setdefault(
                mkey,
                {
                    "model": model,
                    "provider": prov,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "uncached_input_tokens": 0,
                    "cached_input_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_tokens": 0,
                    "total_tokens": 0,
                    "requests": 0,
                    "rate_source": rate_src,
                    "sessions": set(),
                },
            )
            mb["cost_usd"] += cost
            mb["cache_savings_usd"] += savings
            mb["uncached_input_tokens"] += uncached
            mb["cached_input_tokens"] += cached
            mb["cache_write_tokens"] += cw
            mb["output_tokens"] += out
            mb["reasoning_tokens"] += reason
            mb["total_tokens"] += rec_total_tok
            mb["requests"] += 1
            if sid:
                mb["sessions"].add(sid)

            # Daily bucket
            db = by_day.setdefault(
                day_str,
                {
                    "day": day_str,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "total_tokens": 0,
                    "requests": 0,
                    "by_provider_cost": defaultdict(float),
                    "by_provider_tokens": defaultdict(int),
                },
            )
            db["cost_usd"] += cost
            db["cache_savings_usd"] += savings
            db["total_tokens"] += rec_total_tok
            db["requests"] += 1
            db["by_provider_cost"][prov] += cost
            db["by_provider_tokens"][prov] += rec_total_tok

            # Session bucket
            if sid:
                sb = by_session.setdefault(
                    sid,
                    {
                        "session_id": sid,
                        "provider": prov,
                        "source": str(rec.get("source") or ""),
                        "model": model,
                        "last_ts": ts_ms,
                        "cost_usd": 0.0,
                        "cache_savings_usd": 0.0,
                        "total_tokens": 0,
                        "requests": 0,
                    },
                )
                sb["cost_usd"] += cost
                sb["cache_savings_usd"] += savings
                sb["total_tokens"] += rec_total_tok
                sb["requests"] += 1
                if ts_ms >= sb["last_ts"]:
                    sb["last_ts"] = ts_ms
                    sb["model"] = model

        # Fill missing zero days for smooth charts on 7d / 30d / 90d
        if range_days_map[range_clean] in (7, 30, 90):
            days_n = range_days_map[range_clean]
            for offset in range(days_n - 1, -1, -1):
                d_str = (now_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
                by_day.setdefault(
                    d_str,
                    {
                        "day": d_str,
                        "cost_usd": 0.0,
                        "cache_savings_usd": 0.0,
                        "total_tokens": 0,
                        "requests": 0,
                        "by_provider_cost": defaultdict(float),
                        "by_provider_tokens": defaultdict(int),
                    },
                )

        total_input_all = (
            totals["uncached_input_tokens"]
            + totals["cached_input_tokens"]
            + totals["cache_write_tokens"]
        )
        cache_hit_pct = (
            round((totals["cached_input_tokens"] / total_input_all) * 100.0, 1)
            if total_input_all > 0
            else 0.0
        )

        active_days = sum(1 for d in by_day.values() if d["requests"] > 0)
        avg_daily_cost = totals["cost_usd"] / max(1, active_days)

        providers_list: list[dict[str, Any]] = []
        for p in ("gemini", "claude", "codex"):
            item = by_provider.get(p)
            if not item:
                providers_list.append(
                    {
                        "provider": p,
                        "cost_usd": 0.0,
                        "cache_savings_usd": 0.0,
                        "cache_hit_pct": 0.0,
                        "share_pct": 0.0,
                        "uncached_input_tokens": 0,
                        "cached_input_tokens": 0,
                        "cache_write_tokens": 0,
                        "output_tokens": 0,
                        "reasoning_tokens": 0,
                        "total_tokens": 0,
                        "requests": 0,
                        "sessions": 0,
                    }
                )
                continue
            p_in = item["uncached_input_tokens"] + item["cached_input_tokens"] + item["cache_write_tokens"]
            providers_list.append(
                {
                    "provider": p,
                    "cost_usd": round(item["cost_usd"], 4),
                    "cache_savings_usd": round(item["cache_savings_usd"], 4),
                    "cache_hit_pct": round((item["cached_input_tokens"] / p_in) * 100.0, 1) if p_in > 0 else 0.0,
                    "share_pct": round((item["cost_usd"] / totals["cost_usd"]) * 100.0, 1)
                    if totals["cost_usd"] > 0
                    else 0.0,
                    "uncached_input_tokens": item["uncached_input_tokens"],
                    "cached_input_tokens": item["cached_input_tokens"],
                    "cache_write_tokens": item["cache_write_tokens"],
                    "output_tokens": item["output_tokens"],
                    "reasoning_tokens": item["reasoning_tokens"],
                    "total_tokens": item["total_tokens"],
                    "requests": item["requests"],
                    "sessions": len(item["sessions"]),
                }
            )
        providers_list.sort(key=lambda x: x["cost_usd"], reverse=True)

        models_list: list[dict[str, Any]] = []
        for item in by_model.values():
            m_in = item["uncached_input_tokens"] + item["cached_input_tokens"] + item["cache_write_tokens"]
            models_list.append(
                {
                    "model": item["model"],
                    "provider": item["provider"],
                    "cost_usd": round(item["cost_usd"], 4),
                    "cache_savings_usd": round(item["cache_savings_usd"], 4),
                    "cache_hit_pct": round((item["cached_input_tokens"] / m_in) * 100.0, 1) if m_in > 0 else 0.0,
                    "uncached_input_tokens": item["uncached_input_tokens"],
                    "cached_input_tokens": item["cached_input_tokens"],
                    "cache_write_tokens": item["cache_write_tokens"],
                    "output_tokens": item["output_tokens"],
                    "reasoning_tokens": item["reasoning_tokens"],
                    "total_tokens": item["total_tokens"],
                    "requests": item["requests"],
                    "sessions": len(item["sessions"]),
                    "rate_source": item["rate_source"],
                }
            )
        models_list.sort(key=lambda x: (x["cost_usd"], x["total_tokens"]), reverse=True)

        daily_list: list[dict[str, Any]] = []
        for day_str in sorted(by_day.keys()):
            d = by_day[day_str]
            daily_list.append(
                {
                    "day": day_str,
                    "cost_usd": round(d["cost_usd"], 4),
                    "cache_savings_usd": round(d["cache_savings_usd"], 4),
                    "total_tokens": d["total_tokens"],
                    "requests": d["requests"],
                    "by_provider_cost": {k: round(v, 4) for k, v in d["by_provider_cost"].items()},
                    "by_provider_tokens": dict(d["by_provider_tokens"]),
                }
            )

        top_sessions = sorted(
            by_session.values(),
            key=lambda x: (x["cost_usd"], x["total_tokens"]),
            reverse=True,
        )[:12]
        for s in top_sessions:
            s["cost_usd"] = round(s["cost_usd"], 4)
            s["cache_savings_usd"] = round(s["cache_savings_usd"], 4)

        return {
            "range": range_clean,
            "provider_filter": prov_filter,
            "generated_at_ms": int(time.time() * 1000),
            "scan_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "retention_days": self.retention_days,
            "rates_updated_at_ms": self._rates_updated_at,
            "source_files": source_counts,
            "totals": {
                **totals,
                "cost_usd": round(totals["cost_usd"], 4),
                "cache_savings_usd": round(totals["cache_savings_usd"], 4),
                "cache_hit_pct": cache_hit_pct,
                "sessions": len(all_sessions),
                "active_days": active_days,
                "avg_daily_cost_usd": round(avg_daily_cost, 4),
            },
            "providers": providers_list,
            "models": models_list,
            "daily": daily_list,
            "top_sessions": top_sessions,
        }
