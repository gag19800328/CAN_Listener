"""Entry point:  python -m can_listener [--host 127.0.0.1] [--port 8765]"""

from __future__ import annotations

import argparse
import logging
import threading
import webbrowser

from aiohttp import web

from .server import App


def main() -> None:
    ap = argparse.ArgumentParser(description="CAN / CAN-FD 多埠監聽工具 (Web UI)")
    ap.add_argument("--host", default="127.0.0.1", help="監聽位址 (預設 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8765, help="HTTP 埠號 (預設 8765)")
    ap.add_argument("--log-dir", default="logs", help="自動存檔目錄 (預設 ./logs)")
    ap.add_argument("--no-browser", action="store_true", help="啟動時不要自動開啟瀏覽器")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}/"
    print(f"CAN Listener 已啟動: {url}  (Ctrl+C 結束)")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    web.run_app(App(log_dir=args.log_dir).app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
