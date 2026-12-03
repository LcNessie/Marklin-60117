#!/usr/bin/env python3
"""Step 0 diagnostic probe for the Märklin 60117 WLAN-Box (stdlib only).

Run this directly on the Raspberry Pi to find out:
1. Whether Linux routes 192.168.160.1 out the right interface (wlan0 vs eth0)
2. Whether the 60117 responds to ICMP ping and HTTP (port 80)
3. Which TCP ports are open (especially TCP 15731) and whether TCP CAN Ping gets a reply
4. Whether UDP 15731 -> 15730 (unicast, broadcast, or ephemeral port) gets a reply
5. What packets arrive when you press STOP / GO on your controller

Usage:
    python3 probe.py
    python3 probe.py --ip 192.168.160.1 --listen 8
"""

from __future__ import annotations

import argparse
import ipaddress
import platform
import select
import socket
import subprocess
import sys
import time

from can_frame import FRAME_LEN, iter_frames, make_ping

PORTS_TO_CHECK = [80, 443, 15471, 15730, 15731, 15732]


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def run_cmd(cmd: list[str], timeout: float = 4.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout + proc.stderr).strip()
        return out or f"(exit {proc.returncode}, no output)"
    except FileNotFoundError:
        return f"(command not found: {cmd[0]})"
    except subprocess.TimeoutExpired:
        return f"(timed out after {timeout}s)"


def check_network_and_routing(target_ip: str) -> None:
    section("1. Local interfaces & routing")
    if platform.system() == "Linux":
        print("-- ip -4 -br addr --")
        print(run_cmd(["ip", "-4", "-br", "addr"]))
        print(f"-- ip route get {target_ip} --")
        print(run_cmd(["ip", "route", "get", target_ip]))
        print("-- ip route --")
        print(run_cmd(["ip", "route"]))
        print("-- listeners on 15730/15731 (ss -tulnp) --")
        ss_out = run_cmd(["ss", "-tulnp"])
        matches = [
            line
            for line in ss_out.splitlines()
            if "15730" in line or "15731" in line or line.startswith("Netid")
        ]
        print("\n".join(matches) if len(matches) > 1 else "(nothing bound to 15730 or 15731)")
    else:
        print(f"(OS is {platform.system()}; skipping Linux ip/ss checks)")


def check_icmp_and_http(target_ip: str) -> None:
    section("2. Basic reachability (ICMP ping + HTTP port 80)")
    if platform.system() == "Windows":
        ping_cmd = ["ping", "-n", "2", "-w", "1000", target_ip]
    else:
        ping_cmd = ["ping", "-c", "2", "-W", "1", target_ip]
    print(run_cmd(ping_cmd, timeout=5.0))

    print(f"\n-- HTTP GET http://{target_ip}:80/ --")
    try:
        with socket.create_connection((target_ip, 80), timeout=2.0) as s:
            s.settimeout(2.0)
            s.sendall(f"GET / HTTP/1.0\r\nHost: {target_ip}\r\n\r\n".encode("ascii"))
            resp = s.recv(512).decode("utf-8", errors="replace")
            first_lines = "\n".join(resp.splitlines()[:6])
            print(f"HTTP OPEN:\n{first_lines}")
    except OSError as exc:
        print(f"HTTP failed: {exc}")


def scan_tcp_ports(target_ip: str) -> list[int]:
    section("3. TCP port scan")
    open_ports: list[int] = []
    for port in PORTS_TO_CHECK:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        try:
            err = s.connect_ex((target_ip, port))
            if err == 0:
                print(f"  TCP {target_ip}:{port} -> OPEN")
                open_ports.append(port)
            else:
                print(f"  TCP {target_ip}:{port} -> closed/filtered (err={err})")
        except OSError as exc:
            print(f"  TCP {target_ip}:{port} -> error ({exc})")
        finally:
            s.close()
    return open_ports


def print_decoded(label: str, raw: bytes) -> None:
    print(f"  RX [{label}] ({len(raw)} bytes): {raw.hex(' ')}")
    frames, leftover = iter_frames(raw)
    for f in frames:
        print(f"     -> {f.describe()}")
    if leftover:
        print(f"     -> (non-13-byte trailing data: {leftover.hex(' ')})")


def probe_tcp_can(target_ip: str, port: int = 15731, wait_s: float = 3.0) -> bool:
    section(f"4. TCP CAN Ping test ({target_ip}:{port})")
    ping_pkt = make_ping()
    got_reply = False
    try:
        with socket.create_connection((target_ip, port), timeout=2.0) as s:
            s.setblocking(False)
            print(f"  Connected TCP to {target_ip}:{port} (local {s.getsockname()})")
            print(f"  TX CAN Ping: {ping_pkt.hex(' ')}")
            s.sendall(ping_pkt)

            deadline = time.monotonic() + wait_s
            buf = b""
            while time.monotonic() < deadline:
                rem = max(0.05, deadline - time.monotonic())
                readable, _, _ = select.select([s], [], [], rem)
                if not readable:
                    continue
                chunk = s.recv(4096)
                if not chunk:
                    print("  TCP connection closed by peer.")
                    break
                got_reply = True
                buf += chunk
                frames, buf = iter_frames(buf)
                for f in frames:
                    print(f"  RX [TCP {target_ip}:{port}] {f.raw.hex(' ')}")
                    print(f"     -> {f.describe()}")
            if buf:
                print(f"  RX [TCP partial {len(buf)}B]: {buf.hex(' ')}")
    except OSError as exc:
        print(f"  TCP CAN test failed: {exc}")
        return False

    if not got_reply:
        print(f"  No TCP reply received within {wait_s:.1f}s.")
    return got_reply


def compute_broadcast(target_ip: str) -> str:
    net = ipaddress.IPv4Network(f"{target_ip}/24", strict=False)
    return str(net.broadcast_address)


def drain_udp(sockets: list[tuple[str, socket.socket]], wait_s: float) -> int:
    count = 0
    deadline = time.monotonic() + wait_s
    sock_map = {s: name for name, s in sockets}
    raw_socks = [s for _, s in sockets]
    while time.monotonic() < deadline:
        rem = max(0.05, deadline - time.monotonic())
        readable, _, _ = select.select(raw_socks, [], [], rem)
        for s in readable:
            try:
                data, addr = s.recvfrom(4096)
            except OSError as exc:
                print(f"  [{sock_map[s]}] recv error: {exc}")
                continue
            count += 1
            print_decoded(f"UDP {sock_map[s]} from {addr[0]}:{addr[1]}", data)
    return count


def open_udp(bind_ip: str, port: int, label: str) -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        s.bind((bind_ip, port))
        s.setblocking(False)
        actual = s.getsockname()
        print(f"  Bound {label} on {actual[0]}:{actual[1]}")
        return s
    except OSError as exc:
        print(f"  Could not bind {label} on {bind_ip}:{port}: {exc}")
        s.close()
        return None


def passive_listen(
    target_ip: str,
    bind_ip: str,
    open_tcp_15731: bool,
    listen_s: float,
) -> tuple[int, int]:
    """Listen simultaneously on TCP 15731 (if open) and UDP 15730/15731."""
    section(f"6. Passive listen ({listen_s:.0f}s) -- press STOP / GO on your controller now")
    udp_socks: list[tuple[str, socket.socket]] = []
    tcp_sock: socket.socket | None = None
    tcp_count = 0
    udp_count = 0
    tcp_buf = b""

    try:
        if open_tcp_15731:
            try:
                tcp_sock = socket.create_connection((target_ip, 15731), timeout=2.0)
                tcp_sock.setblocking(False)
                print(f"  Listening on TCP {target_ip}:15731 (local {tcp_sock.getsockname()})")
            except OSError as exc:
                print(f"  Could not open TCP 15731 for passive listen: {exc}")
                tcp_sock = None

        for port, label in ((15730, "15730"), (15731, "15731")):
            s = open_udp(bind_ip, port, f"port-{label}")
            if s:
                udp_socks.append((label, s))

        watch: list[socket.socket] = [s for _, s in udp_socks]
        if tcp_sock:
            watch.append(tcp_sock)
        udp_map = {s: name for name, s in udp_socks}

        if not watch:
            print("  No sockets available for passive listen.")
            return 0, 0

        deadline = time.monotonic() + listen_s
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            readable, _, _ = select.select(watch, [], [], rem)
            for s in readable:
                if s is tcp_sock:
                    try:
                        chunk = tcp_sock.recv(4096)
                    except OSError as exc:
                        print(f"  [TCP] recv error: {exc}")
                        watch.remove(tcp_sock)
                        tcp_sock.close()
                        tcp_sock = None
                        continue
                    if not chunk:
                        print("  [TCP] connection closed by peer.")
                        watch.remove(tcp_sock)
                        tcp_sock.close()
                        tcp_sock = None
                        continue
                    tcp_buf += chunk
                    frames, tcp_buf = iter_frames(tcp_buf)
                    for f in frames:
                        tcp_count += 1
                        print(f"  RX [TCP {target_ip}:15731] {f.raw.hex(' ')}")
                        print(f"     -> {f.describe()}")
                else:
                    try:
                        data, addr = s.recvfrom(4096)
                    except OSError as exc:
                        print(f"  [UDP {udp_map[s]}] recv error: {exc}")
                        continue
                    udp_count += 1
                    print_decoded(f"UDP {udp_map[s]} from {addr[0]}:{addr[1]}", data)
    finally:
        if tcp_sock:
            tcp_sock.close()
        for _, s in udp_socks:
            s.close()

    if tcp_count == 0 and udp_count == 0:
        print("  No passive packets received.")
    return tcp_count, udp_count


def probe_udp_can(target_ip: str, bind_ip: str) -> int:
    section("5. UDP CAN Ping tests (unicast + broadcast + ephemeral)")
    ping_pkt = make_ping()
    bcast_ip = compute_broadcast(target_ip)

    sockets: list[tuple[str, socket.socket]] = []
    s15730 = open_udp(bind_ip, 15730, "port-15730")
    if s15730:
        sockets.append(("15730", s15730))
    s15731 = open_udp(bind_ip, 15731, "port-15731")
    if s15731:
        sockets.append(("15731", s15731))
    seph = open_udp(bind_ip, 0, "ephemeral")
    if seph:
        sockets.append((f"eph:{seph.getsockname()[1]}", seph))

    if not sockets:
        print("  ERROR: Could not bind any UDP sockets.")
        return 0

    total_rx = 0
    try:
        # Test 5a: Unicast from 15730 -> target:15731
        tx = s15730 or seph
        if tx:
            print(f"\n  [5a] TX UDP unicast {tx.getsockname()[1]} -> {target_ip}:15731")
            try:
                tx.sendto(ping_pkt, (target_ip, 15731))
            except OSError as exc:
                print(f"       send failed: {exc}")
            total_rx += drain_udp(sockets, 1.5)

        # Test 5b: Subnet broadcast from 15730 -> x.x.x.255:15731
        if tx:
            print(f"\n  [5b] TX UDP broadcast {tx.getsockname()[1]} -> {bcast_ip}:15731")
            try:
                tx.sendto(ping_pkt, (bcast_ip, 15731))
            except OSError as exc:
                print(f"       send failed: {exc}")
            total_rx += drain_udp(sockets, 1.5)

        # Test 5c: Unicast from ephemeral port -> target:15731
        if seph and seph is not tx:
            print(f"\n  [5c] TX UDP ephemeral {seph.getsockname()[1]} -> {target_ip}:15731")
            try:
                seph.sendto(ping_pkt, (target_ip, 15731))
            except OSError as exc:
                print(f"       send failed: {exc}")
            total_rx += drain_udp(sockets, 1.5)
    finally:
        for _, s in sockets:
            s.close()

    if total_rx == 0:
        print("  No UDP replies received to CAN Ping.")
    return total_rx


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose Märklin 60117 connectivity and protocol.")
    parser.add_argument("--ip", default="192.168.160.1", help="Märklin 60117 IP (default: 192.168.160.1)")
    parser.add_argument("--bind-ip", default="0.0.0.0", help="Local IP to bind UDP sockets to (default: 0.0.0.0)")
    parser.add_argument("--listen", type=float, default=5.0, help="Seconds for passive listen at end (default: 5)")
    args = parser.parse_args()

    print(f"Märklin 60117 Diagnostic Probe -> target={args.ip} bind={args.bind_ip}")
    check_network_and_routing(args.ip)
    check_icmp_and_http(args.ip)
    open_ports = scan_tcp_ports(args.ip)

    tcp_ok = False
    if 15731 in open_ports:
        tcp_ok = probe_tcp_can(args.ip, 15731)
    else:
        print("\n=== 4. TCP CAN Ping test ===")
        print("  Skipped: TCP 15731 was not open.")

    udp_rx = probe_udp_can(args.ip, args.bind_ip)

    passive_tcp = 0
    passive_udp = 0
    if args.listen > 0:
        passive_tcp, passive_udp = passive_listen(
            args.ip, args.bind_ip, 15731 in open_ports, args.listen
        )

    section("Summary")
    print(f"  Open TCP ports  : {open_ports or 'none'}")
    print(f"  TCP 15731 Ping  : {'PASS (got CAN reply!)' if tcp_ok else 'NO REPLY'}")
    print(f"  UDP Ping replies: {udp_rx}")
    print(f"  Passive listen  : tcp={passive_tcp}, udp={passive_udp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
