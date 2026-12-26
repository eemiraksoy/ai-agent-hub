from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import platform
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

import aiohttp

from server.providers.base import AdapterRunResult, BaseCLIAdapter
from server.providers.claude_adapter import ClaudeCLIAdapter
from server.providers.codex_adapter import CodexCLIAdapter
from server.providers.gemini_adapter import GeminiCLIAdapter

CONFIG_PATH = Path(__file__).resolve().parent / "data" / "pc_worker.json"


def _build_ws_url(cloud_url: str) -> str:
    u = cloud_url.strip().rstrip("/")
    if u.startswith("https://"):
        u = "wss://" + u[len("https://") :]
    elif u.startswith("http://"):
        u = "ws://" + u[len("http://") :]
    elif not u.startswith(("ws://", "wss://")):
        u = "wss://" + u
    if not u.endswith("/ws/pc-bridge"):
        u = u + "/ws/pc-bridge"
    return u


def _list_local_dirs(raw_path: str) -> dict[str, Any]:
    home = Path(os.path.expanduser("~"))
    shortcuts = [
        {"label": "Ana Klasör", "path": str(home)},
        {"label": "Masaüstü", "path": str(home / "Desktop")},
        {"label": "Belgeler", "path": str(home / "Documents")},
        {
            "label": "Antigravity Scratch",
            "path": str(home / ".gemini" / "antigravity" / "scratch"),
        },
    ]
    shortcuts = [s for s in shortcuts if Path(s["path"]).is_dir()]

    target = Path(raw_path) if raw_path else home
    if not target.is_dir():
        target = home

    subdirs: list[dict[str, str]] = []
    try:
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir() and not entry.name.startswith("$"):
                subdirs.append({"name": entry.name, "path": str(entry)})
    except Exception:
        pass

    parent = str(target.parent) if target.parent != target else None
    return {
        "current": str(target),
        "parent": parent,
        "shortcuts": shortcuts,
        "directories": subdirs[:200],
    }


class RelayPCWorker:
    """
    Bulut Relay sunucusuna şifreli WebSocket ile bağlanan hafif Windows PC Agent Köprüsü.
    PC açıkken Agent görevlerini (dosya, terminal, MATLAB/AWR, agy/codex/claude)
    yerel PC'de çalıştırıp canlı olarak telefona/tablete aktarır.
    """

    def __init__(self, cloud_url: str, token: str) -> None:
        self.ws_url = _build_ws_url(cloud_url)
        self.token = token.strip()
        self.adapters: dict[str, BaseCLIAdapter] = {
            "gemini": GeminiCLIAdapter(),
            "claude": ClaudeCLIAdapter(),
            "codex": CodexCLIAdapter(),
        }
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._pending_approvals: dict[str, asyncio.Future[str]] = {}
        self._active_run_provider: dict[str, str] = {}

    async def _send_json(self, ws: aiohttp.ClientWebSocketResponse, payload: dict[str, Any]) -> None:
        if not ws.closed:
            await ws.send_str(json.dumps(payload, ensure_ascii=False))

    async def _handle_run_turn(
        self, ws: aiohttp.ClientWebSocketResponse, msg: dict[str, Any]
    ) -> None:
        run_id = str(msg.get("run_id") or "")
        provider = str(msg.get("provider") or "codex")
        adapter = self.adapters.get(provider)
        if not adapter:
            await self._send_json(
                ws,
                {
                    "type": "turn_result",
                    "run_id": run_id,
                    "result": {"text": "", "error": f"Bilinmeyen sağlayıcı: {provider}", "exit_code": 1},
                },
            )
            return

        self._active_run_provider[run_id] = provider
        cwd = str(msg.get("cwd") or os.path.expanduser("~"))
        if not Path(cwd).is_dir():
            cwd = os.path.expanduser("~")

        async def _on_event(ev: dict[str, Any]) -> None:
            await self._send_json(ws, {"type": "stream_event", "run_id": run_id, "event": ev})

        async def _on_approval(req: dict[str, Any]) -> str:
            req_id = f"{run_id}:{len(self._pending_approvals) + 1}"
            fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
            self._pending_approvals[req_id] = fut
            try:
                await self._send_json(
                    ws,
                    {"type": "approval_request", "run_id": run_id, "req_id": req_id, "request": req},
                )
                return await asyncio.wait_for(fut, timeout=300.0)
            except Exception:
                return "decline"
            finally:
                self._pending_approvals.pop(req_id, None)

        staged_dir: Path | None = None
        staged_images: list[str] = []
        staged_extra_dirs: list[str] = []
        try:
            att_files = msg.get("attachment_files") or []
            if isinstance(att_files, list) and att_files:
                staged_dir = Path(tempfile.mkdtemp(prefix="relay_bridge_att_"))
                staged_extra_dirs.append(str(staged_dir))
                for af in att_files:
                    try:
                        fname = Path(str(af.get("name") or "file")).name
                        raw_b = base64.b64decode(str(af.get("b64") or ""))
                        out_p = staged_dir / fname
                        out_p.write_bytes(raw_b)
                        if af.get("is_image"):
                            staged_images.append(str(out_p))
                    except Exception:
                        pass

            res: AdapterRunResult = await adapter.run_turn(
                run_id=run_id,
                prompt=str(msg.get("prompt") or ""),
                cwd=cwd,
                mode=str(msg.get("mode") or "agent"),
                resume_session_id=msg.get("resume_session_id"),
                on_event=_on_event,
                model=msg.get("model"),
                reasoning_effort=msg.get("reasoning_effort"),
                image_paths=staged_images or None,
                extra_dirs=staged_extra_dirs or None,
                approval_policy=str(msg.get("approval_policy") or "auto"),
                approval_callback=_on_approval,
            )
            await self._send_json(
                ws,
                {
                    "type": "turn_result",
                    "run_id": run_id,
                    "result": {
                        "text": res.text,
                        "native_session_id": res.native_session_id,
                        "tool_events": res.tool_events,
                        "modified_files": res.modified_files,
                        "error": res.error,
                        "exit_code": res.exit_code,
                        "cancelled": res.cancelled,
                    },
                },
            )
        except Exception as exc:
            await self._send_json(
                ws,
                {
                    "type": "turn_result",
                    "run_id": run_id,
                    "result": {"text": "", "error": f"PC Worker hatası: {exc}", "exit_code": 1},
                },
            )
        finally:
            if staged_dir and staged_dir.is_dir():
                shutil.rmtree(staged_dir, ignore_errors=True)
            self._active_tasks.pop(run_id, None)
            self._active_run_provider.pop(run_id, None)

    async def run_forever(self) -> None:
        backoff = 3
        headers = {"Authorization": f"Bearer {self.token}"}
        while True:
            try:
                timeout = aiohttp.ClientTimeout(total=None, sock_connect=15)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.ws_connect(self.ws_url, headers=headers, heartbeat=20) as ws:
                        backoff = 3
                        installed = [
                            p for p, ad in self.adapters.items() if ad.resolve_binary() is not None
                        ]
                        await self._send_json(
                            ws,
                            {
                                "type": "hello",
                                "hostname": socket.gethostname(),
                                "os": platform.system().lower(),
                                "providers": installed,
                                "home_dir": os.path.expanduser("~"),
                                "version": "1.7.0",
                            },
                        )
                        print(f"[Relay PC Worker] Bağlandı: {self.ws_url} (CLIs: {', '.join(installed)})")

                        async for ws_msg in ws:
                            if ws_msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    payload = json.loads(ws_msg.data)
                                except Exception:
                                    continue
                                mtype = payload.get("type")
                                if mtype == "run_turn":
                                    rid = str(payload.get("run_id") or "")
                                    self._active_tasks[rid] = asyncio.create_task(
                                        self._handle_run_turn(ws, payload)
                                    )
                                elif mtype == "cancel_turn":
                                    rid = str(payload.get("run_id") or "")
                                    prov = self._active_run_provider.get(rid)
                                    if prov and prov in self.adapters:
                                        self.adapters[prov].cancel_run(rid)
                                elif mtype == "approval_response":
                                    req_id = str(payload.get("req_id") or "")
                                    fut = self._pending_approvals.get(req_id)
                                    if fut and not fut.done():
                                        fut.set_result(str(payload.get("decision") or "decline"))
                                elif mtype == "fs_list":
                                    req_id = str(payload.get("req_id") or "")
                                    data = await asyncio.to_thread(
                                        _list_local_dirs, str(payload.get("path") or "")
                                    )
                                    await self._send_json(
                                        ws, {"type": "rpc_result", "req_id": req_id, "data": data}
                                    )
                            elif ws_msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE):
                                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[Relay PC Worker] Bağlantı koptu ({exc}); {backoff} sn sonra yeniden denenecek...")
            await asyncio.sleep(backoff)
            backoff = min(15, backoff + 2)


def _load_or_save_config(args: argparse.Namespace) -> tuple[str, str]:
    saved: dict[str, str] = {}
    if CONFIG_PATH.is_file():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            saved = {}

    url = (args.url or os.environ.get("RELAY_CLOUD_URL") or saved.get("cloud_url") or "").strip()
    token = (args.token or os.environ.get("RELAY_BRIDGE_TOKEN") or saved.get("bridge_token") or "").strip()

    if args.save and url and token:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(
            json.dumps({"cloud_url": url, "bridge_token": token}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"[Relay PC Worker] Yapılandırma kaydedildi: {CONFIG_PATH}")

    return url, token


def main() -> None:
    parser = argparse.ArgumentParser(description="Relay Windows PC Agent Bridge Worker")
    parser.add_argument("--url", help="Bulut Relay HTTPS adresi (örn: https://relay.senindomainin.com)")
    parser.add_argument("--token", help="Bulut Relay PC Köprü anahtarı (RELAY_BRIDGE_TOKEN)")
    parser.add_argument("--save", action="store_true", help="URL ve token'ı data/pc_worker.json dosyasına kaydet")
    args = parser.parse_args()

    url, token = _load_or_save_config(args)
    if not url or not token:
        print(
            "Kullanım: python pc_worker.py --url https://relay.senindomainin.com --token <KOPRU_ANAHTARI> --save"
        )
        sys.exit(1)

    worker = RelayPCWorker(cloud_url=url, token=token)
    try:
        asyncio.run(worker.run_forever())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
