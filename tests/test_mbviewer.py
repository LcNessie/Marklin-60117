"""Unit & regression tests for mbviewer.py state decoding, filtering, and ANSI layout."""

from __future__ import annotations

import time
import unittest

import mbviewer as m
from can_frame import CanFrame, make_frame


def _config_data_frames(text: str, hash_val: int = 0x2B71) -> list[CanFrame]:
    raw = text.encode("utf-8")
    header = make_frame(0x21, len(raw).to_bytes(4, "big") + b"\x1d\x5c\x02", hash_val=hash_val, dlc=7)
    frames = [CanFrame.from_bytes(header)]
    for i in range(0, len(raw), 8):
        chunk = raw[i : i + 8].ljust(8, b" ")
        frames.append(CanFrame.from_bytes(make_frame(0x21, chunk, hash_val=hash_val, dlc=8)))
    return frames


SAMPLE_LOKLISTE = """[lokliste]
 .dv=1056
 .idx=0
 .llindex=0
 .name=BR 80 X-MAS
 .crc=164
 .uid=0x4005
 .mfxuid=0x7df84e23
 .idx=1
 .llindex=1
 .name=260 106-0 DB
 .crc=84
 .uid=0x4009
 .mfxuid=0x73e08632
"""


class TestMbviewerState(unittest.TestCase):
    def test_lokliste_reassembly_and_roster_parsing(self) -> None:
        st = m.LayoutState("192.168.1.160", 15731, False, style="classic")
        now = time.monotonic()
        for f in _config_data_frames(SAMPLE_LOKLISTE):
            st.handle_frame(f, now)

        self.assertEqual(len(st.locos), 2)
        self.assertEqual(st.locos[0x4005].name, "BR 80 X-MAS")
        self.assertEqual(st.locos[0x4009].name, "260 106-0 DB")

    def test_mfx_bind_and_clean_vs_chatter_filtering(self) -> None:
        st = m.LayoutState("192.168.1.160", 15731, False, style="classic")
        now = time.monotonic()
        for f in _config_data_frames(SAMPLE_LOKLISTE):
            st.handle_frame(f, now)
        st.events.clear()

        # Intermediate MFX_DISCOVERY probe -> chatter
        disc = CanFrame.from_bytes(bytes.fromhex("00 03 03 00 06 7d f8 4e 23 20 ff 00 10"))
        st.handle_frame(disc, now)
        self.assertTrue(st.events[-1][2])  # is_chatter=True

        # MFX_BIND RESP -> clean (not chatter) and resolves real loco name
        bind = CanFrame.from_bytes(bytes.fromhex("00 05 83 00 06 7d f8 4e 23 00 05 00 10"))
        st.handle_frame(bind, now)
        self.assertFalse(st.events[-1][2])  # is_chatter=False
        self.assertIn("BR 80 X-MAS", m.ANSI_RE.sub("", st.events[-1][1]))
        self.assertIn("0x4005", m.ANSI_RE.sub("", st.events[-1][1]))

    def test_loco_speed_dir_func_and_deduplicated_polls(self) -> None:
        st = m.LayoutState("192.168.1.160", 15731, False, style="classic")
        now = time.monotonic()
        for f in _config_data_frames(SAMPLE_LOKLISTE):
            st.handle_frame(f, now)
        st.events.clear()

        # Unchanged F3 off poll -> chatter
        f3_off = CanFrame.from_bytes(bytes.fromhex("00 0d 83 00 06 00 00 40 09 03 00 00 00"))
        st.handle_frame(f3_off, now)
        self.assertTrue(st.events[-1][2])

        # F3 ON -> clean state change
        f3_on = CanFrame.from_bytes(bytes.fromhex("00 0d 83 00 06 00 00 40 09 03 01 00 00"))
        st.handle_frame(f3_on, now)
        self.assertFalse(st.events[-1][2])
        self.assertIn(3, st.locos[0x4009].funcs)

        # F3 OFF -> clean state change
        st.handle_frame(f3_off, now)
        self.assertFalse(st.events[-1][2])
        self.assertNotIn(3, st.locos[0x4009].funcs)

        # Speed ramp 0 -> 48 -> 48 (duplicate is chatter)
        spd_48 = CanFrame.from_bytes(bytes.fromhex("00 09 83 00 06 00 00 40 09 00 30 00 00"))
        st.handle_frame(spd_48, now)
        self.assertEqual(st.locos[0x4009].speed, 48)
        self.assertFalse(st.events[-1][2])
        st.handle_frame(spd_48, now)
        self.assertTrue(st.events[-1][2])

        # DCC Turnout #1 (0x3800) thrown STRAIGHT
        sw_on = CanFrame.from_bytes(bytes.fromhex("00 17 83 00 06 00 00 38 00 01 01 00 00"))
        sw_off = CanFrame.from_bytes(bytes.fromhex("00 17 83 00 06 00 00 38 00 01 00 00 00"))
        st.handle_frame(sw_on, now)
        self.assertEqual(st.turnouts[0x3800].position, 1)
        self.assertTrue(st.turnouts[0x3800].energized)
        st.handle_frame(sw_off, now)
        self.assertFalse(st.turnouts[0x3800].energized)


class TestMbviewerRendering(unittest.TestCase):
    def _populated_state(self, style: str) -> m.LayoutState:
        now = time.monotonic()
        st = m.LayoutState("192.168.1.160", 15731, True, style=style)
        st.connected = True
        st.track_power = "GO"
        st.track_proto = 0x07
        st.bridge_status = {
            "version": "0.2.0",
            "uptime_sec": 300,
            "marklin": {
                "interface": "wlan0",
                "status": "UP",
                "ip": "192.168.160.10",
                "ssid": "Märklin WLAN Box 3231",
                "target_ip": "192.168.160.1",
                "target_port": 15731,
                "upstream_connected": True,
                "frames_rx": 684,
                "frames_tx": 127,
            },
            "lan": {
                "interface": "eth0",
                "status": "UP",
                "ip": "192.168.1.160",
                "listen_port": 15731,
                "client_count": 2,
                "clients": ["192.168.1.161:41000", "192.168.1.150:51234"],
            },
        }
        st.bridge_status_ts = now
        for f in _config_data_frames(SAMPLE_LOKLISTE):
            st.handle_frame(f, now)
        st.handle_frame(CanFrame.from_bytes(bytes.fromhex("00 31 83 00 08 47 47 47 c7 01 46 00 10")), now)
        st.handle_frame(CanFrame.from_bytes(bytes.fromhex("00 09 83 00 06 00 00 40 09 01 f4 00 00")), now)
        st.handle_frame(CanFrame.from_bytes(bytes.fromhex("00 0b 83 00 05 00 00 40 09 01 00 00 00")), now)
        st.handle_frame(CanFrame.from_bytes(bytes.fromhex("00 0d 83 00 06 00 00 40 09 03 01 00 00")), now)
        st.handle_frame(CanFrame.from_bytes(bytes.fromhex("00 17 83 00 06 00 00 38 00 01 01 00 00")), now)
        return st

    def test_all_styles_align_box_widths(self) -> None:
        now = time.monotonic()
        for style in ("emoji", "classic", "ascii"):
            with self.subTest(style=style):
                st = self._populated_state(style)
                rendered = m.ANSI_RE.sub("", m.render_dashboard(st, now))
                lines = rendered.splitlines()
                # Every box line (all lines except the unboxed footer) must share exact column width
                box_widths = {m.vis_len(line) for line in lines[:-1]}
                self.assertEqual(len(box_widths), 1, f"Misaligned widths in {style}: {box_widths}")

    def test_classic_style_is_cp437_safe(self) -> None:
        """Guard against introducing glyphs that render as '?' in classic Windows conhost."""
        st = self._populated_state("classic")
        rendered = m.ANSI_RE.sub("", m.render_dashboard(st, time.monotonic()))
        # Must encode cleanly in CP437 without replacement errors
        rendered.encode("cp437")

    def test_ascii_style_is_pure_ascii(self) -> None:
        st = self._populated_state("ascii")
        st.bridge_status["marklin"]["ssid"] = "Marklin-60117"
        rendered = m.ANSI_RE.sub("", m.render_dashboard(st, time.monotonic()))
        rendered.encode("ascii")

    def test_upstream_down_shows_60117_down_and_unknown_track_power(self) -> None:
        """When Pi is up but 60117 is down, header must not show LINK UP or stale TRACK GO/STOP."""
        st = self._populated_state("emoji")
        st.bridge_status["marklin"]["upstream_connected"] = False
        rendered = m.ANSI_RE.sub("", m.render_dashboard(st, time.monotonic()))
        self.assertIn("60117 DOWN", rendered)
        self.assertNotIn("LINK UP", rendered)
        self.assertIn("TRACK ???", rendered)
        self.assertNotIn("TRACK GO", rendered)


if __name__ == "__main__":
    unittest.main()
