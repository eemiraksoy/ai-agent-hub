from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import shutil
import socket
import time
import urllib.request
from pathlib import Path
from typing import Any

from server.db import HubDatabase
from server.providers.base import hidden_subprocess_kwargs, kill_process_tree

COOKIE_NAME = "relay_remote_auth"
COOKIE_TTL_SECONDS = 30 * 24 * 3600  # 30 days
MAX_FAILED_ATTEMPTS = 6
GLOBAL_MAX_FAILED_ATTEMPTS = 12
LOCKOUT_SECONDS = 300  # 5 minutes
GLOBAL_LOCKOUT_SECONDS = 60
MAX_TRACKED_IPS = 1024


# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code SVG Generator (Byte Mode, ECC-L, V1-V6)
# Zero external dependencies — crisp scannable SVG for LAN & Tailscale URLs
# ---------------------------------------------------------------------------
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(deg: int) -> list[int]:
    poly = [1]
    for i in range(deg):
        nxt = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_encode(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator_poly(ecc_len)
    rem = list(data) + [0] * ecc_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j in range(len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], factor)
    return rem[len(data) :]


# Version specs for ECC-L: (version, size, data_codewords, ecc_per_block, num_blocks, align_coords)
_QR_V_SPECS: list[tuple[int, int, int, int, int, list[int]]] = [
    (1, 21, 19, 7, 1, []),
    (2, 25, 34, 10, 1, [6, 18]),
    (3, 29, 55, 15, 1, [6, 22]),
    (4, 33, 80, 20, 1, [6, 26]),
    (5, 37, 108, 26, 1, [6, 30]),
    (6, 41, 136, 18, 2, [6, 34]),
]


def _build_qr_matrix(text: str) -> list[list[int]]:
    raw = text.encode("utf-8")
    spec = None
    for s in _QR_V_SPECS:
        # 4-bit mode + 8-bit len + data + 4-bit terminator
        if len(raw) <= s[2] - 2:
            spec = s
            break
    if spec is None:
        raw = raw[: _QR_V_SPECS[-1][2] - 2]
        spec = _QR_V_SPECS[-1]

    _ver, size, data_cw, ecc_cw, num_blocks, align = spec

    # Encode data bits (Byte mode 0100)
    bits: list[int] = [0, 1, 0, 0]
    for shift in range(7, -1, -1):
        bits.append((len(raw) >> shift) & 1)
    for b in raw:
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)
    # Terminator + byte alignment
    for _ in range(min(4, data_cw * 8 - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        val = 0
        for j in range(8):
            val = (val << 1) | bits[i + j]
        codewords.append(val)

    pad_bytes = [0xEC, 0x11]
    pi = 0
    while len(codewords) < data_cw:
        codewords.append(pad_bytes[pi % 2])
        pi += 1

    # Split into blocks and compute RS ECC
    block_size = data_cw // num_blocks
    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    for b_idx in range(num_blocks):
        blk = codewords[b_idx * block_size : (b_idx + 1) * block_size]
        data_blocks.append(blk)
        ecc_blocks.append(_rs_encode(blk, ecc_cw))

    # Interleave codewords
    stream: list[int] = []
    for i in range(block_size):
        for blk in data_blocks:
            stream.append(blk[i])
    for i in range(ecc_cw):
        for eblk in ecc_blocks:
            stream.append(eblk[i])

    all_bits: list[int] = []
    for cw in stream:
        for shift in range(7, -1, -1):
            all_bits.append((cw >> shift) & 1)

    grid: list[list[int | None]] = [[None] * size for _ in range(size)]
    is_func: list[list[bool]] = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            is_func[r][c] = True

    # Finder patterns + separators
    def draw_finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_fn(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_fn(r, c, 1)
                else:
                    set_fn(r, c, 0)

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Alignment patterns
    for ar in align:
        for ac in align:
            if is_func[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                    set_fn(ar + dr, ac + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        if not is_func[6][i]:
            set_fn(6, i, val)
        if not is_func[i][6]:
            set_fn(i, 6, val)

    # Reserve format info + dark module
    for i in range(9):
        if not is_func[8][i]:
            set_fn(8, i, 0)
        if not is_func[i][8]:
            set_fn(i, 8, 0)
    for i in range(8):
        if not is_func[8][size - 1 - i]:
            set_fn(8, size - 1 - i, 0)
        if not is_func[size - 1 - i][8]:
            set_fn(size - 1 - i, 8, 0)
    set_fn(size - 8, 8, 1)

    # Place data bits (zigzag upward/downward) with Mask 0: (r + c) % 2 == 0
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    b = all_bits[bit_idx] if bit_idx < len(all_bits) else 0
                    bit_idx += 1
                    if (r + c) % 2 == 0:
                        b ^= 1
                    grid[r][c] = b
        col -= 2
        upward = not upward

    # Format bits for ECC-L (01) + Mask 0 (000) -> 15-bit BCH(15,5) XOR 0x5412 = 0x77C4
    fmt_bits = 0x77C4
    for i in range(6):
        set_fn(8, i, (fmt_bits >> (14 - i)) & 1)
    set_fn(8, 7, (fmt_bits >> 8) & 1)
    set_fn(8, 8, (fmt_bits >> 7) & 1)
    set_fn(7, 8, (fmt_bits >> 6) & 1)
    for i in range(6):
        set_fn(5 - i, 8, (fmt_bits >> (5 - i)) & 1)

    for i in range(7):
        set_fn(size - 1 - i, 8, (fmt_bits >> (14 - i)) & 1)
    for i in range(8):
        set_fn(8, size - 8 + i, (fmt_bits >> (7 - i)) & 1)

    return [[int(v or 0) for v in row] for row in grid]


def generate_qr_svg(text: str, box_size: int = 6, border: int = 3) -> str:
    """Returns a crisp, self-contained scannable SVG QR code string."""
    matrix = _build_qr_matrix(text)
    n = len(matrix)
    dim = (n + border * 2) * box_size
    rects: list[str] = []
    for r, row in enumerate(matrix):
        for c, val in enumerate(row):
            if val:
                x = (c + border) * box_size
                y = (r + border) * box_size
                rects.append(f"M{x},{y}h{box_size}v{box_size}h-{box_size}z")
    path_d = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="184" height="184" shape-rendering="crispEdges" role="img" aria-label="QR Kod">'
        f'<rect width="{dim}" height="{dim}" rx="10" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#111111"/>'
        f"</svg>"
    )


# ---------------------------------------------------------------------------
# Network URL Discovery (LAN Wi-Fi + Tailscale)
# ---------------------------------------------------------------------------
def get_network_urls(port: int = 3090) -> dict[str, Any]:
    lan_ips: list[str] = []
    tailscale_ips: list[str] = []

    # 1. Primary outbound LAN IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ip_obj = ipaddress.IPv4Address(primary)
                if ip_obj in ipaddress.IPv4Network("100.64.0.0/10"):
                    tailscale_ips.append(primary)
                else:
                    lan_ips.append(primary)
        finally:
            s.close()
    except Exception:
        pass

    # 2. All local interface IPv4 addresses
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = str(info[4][0])
            if not addr or addr.startswith("127.") or addr.startswith("169.254."):
                continue
            try:
                ip_obj = ipaddress.IPv4Address(addr)
            except Exception:
                continue
            if ip_obj in ipaddress.IPv4Network("100.64.0.0/10"):
                if addr not in tailscale_ips:
                    tailscale_ips.append(addr)
            elif ip_obj.is_private:
                if addr not in lan_ips:
                    lan_ips.append(addr)
    except Exception:
        pass

    lan_urls = [f"http://{ip}:{port}" for ip in lan_ips]
    ts_urls = [f"http://{ip}:{port}" for ip in tailscale_ips]
    primary_url = lan_urls[0] if lan_urls else (ts_urls[0] if ts_urls else f"http://127.0.0.1:{port}")

    return {
        "port": port,
        "lan_ips": lan_ips,
        "lan_urls": lan_urls,
        "tailscale_ips": tailscale_ips,
        "tailscale_urls": ts_urls,
        "primary_url": primary_url,
    }


# ---------------------------------------------------------------------------
# Remote Access PIN Security & Signed Cookie Session Manager
# ---------------------------------------------------------------------------
class RemoteAuthService:
    def __init__(self, db: HubDatabase) -> None:
        self.db = db
        self._failed_attempts: dict[str, list[float]] = {}  # ip -> timestamps
        self._global_failed: list[float] = []  # all failed timestamps across all IPs

    def _get_cookie_secret(self) -> bytes:
        raw = self.db.get_setting("remote_cookie_secret")
        if not raw or not isinstance(raw, str):
            raw = secrets.token_hex(32)
            self.db.set_setting("remote_cookie_secret", raw)
        return raw.encode("utf-8")

    def rotate_sessions(self) -> None:
        """Invalidates all existing mobile/tablet sessions immediately."""
        self.db.set_setting("remote_cookie_secret", secrets.token_hex(32))

    def is_enabled(self) -> bool:
        return bool(self.db.get_setting("remote_access_enabled", False))

    def set_enabled(self, enabled: bool) -> None:
        self.db.set_setting("remote_access_enabled", bool(enabled))

    def has_pin(self) -> bool:
        val = self.db.get_setting("remote_pin_hash")
        return isinstance(val, dict) and bool(val.get("hash")) and bool(val.get("salt"))

    def set_pin(self, pin: str) -> None:
        clean = str(pin or "").strip()
        if len(clean) < 6:
            raise ValueError("PIN güvenlik gereği en az 6 karakter olmalıdır.")
        salt = os.urandom(16)
        dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt, 200_000)
        self.db.set_setting(
            "remote_pin_hash",
            {
                "salt": base64.b64encode(salt).decode("ascii"),
                "hash": base64.b64encode(dk).decode("ascii"),
            },
        )
        # Rotate existing cookies whenever PIN changes
        self.rotate_sessions()

    def is_rate_limited(self, client_ip: str) -> int:
        """Returns remaining lockout seconds (0 if allowed). Enforces both per-IP and global lockout."""
        now = time.time()
        # Global lockout prevents spoofed-IP brute-force attacks
        self._global_failed = [t for t in self._global_failed if now - t < LOCKOUT_SECONDS]
        if len(self._global_failed) >= GLOBAL_MAX_FAILED_ATTEMPTS:
            elapsed = now - self._global_failed[-1]
            if elapsed < GLOBAL_LOCKOUT_SECONDS:
                return max(1, int(GLOBAL_LOCKOUT_SECONDS - elapsed))

        hist = [t for t in self._failed_attempts.get(client_ip, []) if now - t < LOCKOUT_SECONDS]
        if hist:
            self._failed_attempts[client_ip] = hist
        else:
            self._failed_attempts.pop(client_ip, None)
        if len(hist) >= MAX_FAILED_ATTEMPTS:
            return max(1, int(LOCKOUT_SECONDS - (now - hist[0])))
        return 0

    def verify_pin(self, pin: str, client_ip: str = "") -> tuple[bool, str | None]:
        wait_s = self.is_rate_limited(client_ip)
        if wait_s > 0:
            return False, f"Çok fazla hatalı deneme. {wait_s} saniye sonra tekrar deneyin."
        stored = self.db.get_setting("remote_pin_hash")
        if not isinstance(stored, dict) or not stored.get("hash") or not stored.get("salt"):
            return False, "Bilgisayardan önce bir erişim PIN'i belirleyin."
        try:
            salt = base64.b64decode(stored["salt"])
            expected = base64.b64decode(stored["hash"])
            actual = hashlib.pbkdf2_hmac("sha256", str(pin or "").strip().encode("utf-8"), salt, 200_000)
            ok = hmac.compare_digest(actual, expected)
        except Exception:
            ok = False
        if ok:
            self._failed_attempts.pop(client_ip, None)
            self._global_failed.clear()
            return True, None
        now = time.time()
        if len(self._failed_attempts) >= MAX_TRACKED_IPS and client_ip not in self._failed_attempts:
            # Evict oldest tracked IP to bound memory under header-spoofing floods
            oldest_key = next(iter(self._failed_attempts))
            self._failed_attempts.pop(oldest_key, None)
        self._failed_attempts.setdefault(client_ip, []).append(now)
        self._global_failed.append(now)
        return False, "Hatalı PIN."

    def issue_cookie_token(self) -> str:
        exp = int(time.time()) + COOKIE_TTL_SECONDS
        nonce = secrets.token_hex(8)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._get_cookie_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_cookie_token(self, token: str | None) -> bool:
        if not token or not isinstance(token, str):
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        try:
            if int(exp_str) < int(time.time()):
                return False
        except Exception:
            return False
        payload = f"{exp_str}.{nonce}"
        expected = hmac.new(self._get_cookie_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    @staticmethod
    def is_direct_local_request(request: Any) -> bool:
        """
        True ONLY when the connection originates directly from the host PC (127.0.0.1 / ::1)
        without any reverse-proxy / Cloudflare Tunnel / Tailscale forwarding headers.
        """
        remote = str(getattr(request, "remote", "") or "").strip()
        if remote not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return False
        headers = getattr(request, "headers", {}) or {}
        for h in (
            "X-Forwarded-For",
            "X-Real-IP",
            "Forwarded",
            "X-Forwarded-Host",
            "X-Forwarded-Proto",
            "X-Forwarded-Port",
            "X-Forwarded-Server",
            "Via",
            "CDN-Loop",
            "True-Client-IP",
            "CF-Connecting-IP",
            "CF-Ray",
            "Tailscale-User-Login",
            "Tailscale-Funnel-Request",
        ):
            if headers.get(h):
                return False
        host_hdr = str(headers.get("Host") or "").strip().lower()
        if host_hdr:
            host_only = host_hdr.split(":")[0] if not host_hdr.startswith("[") else host_hdr.split("]")[0] + "]"
            if host_only not in ("127.0.0.1", "localhost", "[::1]"):
                return False
        return True


# ---------------------------------------------------------------------------
# Cloudflare Quick Tunnel Manager (Zero phone app, real HTTPS!)
# ---------------------------------------------------------------------------
_TRYCF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
_CLOUDFLARED_WIN_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)


class CloudflareTunnelManager:
    def __init__(self, bin_dir: Path) -> None:
        self.bin_dir = Path(bin_dir)
        self._proc: asyncio.subprocess.Process | None = None
        self._drain_task: asyncio.Task[Any] | None = None
        self.url: str | None = None
        self.starting: bool = False
        self.error: str | None = None

    def find_binary(self) -> Path | None:
        in_path = shutil.which("cloudflared")
        if in_path:
            return Path(in_path)
        local = self.bin_dir / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
        if local.is_file() and local.stat().st_size > 100_000:
            return local
        return None

    def _download_binary_sync(self) -> Path:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        dest = self.bin_dir / "cloudflared.exe"
        tmp = self.bin_dir / f".tmp_cf_{secrets.token_hex(4)}.exe"
        req = urllib.request.Request(_CLOUDFLARED_WIN_URL, headers={"User-Agent": "Relay/1.6"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        tmp.replace(dest)
        return dest

    async def ensure_binary(self) -> Path:
        found = self.find_binary()
        if found:
            return found
        if os.name != "nt":
            raise RuntimeError("cloudflared PATH içinde bulunamadı; lütfen cloudflared kurun.")
        return await asyncio.to_thread(self._download_binary_sync)

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def get_status(self) -> dict[str, Any]:
        running = self.is_running()
        if not running and not self.starting:
            self.url = None
        return {
            "installed": self.find_binary() is not None,
            "running": running,
            "starting": self.starting,
            "url": self.url if running else None,
            "error": self.error,
        }

    async def start(self, port: int = 3090, timeout_sec: float = 20.0) -> dict[str, Any]:
        if self.is_running() and self.url:
            return self.get_status()
        await self.stop()
        self.starting = True
        self.error = None
        self.url = None
        try:
            binary = await self.ensure_binary()
            proc = await asyncio.create_subprocess_exec(
                str(binary),
                "tunnel",
                "--url",
                f"http://127.0.0.1:{port}",
                "--no-autoupdate",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                **hidden_subprocess_kwargs(),
            )
            self._proc = proc
            found_event = asyncio.Event()
            recent_lines: list[str] = []

            async def _drain() -> None:
                assert proc.stdout is not None
                try:
                    while True:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").strip()
                        if line:
                            recent_lines.append(line)
                            if len(recent_lines) > 40:
                                recent_lines.pop(0)
                            m = _TRYCF_URL_RE.search(line)
                            if m and not self.url:
                                self.url = m.group(0)
                                found_event.set()
                except Exception:
                    pass
                finally:
                    found_event.set()

            self._drain_task = asyncio.create_task(_drain())
            try:
                await asyncio.wait_for(found_event.wait(), timeout=timeout_sec)
            except asyncio.TimeoutError:
                self.error = "Cloudflare tünel adresi zaman aşımına uğradı. İnternet bağlantınızı kontrol edin."
                await self.stop()
                return self.get_status()

            if not self.url or not self.is_running():
                tail = " | ".join(recent_lines[-3:])[:220]
                self.error = f"Tünel başlatılamadı. {tail}".strip()
                await self.stop()
                return self.get_status()
            return self.get_status()
        except Exception as exc:
            self.error = str(exc)
            await self.stop()
            return self.get_status()
        finally:
            self.starting = False

    async def stop(self) -> dict[str, Any]:
        proc = self._proc
        self._proc = None
        self.url = None
        if proc is not None and proc.returncode is None:
            try:
                kill_process_tree(proc.pid)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                pass
        dt = self._drain_task
        self._drain_task = None
        if dt is not None and not dt.done():
            dt.cancel()
            try:
                await dt
            except (asyncio.CancelledError, Exception):
                pass
        return self.get_status()


def render_pin_login_html(error_msg: str = "", script_nonce: str = "") -> str:
    err_html = f'<div class="err">{error_msg}</div>' if error_msg else '<div class="err" id="errBox" style="display:none"></div>'
    nonce_attr = f' nonce="{script_nonce}"' if script_nonce else ""
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="theme-color" content="#171717" />
  <title>Relay — Uzaktan Giriş</title>
  <link rel="icon" type="image/svg+xml" href="/icon.svg" />
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100dvh; display: flex; align-items: center; justify-content: center;
      background: #171717; color: #ececec; font-family: Inter, -apple-system, BlinkMacSystemFont, sans-serif;
      padding: 20px;
    }}
    .card {{
      width: 100%; max-width: 360px; background: #212121; border: 1px solid rgba(255,255,255,0.12);
      border-radius: 18px; padding: 28px 24px; text-align: center; box-shadow: 0 20px 50px rgba(0,0,0,0.5);
    }}
    .logo {{ width: 44px; height: 44px; margin-bottom: 10px; }}
    h1 {{ font-size: 20px; margin: 0 0 6px; font-weight: 600; }}
    p {{ font-size: 13px; color: #9a9a9a; margin: 0 0 20px; line-height: 1.45; }}
    input {{
      width: 100%; padding: 13px 14px; font-size: 20px; letter-spacing: 0.25em; text-align: center;
      border-radius: 12px; border: 1px solid rgba(255,255,255,0.18); background: #141414;
      color: #fff; outline: none; margin-bottom: 12px;
    }}
    input:focus {{ border-color: #3b82f6; }}
    button {{
      width: 100%; padding: 12px; border-radius: 12px; border: none; background: #3b82f6;
      color: #fff; font-size: 15px; font-weight: 600; cursor: pointer;
    }}
    button:disabled {{ opacity: 0.6; }}
    .err {{
      margin-bottom: 12px; padding: 8px 10px; border-radius: 8px; font-size: 12.5px;
      background: rgba(239,68,68,0.14); border: 1px solid rgba(239,68,68,0.35); color: #fca5a5;
    }}
  </style>
</head>
<body>
  <form class="card" id="loginForm">
    <img class="logo" src="/icon.svg" alt="Relay" />
    <h1>Relay'e Bağlan</h1>
    <p>Bilgisayarınızdaki Relay çalışma alanına erişmek için PIN kodunuzu girin.</p>
    {err_html}
    <input id="pinInput" type="password" inputmode="numeric" autocomplete="current-password" placeholder="••••" autofocus required />
    <button type="submit" id="btnSubmit">Giriş Yap</button>
  </form>
  <script{nonce_attr}>
    const f = document.getElementById("loginForm");
    const inp = document.getElementById("pinInput");
    const btn = document.getElementById("btnSubmit");
    const err = document.getElementById("errBox");
    f.onsubmit = async (e) => {{
      e.preventDefault();
      btn.disabled = true;
      if (err) err.style.display = "none";
      try {{
        const r = await fetch("/api/remote/login", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json", "X-Relay-Client": "1" }},
          body: JSON.stringify({{ pin: inp.value }}),
        }});
        const d = await r.json().catch(() => ({{}}));
        if (r.ok && d.ok) {{
          location.replace("/");
        }} else {{
          if (err) {{ err.textContent = d.error || "Hatalı PIN."; err.style.display = "block"; }}
          inp.value = "";
          inp.focus();
        }}
      }} catch (_e) {{
        if (err) {{ err.textContent = "Sunucuya bağlanılamadı."; err.style.display = "block"; }}
      }} finally {{
        btn.disabled = false;
      }}
    }};
  </script>
</body>
</html>"""
