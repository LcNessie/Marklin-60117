#!/usr/bin/env python3
"""Minimal Märklin 60117 TCP-to-TCP CAN bridge (stdlib only).

Maintains ONE persistent TCP connection upstream to the Märklin 60117
(default 192.168.160.1:15731) so it uses only 1 of the 60117's 4 TCP slots,
and multiplexes 13-byte CAN frames to/from any TCP clients on the home LAN
(default 0.0.0.0:15731).

Usage:
    python3 bridge.py
    python3 bridge.py --marklin-ip 192.168.160.1 --listen-host 192.168.1.160
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import pathlib
import re
import signal
import socket
import subprocess
import sys
import time

from can_frame import FRAME_LEN, CanFrame

BRIDGE_VERSION = "0.2.0"

log = logging.getLogger("bridge")


def _read_iface_info(iface: str) -> dict[str, str | None]:
    """Read Linux interface state, IPv4, and Wi-Fi SSID using stdlib only."""
    info: dict[str, str | None] = {
        "interface": iface,
        "status": "UNKNOWN",
        "ip": None,
        "ssid": None,
    }
    if sys.platform != "linux":
        return info

    oper = pathlib.Path(f"/sys/class/net/{iface}/operstate")
    if oper.exists():
        try:
            raw = oper.read_text(encoding="utf-8", errors="ignore").strip().upper()
            if raw in ("UP", "DOWN", "UNKNOWN"):
                info["status"] = raw
        except OSError:
            pass
    else:
        info["status"] = "DOWN"
        return info

    try:
        out = subprocess.check_output(
            ["ip", "-4", "-o", "addr", "show", "dev", iface],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)", out)
        if m:
            info["ip"] = m.group(1)
    except Exception:
        pass

    if iface.startswith("wl"):
        for cmd, pattern in (
            (["iwgetid", "-r", iface], None),
            (["iw", "dev", iface, "link"], r"^\s*SSID:\s*(.+)$"),
        ):
            try:
                out = subprocess.check_output(
                    cmd, text=True, stderr=subprocess.DEVNULL, timeout=1.5
                )
                if pattern is None:
                    ssid = out.strip()
                else:
                    m = re.search(pattern, out, re.MULTILINE)
                    ssid = m.group(1).strip() if m else ""
                if ssid:
                    info["ssid"] = ssid
                    break
            except Exception:
                continue

    return info


def _tune_socket(
    writer: asyncio.StreamWriter, *, aggressive_keepalive: bool = False
) -> None:
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    if aggressive_keepalive:
        # Detect a powered-off 60117 / dropped wlan0 in ~19s instead of Linux's 2h default
        for opt_name, val in (
            ("TCP_KEEPIDLE", 10),
            ("TCP_KEEPINTVL", 3),
            ("TCP_KEEPCNT", 3),
            ("TCP_USER_TIMEOUT", 10_000),
        ):
            opt = getattr(socket, opt_name, None)
            if opt is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, opt, val)
                except OSError:
                    pass


def _fmt_frame(raw: bytes) -> str:
    try:
        return f"{raw.hex(' ')}  | {CanFrame.from_bytes(raw).describe()}"
    except Exception:
        return raw.hex(" ")


class MarklinTcpBridge:
    def __init__(
        self,
        marklin_ip: str,
        marklin_port: int,
        listen_host: str,
        listen_port: int,
        reconnect_delay: float = 2.0,
        log_frames: bool = True,
        status_port: int = 15732,
        marklin_iface: str = "wlan0",
        home_iface: str = "eth0",
    ) -> None:
        self.marklin_ip = marklin_ip
        self.marklin_port = marklin_port
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.reconnect_delay = reconnect_delay
        self.log_frames = log_frames
        self.status_port = status_port
        self.marklin_iface = marklin_iface
        self.home_iface = home_iface

        self.started_at = time.monotonic()
        self.clients: dict[asyncio.StreamWriter, tuple[str, asyncio.Lock]] = {}
        self.upstream_writer: asyncio.StreamWriter | None = None
        self.upstream_local: str | None = None
        self.upstream_since: float = 0.0
        self.upstream_reconnects: int = 0
        self.frames_from_marklin: int = 0
        self.frames_to_marklin: int = 0
        self._iface_cache_ts: float = 0.0
        self._iface_cache: dict[str, dict[str, str | None]] = {}

        self.upstream_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()

    async def send_to_marklin(
        self, frame: bytes, source_label: str, source_writer: asyncio.StreamWriter
    ) -> None:
        async with self.upstream_lock:
            writer = self.upstream_writer
            if writer is None or writer.is_closing():
                log.warning("Upstream down; dropping frame from %s: %s", source_label, frame.hex(" "))
                return
            try:
                writer.write(frame)
                await writer.drain()
                self.frames_to_marklin += 1
                if self.log_frames:
                    peer_count = sum(1 for w in self.clients if w is not source_writer)
                    suffix = f" (+{peer_count} LAN)" if peer_count else ""
                    log.info("LAN (%s) -> 60117%s: %s", source_label, suffix, _fmt_frame(frame))
            except OSError as exc:
                log.warning("Write to 60117 failed (%s); closing upstream", exc)
                self._close_writer(writer)
                if self.upstream_writer is writer:
                    self.upstream_writer = None
                return

        await self.broadcast_to_clients(frame, exclude=source_writer, log_frame=False)

    async def broadcast_to_clients(
        self,
        frame: bytes,
        *,
        exclude: asyncio.StreamWriter | None = None,
        log_frame: bool = True,
    ) -> None:
        if log_frame and self.log_frames:
            log.info("60117 -> LAN (%d): %s", len(self.clients), _fmt_frame(frame))
        if not self.clients:
            return
        dead: list[asyncio.StreamWriter] = []
        for writer, (label, lock) in list(self.clients.items()):
            if writer is exclude:
                continue
            try:
                async with lock:
                    if writer.is_closing():
                        dead.append(writer)
                        continue
                    writer.write(frame)
                    await asyncio.wait_for(writer.drain(), timeout=2.0)
            except (asyncio.TimeoutError, OSError) as exc:
                log.warning("Write to client %s failed (%s); dropping client", label, exc)
                dead.append(writer)
        for writer in dead:
            self.clients.pop(writer, None)
            self._close_writer(writer)

    async def handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        label = f"{peer[0]}:{peer[1]}" if peer else "unknown"
        _tune_socket(writer)
        self.clients[writer] = (label, asyncio.Lock())
        log.info("Client connected: %s (total=%d)", label, len(self.clients))
        try:
            while not self.stop_event.is_set():
                frame = await reader.readexactly(FRAME_LEN)
                await self.send_to_marklin(frame, label, writer)
        except asyncio.IncompleteReadError as exc:
            if exc.partial:
                log.warning(
                    "Client %s disconnected with %d trailing bytes: %s",
                    label,
                    len(exc.partial),
                    exc.partial.hex(" "),
                )
        except (ConnectionError, OSError) as exc:
            log.warning("Client %s error: %s", label, exc)
        except asyncio.CancelledError:
            pass
        finally:
            self.clients.pop(writer, None)
            self._close_writer(writer)
            log.info("Client disconnected: %s (total=%d)", label, len(self.clients))

    async def upstream_loop(self) -> None:
        while not self.stop_event.is_set():
            writer: asyncio.StreamWriter | None = None
            try:
                log.info("Connecting to 60117 at %s:%d ...", self.marklin_ip, self.marklin_port)
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.marklin_ip, self.marklin_port),
                    timeout=5.0,
                )
                _tune_socket(writer, aggressive_keepalive=True)
                local = writer.get_extra_info("sockname")
                self.upstream_writer = writer
                self.upstream_local = f"{local[0]}:{local[1]}" if local else None
                self.upstream_since = time.monotonic()
                log.info(
                    "Connected to 60117 at %s:%d (local %s)",
                    self.marklin_ip,
                    self.marklin_port,
                    local,
                )

                while not self.stop_event.is_set():
                    frame = await reader.readexactly(FRAME_LEN)
                    self.frames_from_marklin += 1
                    await self.broadcast_to_clients(frame)
            except asyncio.IncompleteReadError as exc:
                log.warning(
                    "60117 closed connection (partial=%d bytes)", len(exc.partial)
                )
            except (asyncio.TimeoutError, ConnectionError, OSError) as exc:
                log.warning("60117 connection error: %s", exc)
            except asyncio.CancelledError:
                break
            finally:
                if self.upstream_writer is writer:
                    self.upstream_writer = None
                    self.upstream_local = None
                    self.upstream_since = 0.0
                if writer is not None:
                    self._close_writer(writer)

            if not self.stop_event.is_set():
                self.upstream_reconnects += 1
                log.info("Reconnecting to 60117 in %.1fs ...", self.reconnect_delay)
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=self.reconnect_delay)
                except asyncio.TimeoutError:
                    pass

    @staticmethod
    def _close_writer(writer: asyncio.StreamWriter) -> None:
        try:
            writer.close()
        except Exception:
            pass

    async def _get_iface_snapshot(self) -> dict[str, dict[str, str | None]]:
        now = time.monotonic()
        if not self._iface_cache or (now - self._iface_cache_ts) >= 5.0:
            m_info, h_info = await asyncio.gather(
                asyncio.to_thread(_read_iface_info, self.marklin_iface),
                asyncio.to_thread(_read_iface_info, self.home_iface),
            )
            self._iface_cache = {
                "marklin": m_info,
                "lan": h_info,
            }
            self._iface_cache_ts = time.monotonic()
        return self._iface_cache

    async def build_status(self) -> dict:
        now = time.monotonic()
        ifaces = await self._get_iface_snapshot()
        m_if = ifaces["marklin"]
        h_if = ifaces["lan"]
        upstream_up = (
            self.upstream_writer is not None and not self.upstream_writer.is_closing()
        )
        client_labels = [label for label, _ in self.clients.values()]
        return {
            "version": BRIDGE_VERSION,
            "uptime_sec": round(now - self.started_at, 1),
            "marklin": {
                "interface": m_if["interface"],
                "status": m_if["status"],
                "ip": m_if["ip"],
                "ssid": m_if["ssid"],
                "target_ip": self.marklin_ip,
                "target_port": self.marklin_port,
                "upstream_connected": upstream_up,
                "upstream_local": self.upstream_local,
                "upstream_uptime_sec": round(now - self.upstream_since, 1) if upstream_up and self.upstream_since else 0.0,
                "reconnects": self.upstream_reconnects,
                "frames_rx": self.frames_from_marklin,
                "frames_tx": self.frames_to_marklin,
            },
            "lan": {
                "interface": h_if["interface"],
                "status": h_if["status"],
                "ip": h_if["ip"],
                "listen_host": self.listen_host,
                "listen_port": self.listen_port,
                "client_count": len(client_labels),
                "clients": client_labels,
            },
        }

    async def handle_status_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            req_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            if not req_line:
                return
            # Drain remaining request headers (capped)
            for _ in range(32):
                line = await asyncio.wait_for(reader.readline(), timeout=1.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
            parts = req_line.decode("ascii", errors="replace").split()
            path = parts[1] if len(parts) >= 2 else "/"
            if path not in ("/", "/status", "/status.json"):
                body = b'{"error":"not found"}\n'
                status_line = "HTTP/1.1 404 Not Found"
            else:
                payload = await self.build_status()
                body = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
                status_line = "HTTP/1.1 200 OK"
            header = (
                f"{status_line}\r\n"
                f"Content-Type: application/json; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Access-Control-Allow-Origin: *\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(header + body)
            await writer.drain()
        except Exception:
            pass
        finally:
            self._close_writer(writer)

    async def run(self) -> None:
        server = await asyncio.start_server(
            self.handle_client,
            host=self.listen_host,
            port=self.listen_port,
            reuse_address=True,
        )
        addrs = ", ".join(str(s.getsockname()) for s in (server.sockets or []))
        log.info("Listening for LAN TCP clients on %s", addrs)

        status_server: asyncio.Server | None = None
        if self.status_port > 0:
            status_server = await asyncio.start_server(
                self.handle_status_http,
                host=self.listen_host,
                port=self.status_port,
                reuse_address=True,
            )
            s_addrs = ", ".join(str(s.getsockname()) for s in (status_server.sockets or []))
            log.info("Serving HTTP JSON /status on %s", s_addrs)

        upstream_task = asyncio.create_task(self.upstream_loop())
        try:
            await self.stop_event.wait()
        finally:
            log.info("Shutting down bridge ...")
            upstream_task.cancel()
            server.close()
            if status_server is not None:
                status_server.close()
            for writer in list(self.clients.keys()):
                self._close_writer(writer)
            self.clients.clear()
            if self.upstream_writer is not None:
                self._close_writer(self.upstream_writer)
            await asyncio.gather(upstream_task, return_exceptions=True)
            await server.wait_closed()
            if status_server is not None:
                await status_server.wait_closed()


def main() -> int:
    parser = argparse.ArgumentParser(description="Minimal Märklin 60117 TCP CAN bridge.")
    parser.add_argument(
        "--marklin-ip",
        default="192.168.160.1",
        help="Märklin 60117 IP address (default: 192.168.160.1)",
    )
    parser.add_argument(
        "--marklin-port",
        type=int,
        default=15731,
        help="Märklin 60117 TCP port (default: 15731)",
    )
    parser.add_argument(
        "--listen-host",
        default="0.0.0.0",
        help="Local IP to listen on for LAN clients (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--listen-port",
        type=int,
        default=15731,
        help="Local TCP port for LAN clients (default: 15731)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Do not log every individual CAN frame",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Write rotating logs to a file (e.g. /run/marklin-bridge/bridge.log in RAM)",
    )
    parser.add_argument(
        "--log-max-bytes",
        type=int,
        default=1_048_576,
        help="Max size in bytes per log file before rotating (default: 1048576, keeps 1 backup)",
    )
    parser.add_argument(
        "--status-port",
        type=int,
        default=15732,
        help="HTTP JSON /status port for bridge health (default: 15732, 0 to disable)",
    )
    parser.add_argument(
        "--marklin-iface",
        default="wlan0",
        help="Pi network interface facing the 60117 (default: wlan0)",
    )
    parser.add_argument(
        "--home-iface",
        default="eth0",
        help="Pi network interface facing the home LAN (default: eth0)",
    )
    args = parser.parse_args()

    handlers: list[logging.Handler] | None = None
    datefmt = "%H:%M:%S"
    if args.log_file:
        handlers = [
            logging.handlers.RotatingFileHandler(
                args.log_file,
                maxBytes=args.log_max_bytes,
                backupCount=1,
                encoding="utf-8",
            )
        ]
        datefmt = "%Y-%m-%d %H:%M:%S"

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt=datefmt,
        handlers=handlers,
    )

    bridge = MarklinTcpBridge(
        marklin_ip=args.marklin_ip,
        marklin_port=args.marklin_port,
        listen_host=args.listen_host,
        listen_port=args.listen_port,
        log_frames=not args.quiet,
        status_port=args.status_port,
        marklin_iface=args.marklin_iface,
        home_iface=args.home_iface,
    )

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, bridge.stop_event.set)
            except NotImplementedError:
                # Windows event loop does not implement add_signal_handler
                pass
        await bridge.run()

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
