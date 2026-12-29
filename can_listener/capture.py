"""Capture engine: one reader thread per CAN port, merged into a single
time-ordered stream.

Every frame becomes a compact tuple (see ``Record``) so that a few million
frames fit in memory.  Frames from all ports are put into a re-order buffer
(a heap keyed on the aligned timestamp) and are released only once they are
older than ``reorder_delay`` seconds, so that the merged stream comes out in
time order even though the ports are read by independent threads.
"""

from __future__ import annotations

import csv
import heapq
import itertools
import logging
import os
import random
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable

import can
from can.util import len2dlc

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Record layout
# ---------------------------------------------------------------------------
# (seq, ts, port, hw_ts, arbitration_id, flags, data_bytes)
#   seq    : global sequence number in merged (time) order, 1-based
#   ts     : timestamp in UNIX seconds on the common (host) clock
#   port   : CAN port number (as configured by the user)
#   hw_ts  : timestamp as reported by the interface/driver (raw)
#   flags  : bit field, see FLAG_*
Record = tuple

FLAG_EXT = 0x01
FLAG_FD = 0x02
FLAG_BRS = 0x04
FLAG_ESI = 0x08
FLAG_RTR = 0x10
FLAG_ERR = 0x20

INTERFACES = {
    "slcan": "CANable (slcan 韌體, COM/tty)",
    "pcan": "PEAK PCAN-USB / PCAN-USB FD",
    "gs_usb": "CANable (candleLight 韌體, gs_usb)",
    "socketcan": "Linux SocketCAN (can0 ...)",
    "demo": "Demo 模擬 (無硬體)",
}


def flags_of(msg: can.Message) -> int:
    f = 0
    if msg.is_extended_id:
        f |= FLAG_EXT
    if msg.is_fd:
        f |= FLAG_FD
    if msg.bitrate_switch:
        f |= FLAG_BRS
    if msg.error_state_indicator:
        f |= FLAG_ESI
    if msg.is_remote_frame:
        f |= FLAG_RTR
    if msg.is_error_frame:
        f |= FLAG_ERR
    return f


def frame_type(flags: int) -> str:
    if flags & FLAG_ERR:
        return "ERR"
    if flags & FLAG_RTR:
        return "RTR"
    if flags & FLAG_FD:
        return "FD+BRS" if flags & FLAG_BRS else "FD"
    return "CAN"


def format_time(ts: float, mode: str) -> str:
    if mode == "datetime":
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")
    return f"{ts:.6f}"


def format_id(arb_id: int, flags: int) -> str:
    return f"{arb_id:08X}" if flags & FLAG_EXT else f"{arb_id:03X}"


# ---------------------------------------------------------------------------
# Channel configuration
# ---------------------------------------------------------------------------
@dataclass
class ChannelConfig:
    port: int
    interface: str
    channel: str
    name: str = ""
    bitrate: int = 500_000
    fd: bool = False
    data_bitrate: int = 2_000_000
    sample_point: float = 80.0
    data_sample_point: float = 80.0
    listen_only: bool = True
    tty_baudrate: int = 115200      # slcan only
    f_clock: int = 80_000_000       # pcan FD only

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ChannelConfig":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d and d[k] is not None and d[k] != ""}
        cfg = cls(**known)
        cfg.port = int(cfg.port)
        cfg.bitrate = int(cfg.bitrate)
        cfg.data_bitrate = int(cfg.data_bitrate)
        cfg.tty_baudrate = int(cfg.tty_baudrate)
        cfg.f_clock = int(cfg.f_clock)
        cfg.sample_point = float(cfg.sample_point)
        cfg.data_sample_point = float(cfg.data_sample_point)
        cfg.fd = bool(cfg.fd)
        cfg.listen_only = bool(cfg.listen_only)
        if not cfg.name:
            cfg.name = f"CAN{cfg.port}"
        if cfg.interface not in INTERFACES:
            raise ValueError(f"不支援的介面: {cfg.interface}")
        return cfg


def open_bus(cfg: ChannelConfig) -> can.BusABC:
    """Open a python-can bus for the given configuration."""
    if cfg.interface == "slcan":
        kw: dict[str, Any] = dict(
            interface="slcan",
            channel=cfg.channel,
            tty_baudrate=cfg.tty_baudrate,
            listen_only=cfg.listen_only,
        )
        if cfg.fd:
            # CANable 2.0 slcan firmware: nominal bitrate + Y2/Y5 data bitrate
            kw["timing"] = can.BitTimingFd.from_sample_point(
                f_clock=80_000_000,
                nom_bitrate=cfg.bitrate,
                nom_sample_point=cfg.sample_point,
                data_bitrate=cfg.data_bitrate,
                data_sample_point=cfg.data_sample_point,
            )
        else:
            kw["bitrate"] = cfg.bitrate
        return can.Bus(**kw)

    if cfg.interface == "pcan":
        kw = dict(interface="pcan", channel=cfg.channel or "PCAN_USBBUS1",
                  listen_only=cfg.listen_only)
        if cfg.fd:
            kw["timing"] = can.BitTimingFd.from_sample_point(
                f_clock=cfg.f_clock,
                nom_bitrate=cfg.bitrate,
                nom_sample_point=cfg.sample_point,
                data_bitrate=cfg.data_bitrate,
                data_sample_point=cfg.data_sample_point,
            )
        else:
            kw["bitrate"] = cfg.bitrate
        return can.Bus(**kw)

    if cfg.interface == "gs_usb":
        # channel = device index (0, 1, ...) ; bus/address may be given as "bus:address"
        kw = dict(interface="gs_usb", bitrate=cfg.bitrate)
        ch = (cfg.channel or "0").strip()
        if ":" in ch:
            b, a = ch.split(":", 1)
            kw.update(channel=0, bus=int(b), address=int(a))
        else:
            kw.update(channel=0, index=int(ch))
        return can.Bus(**kw)

    if cfg.interface == "socketcan":
        # bitrate is configured with `ip link`; FD frames are received when the
        # interface is set up with `fd on`.
        return can.Bus(interface="socketcan", channel=cfg.channel or "can0", fd=cfg.fd)

    if cfg.interface == "demo":
        return can.Bus(interface="virtual", channel=f"demo-{cfg.channel or 'bus'}",
                       receive_own_messages=False)

    raise ValueError(f"不支援的介面: {cfg.interface}")


# ---------------------------------------------------------------------------
# Demo traffic generator (simulates a firmware update over CAN)
# ---------------------------------------------------------------------------
class DemoTraffic(threading.Thread):
    """Writes FW-update-like traffic to a python-can virtual bus.

    Host -> MCU on 0x7E0 (CAN-FD, 64 byte blocks), MCU -> host ACK on 0x7E8,
    a periodic heartbeat on 0x100 and, once in a while, a missing ACK and an
    error frame, which is what a sporadic failure might look like.
    """

    def __init__(self, channel: str, fd: bool):
        super().__init__(daemon=True, name=f"demo-{channel}")
        self.bus = can.Bus(interface="virtual", channel=f"demo-{channel}",
                           receive_own_messages=False)
        self.fd = fd
        self.stop_event = threading.Event()

    def run(self) -> None:
        rnd = random.Random()
        block = 0
        last_hb = 0.0
        size = 64 if self.fd else 8
        try:
            while not self.stop_event.is_set():
                now = time.time()
                if now - last_hb > 0.1:
                    last_hb = now
                    self.bus.send(can.Message(arbitration_id=0x100, data=[block & 0xFF, 0x01, 0, 0],
                                              is_extended_id=False))
                payload = bytes([(block >> 8) & 0xFF, block & 0xFF]) + bytes(
                    rnd.getrandbits(8) for _ in range(size - 2))
                self.bus.send(can.Message(arbitration_id=0x7E0, data=payload, is_fd=self.fd,
                                          bitrate_switch=self.fd, is_extended_id=False))
                time.sleep(0.004)
                if rnd.random() < 0.003:
                    # sporadic failure: no ACK, error frame, then retry
                    self.bus.send(can.Message(is_error_frame=True, arbitration_id=0x20000004,
                                              data=bytes(8), is_extended_id=True))
                    time.sleep(0.05)
                    continue
                self.bus.send(can.Message(arbitration_id=0x7E8, data=[0x76, (block >> 8) & 0xFF,
                                                                       block & 0xFF, 0x00],
                                          is_extended_id=False))
                block = (block + 1) & 0xFFFF
                time.sleep(0.004)
        except Exception:  # pragma: no cover - demo only
            log.exception("demo generator stopped")
        finally:
            self.bus.shutdown()

    def stop(self) -> None:
        self.stop_event.set()


# ---------------------------------------------------------------------------
# Clock alignment
# ---------------------------------------------------------------------------
class ClockAligner:
    """Maps the driver timestamps of one port onto the host clock.

    Each driver uses its own time base (PCAN: hardware µs counter, slcan: host
    time on reception, gs_usb: device counter...).  The offset between driver
    time and host time is estimated as the *smallest* (host_rx - hw_ts) seen,
    which is the reception with the least latency.  The estimate is allowed to
    creep upward slowly so that crystal drift is followed.  This keeps the
    hardware's relative precision while putting all ports on one clock.
    """

    DRIFT_GAIN = 0.0005

    def __init__(self) -> None:
        self.offset: float | None = None
        self.last = 0.0

    def __call__(self, hw_ts: float, host_ts: float) -> float:
        d = host_ts - hw_ts
        if self.offset is None or d < self.offset or abs(d - self.offset) > 5.0:
            self.offset = d
        else:
            self.offset += (d - self.offset) * self.DRIFT_GAIN
        ts = hw_ts + self.offset
        if ts < self.last:          # keep each port monotonic
            ts = self.last
        self.last = ts
        return ts


# ---------------------------------------------------------------------------
# Per-port reader
# ---------------------------------------------------------------------------
@dataclass
class ChannelStats:
    state: str = "idle"          # idle / opening / running / error / stopped
    error: str = ""
    frames: int = 0
    error_frames: int = 0
    fd_frames: int = 0
    fps: float = 0.0
    last_rx: float = 0.0


class ChannelReader(threading.Thread):
    def __init__(self, cfg: ChannelConfig, sink: Callable[[tuple], None], ts_source: str):
        super().__init__(daemon=True, name=f"reader-{cfg.port}")
        self.cfg = cfg
        self.sink = sink
        self.ts_source = ts_source
        self.stats = ChannelStats()
        self.stop_event = threading.Event()
        self.bus: can.BusABC | None = None
        self._aligner = ClockAligner()

    def run(self) -> None:
        st = self.stats
        st.state = "opening"
        try:
            self.bus = open_bus(self.cfg)
        except Exception as e:  # noqa: BLE001
            st.state = "error"
            st.error = f"{type(e).__name__}: {e}"
            log.error("port %s open failed: %s", self.cfg.port, st.error)
            return
        st.state = "running"
        port = self.cfg.port
        use_host = self.ts_source == "host"
        win_start, win_count = time.time(), 0
        try:
            while not self.stop_event.is_set():
                try:
                    msg = self.bus.recv(0.2)
                except can.CanError as e:
                    st.error = f"{type(e).__name__}: {e}"
                    log.warning("port %s recv error: %s", port, e)
                    time.sleep(0.05)
                    continue
                now = time.time()
                if msg is not None:
                    hw = msg.timestamp or now
                    ts = now if use_host else self._aligner(hw, now)
                    flags = flags_of(msg)
                    self.sink((ts, port, hw, msg.arbitration_id, flags, bytes(msg.data)))
                    st.frames += 1
                    win_count += 1
                    st.last_rx = now
                    if flags & FLAG_ERR:
                        st.error_frames += 1
                    if flags & FLAG_FD:
                        st.fd_frames += 1
                if now - win_start >= 1.0:
                    st.fps = win_count / (now - win_start)
                    win_start, win_count = now, 0
        except Exception as e:  # noqa: BLE001
            st.state = "error"
            st.error = f"{type(e).__name__}: {e}"
            log.exception("port %s reader crashed", port)
        finally:
            try:
                self.bus.shutdown()
            except Exception:  # noqa: BLE001
                pass
            if st.state == "running":
                st.state = "stopped"
            st.fps = 0.0

    def stop(self) -> None:
        self.stop_event.set()


# ---------------------------------------------------------------------------
# Session: all ports + merge
# ---------------------------------------------------------------------------
CSV_HEADER = ["No", "Time", "Port", "Name", "ID", "IDE", "Type", "DLC", "Len", "Data", "HW_Timestamp"]


def csv_row(rec: Record, time_mode: str, names: dict[int, str]) -> list[str]:
    seq, ts, port, hw, arb, flags, data = rec
    return [
        str(seq),
        format_time(ts, time_mode),
        str(port),
        names.get(port, f"CAN{port}"),
        format_id(arb, flags),
        "EXT" if flags & FLAG_EXT else "STD",
        frame_type(flags),
        str(len2dlc(len(data))),
        str(len(data)),
        data.hex(" ").upper(),
        f"{hw:.6f}",
    ]


@dataclass
class SessionOptions:
    ts_source: str = "aligned"       # aligned | host
    reorder_ms: int = 300
    max_records: int = 3_000_000
    autosave: bool = True
    log_dir: str = "logs"


class CaptureSession:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.heap: list[tuple] = []
        self.records: deque[Record] = deque(maxlen=SessionOptions.max_records)
        self.readers: list[ChannelReader] = []
        self.demos: list[DemoTraffic] = []
        self.options = SessionOptions()
        self.running = False
        self.started_at: float | None = None
        self.stopped_at: float | None = None
        self.names: dict[int, str] = {}
        self.channels: list[ChannelConfig] = []
        self._seq = itertools.count(1)
        self._tiebreak = itertools.count()
        self._last_released = 0.0
        self.late_frames = 0
        self.dropped = 0
        self._log_file = None
        self._log_writer = None
        self.log_path: str | None = None

    # -- called from reader threads --------------------------------------
    def _sink(self, item: tuple) -> None:
        with self.lock:
            heapq.heappush(self.heap, (item[0], next(self._tiebreak), item))

    # -- lifecycle ---------------------------------------------------------
    def start(self, channels: Iterable[ChannelConfig], options: SessionOptions) -> None:
        if self.running:
            raise RuntimeError("擷取已在執行中")
        channels = list(channels)
        if not channels:
            raise ValueError("請至少設定一個 CAN Port")
        ports = [c.port for c in channels]
        if len(set(ports)) != len(ports):
            raise ValueError("CAN Port 編號重複")
        self.clear()
        self.options = options
        if self.records.maxlen != options.max_records:
            self.records = deque(maxlen=options.max_records)
        self.channels = channels
        self.names = {c.port: c.name for c in channels}
        self.started_at = time.time()
        self.stopped_at = None
        if options.autosave:
            os.makedirs(options.log_dir, exist_ok=True)
            stamp = datetime.fromtimestamp(self.started_at).strftime("%Y%m%d_%H%M%S")
            self.log_path = os.path.abspath(os.path.join(options.log_dir, f"capture_{stamp}.csv"))
            self._log_file = open(self.log_path, "w", newline="", encoding="utf-8-sig")
            self._log_writer = csv.writer(self._log_file)
            self._log_writer.writerow(["UNIX_Time", "DateTime"] + CSV_HEADER[2:] + ["No"])

        demo_started: set[str] = set()
        for cfg in channels:
            if cfg.interface == "demo" and cfg.channel not in demo_started:
                demo_started.add(cfg.channel)
                d = DemoTraffic(cfg.channel or "bus", cfg.fd)
                self.demos.append(d)
        for cfg in channels:
            r = ChannelReader(cfg, self._sink, options.ts_source)
            self.readers.append(r)
            r.start()
        if self.demos:
            time.sleep(0.2)  # let the virtual buses attach before traffic begins
            for d in self.demos:
                d.start()
        self.running = True

    def stop(self) -> list[Record]:
        if not self.running:
            return []
        for d in self.demos:
            d.stop()
        for r in self.readers:
            r.stop()
        for r in self.readers:
            r.join(timeout=3)
        for d in self.demos:
            d.join(timeout=1)
        self.demos.clear()
        self.running = False
        self.stopped_at = time.time()
        flushed = self.release(flush=True)
        if self._log_file:
            self._log_file.close()
            self._log_file = None
            self._log_writer = None
        return flushed

    def clear(self) -> None:
        with self.lock:
            self.heap.clear()
            self.records.clear()
            self._seq = itertools.count(1)
            self._last_released = 0.0
            self.late_frames = 0
            self.dropped = 0
        if not self.running:
            self.readers = []

    # -- merge -------------------------------------------------------------
    def release(self, flush: bool = False) -> list[Record]:
        """Move frames older than the re-order window into the record store."""
        limit = float("inf") if flush else time.time() - self.options.reorder_ms / 1000.0
        out: list[Record] = []
        with self.lock:
            heap = self.heap
            while heap and heap[0][0] <= limit:
                _, _, (ts, port, hw, arb, flags, data) = heapq.heappop(heap)
                if ts < self._last_released:
                    self.late_frames += 1
                else:
                    self._last_released = ts
                rec = (next(self._seq), ts, port, hw, arb, flags, data)
                if len(self.records) == self.records.maxlen:
                    self.dropped += 1
                self.records.append(rec)
                out.append(rec)
        if out and self._log_writer:
            w = self._log_writer
            for rec in out:
                row = csv_row(rec, "unix", self.names)
                w.writerow([row[1], format_time(rec[1], "datetime")] + row[2:] + [row[0]])
            self._log_file.flush()
        return out

    # -- queries -----------------------------------------------------------
    def snapshot(self) -> list[Record]:
        with self.lock:
            return list(self.records)

    def tail(self, n: int) -> list[Record]:
        with self.lock:
            if n >= len(self.records):
                return list(self.records)
            return list(itertools.islice(self.records, len(self.records) - n, None))

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "started_at": self.started_at,
            "stopped_at": self.stopped_at,
            "records": len(self.records),
            "pending": len(self.heap),
            "late_frames": self.late_frames,
            "dropped": self.dropped,
            "log_path": self.log_path,
            "options": asdict(self.options),
            "channels": [
                {**asdict(r.cfg), **asdict(r.stats)} for r in self.readers
            ],
        }


def scan_devices() -> list[dict[str, Any]]:
    """Best-effort discovery of attached interfaces."""
    found: list[dict[str, Any]] = []
    try:
        from serial.tools import list_ports

        for p in list_ports.comports():
            vidpid = f"{p.vid:04X}:{p.pid:04X}" if p.vid is not None else ""
            likely = vidpid in ("16D0:117E", "AD50:60C4") or "canable" in (p.description or "").lower()
            found.append({
                "interface": "slcan",
                "channel": p.device,
                "description": f"{p.description or ''} {vidpid}".strip(),
                "likely": likely,
            })
    except Exception as e:  # noqa: BLE001
        log.debug("serial scan failed: %s", e)
    import platform

    ifaces = ["pcan", "gs_usb"] + (["socketcan"] if platform.system() == "Linux" else [])
    quiet = logging.getLogger("can")
    old_level = quiet.level
    quiet.setLevel(logging.CRITICAL)        # discovery failures are expected
    for iface in ifaces:
        try:
            for c in can.detect_available_configs(interfaces=[iface]):
                found.append({
                    "interface": iface,
                    "channel": str(c.get("channel", "")),
                    "description": ("CAN-FD " if c.get("supports_fd") else "") + iface,
                    "likely": True,
                })
        except Exception as e:  # noqa: BLE001
            log.debug("%s scan failed: %s", iface, e)
    quiet.setLevel(old_level)
    return found
