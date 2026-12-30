"""Backend server: REST API + WebSocket live stream.

The browser front end (``frontend/``) talks to this server only through:

    GET  /api/info            server name / version / whether a token is needed
    GET  /api/interfaces      supported interface types
    GET  /api/devices         scan for attached CANable / PCAN devices
    GET  /api/status          capture state and per-port statistics
    POST /api/start           {"channels": [...], "options": {...}}
    POST /api/stop
    POST /api/clear
    GET  /api/export.csv      ?time=unix|datetime&ports=1,2&ids=7E0,7E8
    WS   /ws                  pushes {"type": "frames"|"status"|"reset", ...}

The front end may be served by this server (default) or from anywhere else;
CORS is enabled so a page on another origin can use the API.  When a token is
configured every /api and /ws request must carry it, either as the header
``Authorization: Bearer <token>`` or as the query parameter ``?token=<token>``.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
import weakref
from datetime import datetime
from pathlib import Path

import hmac
import platform
import socket

from aiohttp import WSMsgType, web

from . import __version__

from .capture import (
    CSV_HEADER,
    INTERFACES,
    CaptureSession,
    ChannelConfig,
    SessionOptions,
    csv_row,
    scan_devices,
)

log = logging.getLogger(__name__)
DEFAULT_FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
LIVE_TAIL = 20_000          # rows sent to a browser when it connects


def rec_to_wire(rec) -> list:
    seq, ts, port, hw, arb, flags, data = rec
    return [seq, round(ts, 6), port, arb, flags, data.hex()]


class App:
    def __init__(self, log_dir: str = "logs", frontend_dir: Path | None = DEFAULT_FRONTEND,
                 token: str = "", cors_origins: str = "*") -> None:
        self.session = CaptureSession()
        self.log_dir = log_dir
        self.token = token
        self.cors_origins = {o.strip() for o in cors_origins.split(",") if o.strip()}
        self.frontend_dir = Path(frontend_dir) if frontend_dir else None
        self.sockets: weakref.WeakSet[web.WebSocketResponse] = weakref.WeakSet()
        self.app = web.Application(middlewares=[self._cors_mw, self._auth_mw])
        r = self.app.router
        r.add_get("/api/info", self.info)
        r.add_get("/api/interfaces", self.interfaces)
        r.add_get("/api/devices", self.devices)
        r.add_get("/api/status", self.status)
        r.add_post("/api/start", self.start)
        r.add_post("/api/stop", self.stop)
        r.add_post("/api/clear", self.clear)
        r.add_get("/api/export.csv", self.export_csv)
        r.add_get("/ws", self.ws)
        r.add_route("OPTIONS", "/{tail:.*}", self.preflight)
        if self.frontend_dir and (self.frontend_dir / "index.html").exists():
            r.add_get("/", self.index)
            r.add_static("/", self.frontend_dir)
        else:
            r.add_get("/", self.no_frontend)
        self.app.on_startup.append(self._on_startup)
        self.app.on_shutdown.append(self._on_shutdown)

    # -- middlewares ----------------------------------------------------------
    @web.middleware
    async def _cors_mw(self, request: web.Request, handler):
        if request.method == "OPTIONS":
            resp = await self.preflight(request)
        else:
            try:
                resp = await handler(request)
            except web.HTTPException as e:
                resp = e
        origin = request.headers.get("Origin")
        if origin and ("*" in self.cors_origins or origin in self.cors_origins):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["Access-Control-Expose-Headers"] = "Content-Disposition"
        return resp

    @web.middleware
    async def _auth_mw(self, request: web.Request, handler):
        path = request.path
        protected = path.startswith("/api/") or path == "/ws"
        if self.token and protected and path != "/api/info" and request.method != "OPTIONS":
            given = request.query.get("token", "")
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                given = auth[7:]
            if not hmac.compare_digest(given.encode(), self.token.encode()):
                return web.json_response({"ok": False, "error": "需要正確的存取權杖 (token)"}, status=401)
        return await handler(request)

    async def preflight(self, request: web.Request) -> web.Response:
        return web.Response(status=204)

    # -- background pump ------------------------------------------------------
    async def _on_startup(self, app: web.Application) -> None:
        self._pump_task = asyncio.create_task(self._pump())

    async def _on_shutdown(self, app: web.Application) -> None:
        self._pump_task.cancel()
        await asyncio.to_thread(self.session.stop)
        for ws in list(self.sockets):
            await ws.close()

    async def _pump(self) -> None:
        last_status = 0.0
        while True:
            await asyncio.sleep(0.1)
            try:
                if self.session.running:
                    recs = self.session.release()
                    if recs:
                        await self._broadcast({"type": "frames", "rows": [rec_to_wire(r) for r in recs]})
                now = time.time()
                if now - last_status >= 1.0:
                    last_status = now
                    await self._broadcast({"type": "status", "status": self.session.status()})
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("pump error")

    async def _broadcast(self, payload: dict) -> None:
        if not self.sockets:
            return
        text = json.dumps(payload, separators=(",", ":"))
        for ws in list(self.sockets):
            try:
                await ws.send_str(text)
            except Exception:  # noqa: BLE001
                self.sockets.discard(ws)

    # -- handlers -------------------------------------------------------------
    async def index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(self.frontend_dir / "index.html")

    async def no_frontend(self, request: web.Request) -> web.Response:
        return web.Response(text="CAN Listener backend is running. API: /api/info", content_type="text/plain")

    async def info(self, request: web.Request) -> web.Response:
        return web.json_response({
            "name": "CAN Listener",
            "version": __version__,
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "auth_required": bool(self.token),
        })

    async def interfaces(self, request: web.Request) -> web.Response:
        return web.json_response(INTERFACES)

    async def devices(self, request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(scan_devices))

    async def status(self, request: web.Request) -> web.Response:
        return web.json_response(self.session.status())

    async def start(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            channels = [ChannelConfig.from_dict(c) for c in body.get("channels", [])]
            o = body.get("options", {})
            opts = SessionOptions(
                ts_source=o.get("ts_source", "aligned"),
                reorder_ms=int(o.get("reorder_ms", 300)),
                max_records=int(o.get("max_records", 3_000_000)),
                autosave=bool(o.get("autosave", True)),
                log_dir=self.log_dir,
            )
            await asyncio.to_thread(self.session.start, channels, opts)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        await self._broadcast({"type": "reset"})
        return web.json_response({"ok": True, "status": self.session.status()})

    async def stop(self, request: web.Request) -> web.Response:
        # frames still in the re-order buffer are flushed and sent out as well
        recs = await asyncio.to_thread(self.session.stop)
        if recs:
            await self._broadcast({"type": "frames", "rows": [rec_to_wire(r) for r in recs]})
        await self._broadcast({"type": "status", "status": self.session.status()})
        return web.json_response({"ok": True, "status": self.session.status()})

    async def clear(self, request: web.Request) -> web.Response:
        self.session.clear()
        await self._broadcast({"type": "reset"})
        return web.json_response({"ok": True})

    async def export_csv(self, request: web.Request) -> web.StreamResponse:
        q = request.query
        time_mode = q.get("time", "datetime")
        ports = {int(p) for p in q.get("ports", "").split(",") if p.strip()}
        id_filter = _parse_ids(q.get("ids", ""))
        recs = await asyncio.to_thread(self.session.snapshot)
        recs.sort(key=lambda r: (r[1], r[0]))          # strict time order

        stamp = datetime.fromtimestamp(self.session.started_at or time.time()).strftime("%Y%m%d_%H%M%S")
        resp = web.StreamResponse(headers={
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": f'attachment; filename="can_log_{stamp}.csv"',
        })
        await resp.prepare(request)
        buf = io.StringIO()
        w = csv.writer(buf)
        header = list(CSV_HEADER)
        header[1] = "UNIX_Time" if time_mode == "unix" else "DateTime"
        buf.write("\ufeff")                              # Excel friendly UTF-8
        w.writerow(header)
        n = 0
        names = self.session.names
        for rec in recs:
            if ports and rec[2] not in ports:
                continue
            if id_filter and rec[4] not in id_filter:
                continue
            n += 1
            row = csv_row(rec, time_mode, names)
            row[0] = str(n)
            w.writerow(row)
            if buf.tell() > 1 << 20:
                await resp.write(buf.getvalue().encode("utf-8"))
                buf.seek(0)
                buf.truncate()
        await resp.write(buf.getvalue().encode("utf-8"))
        await resp.write_eof()
        return resp

    async def ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=0)
        await ws.prepare(request)
        await ws.send_str(json.dumps({"type": "status", "status": self.session.status()}))
        tail = self.session.tail(LIVE_TAIL)
        await ws.send_str(json.dumps({"type": "frames", "initial": True,
                                      "rows": [rec_to_wire(r) for r in tail]}))
        self.sockets.add(ws)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.sockets.discard(ws)
        return ws


def _parse_ids(text: str) -> set[int]:
    out: set[int] = set()
    for part in text.replace(" ", ",").split(","):
        part = part.strip()
        if part:
            out.add(int(part, 16))
    return out
