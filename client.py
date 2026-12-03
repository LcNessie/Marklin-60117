#!/usr/bin/env python3
"""Minimal PC-side TCP CAN test client (stdlib only).

Connects to the Raspberry Pi bridge (or directly to a 60117), sends a read-only
CAN Ping (unless --no-ping), and prints decoded 13-byte CAN frames.

Usage:
    python client.py --host 192.168.1.160
    python client.py --host 192.168.1.160 --timeout 5
    python client.py --host 192.168.1.160 --no-ping
    python client.py --host 192.168.1.160 --send 00304711000000000000000000
"""

from __future__ import annotations

import argparse
import select
import socket
import sys
import time

from can_frame import FRAME_LEN, iter_frames, make_ping


def main() -> int:
    parser = argparse.ArgumentParser(description="Send/receive raw Märklin CAN frames over TCP.")
    parser.add_argument("--host", required=True, help="Bridge IP (e.g. 192.168.1.160)")
    parser.add_argument("--port", type=int, default=15731, help="TCP port (default: 15731)")
    parser.add_argument("--no-ping", action="store_true", help="Do not send an initial CAN Ping")
    parser.add_argument(
        "--send",
        help="Optional hex string of a 13-byte CAN frame to send (spaces allowed)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=0.0,
        help="Exit after N seconds (0 = stay open until Ctrl+C)",
    )
    args = parser.parse_args()

    tx_frame: bytes | None = None
    if args.send:
        tx_frame = bytes.fromhex(args.send)
        if len(tx_frame) != FRAME_LEN:
            print(f"ERROR: --send frame must be {FRAME_LEN} bytes, got {len(tx_frame)}", file=sys.stderr)
            return 2
    elif not args.no_ping:
        tx_frame = make_ping()

    print(f"Connecting to {args.host}:{args.port} ...")
    try:
        sock = socket.create_connection((args.host, args.port), timeout=5.0)
    except OSError as exc:
        print(f"Connection failed: {exc}", file=sys.stderr)
        return 1

    with sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setblocking(False)
        print(f"Connected (local {sock.getsockname()})")

        if tx_frame is not None:
            print(f"TX: {tx_frame.hex(' ')}")
            sock.sendall(tx_frame)

        buf = b""
        deadline = (time.monotonic() + args.timeout) if args.timeout > 0 else None
        try:
            while True:
                wait = 0.5
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    wait = min(wait, rem)

                readable, _, _ = select.select([sock], [], [], wait)
                if not readable:
                    continue
                chunk = sock.recv(4096)
                if not chunk:
                    print("Bridge closed connection.")
                    break
                buf += chunk
                frames, buf = iter_frames(buf)
                for f in frames:
                    print(f"RX: {f.raw.hex(' ')}  | {f.describe()}")
        except KeyboardInterrupt:
            print("\nExiting.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
