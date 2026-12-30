"""Backend entry point:  python -m can_listener [options]"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import threading
import webbrowser
from pathlib import Path

from aiohttp import web

from .server import DEFAULT_FRONTEND, App


def _lan_addresses() -> list[str]:
    addrs: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    try:  # the address used for the default route
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            addrs.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(a for a in addrs if not a.startswith("127."))


def main() -> None:
    ap = argparse.ArgumentParser(description="CAN / CAN-FD 多埠監聽工具 - 後端服務")
    ap.add_argument("--host", default=os.environ.get("CAN_LISTENER_HOST", "127.0.0.1"),
                    help="監聽位址。127.0.0.1 = 只限本機；0.0.0.0 = 允許區網其他電腦用瀏覽器連線")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CAN_LISTENER_PORT", 8765)),
                    help="HTTP 埠號 (預設 8765)")
    ap.add_argument("--token", default=os.environ.get("CAN_LISTENER_TOKEN", ""),
                    help="存取權杖；設定後前端必須輸入相同權杖才能操作 (建議搭配 --host 0.0.0.0)")
    ap.add_argument("--cors", default=os.environ.get("CAN_LISTENER_CORS", "*"),
                    help="允許的前端來源 (逗號分隔)，預設 * 全部允許")
    ap.add_argument("--frontend-dir", default=str(DEFAULT_FRONTEND),
                    help="前端網頁目錄 (預設 ../frontend)")
    ap.add_argument("--api-only", action="store_true", help="只提供 API，不提供前端網頁")
    ap.add_argument("--log-dir", default="logs", help="自動存檔目錄 (預設 ./logs)")
    ap.add_argument("--no-browser", action="store_true", help="啟動時不要自動開啟瀏覽器")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    frontend = None if args.api_only else Path(args.frontend_dir)
    app = App(log_dir=args.log_dir, frontend_dir=frontend, token=args.token, cors_origins=args.cors)

    local = f"http://127.0.0.1:{args.port}/"
    print("CAN Listener 後端已啟動 (Ctrl+C 結束)")
    print(f"  本機:   {local}")
    if args.host in ("0.0.0.0", "::"):
        for a in _lan_addresses():
            print(f"  區網:   http://{a}:{args.port}/")
        if not args.token:
            print("  [注意] 已開放區網連線但未設定 --token，同網段任何人都能操作。")
    elif args.host not in ("127.0.0.1", "localhost"):
        print(f"  位址:   http://{args.host}:{args.port}/")
    if frontend is None or not (frontend / "index.html").exists():
        print("  (未提供前端網頁，只有 API)")
    if not args.no_browser and frontend is not None:
        threading.Timer(1.0, lambda: webbrowser.open(local)).start()
    web.run_app(app.app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
