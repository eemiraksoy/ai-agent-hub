import os
from pathlib import Path
import sys
from aiohttp import web
from server.app import create_app


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    data_dir = base_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Support silent windowless launch via pythonw.exe
    if sys.stdout is None or sys.stderr is None:
        log_file = open(data_dir / "server.log", "a", encoding="utf-8")
        sys.stdout = log_file
        sys.stderr = log_file
    elif sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    port = int(os.environ.get("AI_HUB_PORT", "3090"))
    # Bind 0.0.0.0 so toggling Remote Access in Settings works immediately without restart;
    # remote_auth_middleware blocks 100% of non-localhost traffic unless enabled + PIN verified!
    host = os.environ.get("AI_HUB_HOST", "0.0.0.0")
    app = create_app()
    print(f"\n[Relay] Hazir -> http://127.0.0.1:{port} (bind={host})", flush=True)
    web.run_app(app, host=host, port=port, print=None)


if __name__ == "__main__":
    main()
