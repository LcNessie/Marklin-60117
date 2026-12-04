"""Loopback TCP & HTTP integration tests for bridge.py (real local sockets, zero mocks)."""

from __future__ import annotations

import asyncio
import json
import socket
import unittest

from bridge import BRIDGE_VERSION, MarklinTcpBridge
from can_frame import FRAME_LEN, make_frame, make_ping


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fake60117Server:
    """Minimal loopback TCP peer simulating a Märklin 60117 upstream socket."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.server: asyncio.Server | None = None
        self.received: asyncio.Queue[bytes] = asyncio.Queue()
        self.connections: list[asyncio.StreamWriter] = []
        self.connected_event = asyncio.Event()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections.append(writer)
        self.connected_event.set()
        try:
            while True:
                frame = await reader.readexactly(FRAME_LEN)
                await self.received.put(frame)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            if writer in self.connections:
                self.connections.remove(writer)
            try:
                writer.close()
            except Exception:
                pass

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, host="127.0.0.1", port=self.port)

    async def send_upstream(self, frame: bytes) -> None:
        for w in list(self.connections):
            w.write(frame)
            await w.drain()

    async def drop_all(self) -> None:
        self.connected_event.clear()
        for w in list(self.connections):
            w.close()
        await asyncio.sleep(0.05)

    async def stop(self) -> None:
        await self.drop_all()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()


class TestMarklinTcpBridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.upstream_port = _free_tcp_port()
        self.bridge_port = _free_tcp_port()
        self.status_port = _free_tcp_port()

        self.fake_60117 = Fake60117Server(self.upstream_port)
        await self.fake_60117.start()

        self.bridge = MarklinTcpBridge(
            marklin_ip="127.0.0.1",
            marklin_port=self.upstream_port,
            listen_host="127.0.0.1",
            listen_port=self.bridge_port,
            reconnect_delay=0.05,
            log_frames=False,
            status_port=self.status_port,
        )
        self.bridge_task = asyncio.create_task(self.bridge.run())
        await asyncio.wait_for(self.fake_60117.connected_event.wait(), timeout=3.0)

    async def asyncTearDown(self) -> None:
        self.bridge.stop_event.set()
        await asyncio.wait_for(self.bridge_task, timeout=3.0)
        await self.fake_60117.stop()

    async def test_non_reflecting_peer_fanout_and_upstream_forwarding(self) -> None:
        """Client A's frame must reach 60117 + Client B, and NEVER reflect back to Client A."""
        ra, wa = await asyncio.open_connection("127.0.0.1", self.bridge_port)
        rb, wb = await asyncio.open_connection("127.0.0.1", self.bridge_port)
        try:
            # Give bridge a moment to register both clients
            await asyncio.sleep(0.05)
            ping_a = make_ping(hash_val=0x1B69)
            wa.write(ping_a)
            await wa.drain()

            # Upstream 60117 receives it
            got_up = await asyncio.wait_for(self.fake_60117.received.get(), timeout=2.0)
            self.assertEqual(got_up, ping_a)

            # Sibling Client B receives it via peer fan-out
            got_b = await asyncio.wait_for(rb.readexactly(FRAME_LEN), timeout=2.0)
            self.assertEqual(got_b, ping_a)

            # Sender Client A must NOT receive its own frame back (broadcast-storm guard)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(ra.readexactly(FRAME_LEN), timeout=0.15)

            # Upstream 60117 reply reaches BOTH Client A and Client B
            gb_resp = bytes.fromhex("00 31 83 00 08 47 47 47 c7 01 46 00 10")
            await self.fake_60117.send_upstream(gb_resp)
            self.assertEqual(await asyncio.wait_for(ra.readexactly(FRAME_LEN), timeout=2.0), gb_resp)
            self.assertEqual(await asyncio.wait_for(rb.readexactly(FRAME_LEN), timeout=2.0), gb_resp)
        finally:
            wa.close()
            wb.close()

    async def test_upstream_auto_reconnect(self) -> None:
        """Bridge automatically reconnects when the 60117 drops the TCP socket."""
        await self.fake_60117.drop_all()
        await asyncio.wait_for(self.fake_60117.connected_event.wait(), timeout=3.0)
        self.assertGreaterEqual(self.bridge.upstream_reconnects, 1)

        # Verify frames flow again after reconnect
        r, w = await asyncio.open_connection("127.0.0.1", self.bridge_port)
        try:
            frame = make_frame(0x00, b"\x00\x00\x00\x00\x00", hash_val=0x4711, dlc=5)
            w.write(frame)
            await w.drain()
            self.assertEqual(await asyncio.wait_for(self.fake_60117.received.get(), timeout=2.0), frame)
        finally:
            w.close()

    async def test_http_status_endpoint(self) -> None:
        """HTTP /status returns live JSON bridge health and 404 on unknown routes."""
        r_cli, w_cli = await asyncio.open_connection("127.0.0.1", self.bridge_port)
        try:
            await asyncio.sleep(0.05)

            # GET /status -> 200 OK JSON
            hr, hw = await asyncio.open_connection("127.0.0.1", self.status_port)
            hw.write(b"GET /status HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await hw.drain()
            raw = await asyncio.wait_for(hr.read(), timeout=2.0)
            hw.close()

            head, body = raw.split(b"\r\n\r\n", 1)
            self.assertIn(b"200 OK", head)
            data = json.loads(body.decode("utf-8"))
            self.assertEqual(data["version"], BRIDGE_VERSION)
            self.assertTrue(data["marklin"]["upstream_connected"])
            self.assertEqual(data["lan"]["client_count"], 1)

            # GET /nope -> 404 Not Found
            hr2, hw2 = await asyncio.open_connection("127.0.0.1", self.status_port)
            hw2.write(b"GET /nope HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await hw2.drain()
            raw2 = await asyncio.wait_for(hr2.read(), timeout=2.0)
            hw2.close()
            self.assertIn(b"404 Not Found", raw2.split(b"\r\n", 1)[0])
        finally:
            w_cli.close()

    async def test_upstream_socket_keepalive_and_nodelay_enabled(self) -> None:
        """Upstream 60117 socket must have TCP_NODELAY and SO_KEEPALIVE enabled."""
        self.assertIsNotNone(self.bridge.upstream_writer)
        sock = self.bridge.upstream_writer.get_extra_info("socket")
        self.assertIsNotNone(sock)
        self.assertNotEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 0)
        self.assertNotEqual(sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
        if hasattr(socket, "TCP_KEEPIDLE"):
            self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE), 10)
        if hasattr(socket, "TCP_KEEPINTVL"):
            self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL), 3)
        if hasattr(socket, "TCP_KEEPCNT"):
            self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT), 3)


if __name__ == "__main__":
    unittest.main()
