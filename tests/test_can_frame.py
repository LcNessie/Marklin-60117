"""Unit & regression tests for can_frame.py using real captured Märklin CAN frames."""

from __future__ import annotations

import unittest

from can_frame import FRAME_LEN, CanFrame, iter_frames, make_frame, make_ping


class TestCanFrame(unittest.TestCase):
    # Real 13-byte frames captured from the live layout (60116 + 60653 + 60667)
    GLEISBOX_PING_RESP = bytes.fromhex("00 31 83 00 08 47 47 47 c7 01 46 00 10")
    MS2_PING_RESP = bytes.fromhex("00 31 2b 71 08 4d 56 e8 27 05 06 00 33")
    MSW_PING_RESP = bytes.fromhex("00 31 1b 69 08 6d 73 8e 1a 05 04 00 35")
    # Real 60117 firmware quirk: dlc=0 PING with stale ASCII (" ..wert=") in padding bytes
    DIRTY_PADDING_PING = bytes.fromhex("00 30 2b 71 00 20 2e 2e 77 65 72 74 3d")
    SYSTEM_GO_RESP = bytes.fromhex("00 01 83 00 05 00 00 00 00 01 72 74 3d")
    SYSTEM_STOP_RESP = bytes.fromhex("00 01 83 00 05 00 00 00 00 00 75 65 72")

    def test_make_ping_wire_format(self) -> None:
        raw = make_ping(hash_val=0x4711)
        self.assertEqual(len(raw), FRAME_LEN)
        self.assertEqual(raw, bytes.fromhex("00 30 47 11 00 00 00 00 00 00 00 00 00"))
        f = CanFrame.from_bytes(raw)
        self.assertEqual(f.prio, 0)
        self.assertEqual(f.command, 0x18)
        self.assertFalse(f.response)
        self.assertEqual(f.hash_val, 0x4711)
        self.assertEqual(f.dlc, 0)

    def test_decode_real_ping_responses(self) -> None:
        gb = CanFrame.from_bytes(self.GLEISBOX_PING_RESP)
        self.assertTrue(gb.response)
        self.assertEqual(gb.command, 0x18)
        self.assertEqual(gb.hash_val, 0x8300)
        self.assertIn("uid=0x474747C7", gb.describe())
        self.assertIn("ver=1.70", gb.describe())
        self.assertIn("dev=Gleisbox", gb.describe())

        ms2 = CanFrame.from_bytes(self.MS2_PING_RESP)
        self.assertIn("uid=0x4D56E827", ms2.describe())
        self.assertIn("ver=5.6", ms2.describe())
        self.assertIn("dev=Mobile Station 2", ms2.describe())

        msw = CanFrame.from_bytes(self.MSW_PING_RESP)
        self.assertIn("uid=0x6D738E1A", msw.describe())
        self.assertIn("ver=5.4", msw.describe())
        self.assertIn("dev=Mobile Station WLAN", msw.describe())

    def test_60117_dirty_padding_ignored_past_dlc(self) -> None:
        f = CanFrame.from_bytes(self.DIRTY_PADDING_PING)
        self.assertEqual(f.command, 0x18)
        self.assertFalse(f.response)
        self.assertEqual(f.dlc, 0)
        desc = f.describe()
        self.assertIn("data=[]", desc)
        self.assertNotIn("77 65 72 74", desc)

    def test_system_go_and_stop_descriptions(self) -> None:
        go = CanFrame.from_bytes(self.SYSTEM_GO_RESP)
        self.assertIn("[SYSTEM GO uid=0x00000000]", go.describe())
        stop = CanFrame.from_bytes(self.SYSTEM_STOP_RESP)
        self.assertIn("[SYSTEM STOP uid=0x00000000]", stop.describe())

    def test_make_frame_validation_and_roundtrip(self) -> None:
        raw = make_frame(0x04, bytes.fromhex("00 00 40 09 02 b8"), response=True, prio=1, hash_val=0x8300)
        self.assertEqual(len(raw), FRAME_LEN)
        f = CanFrame.from_bytes(raw)
        self.assertEqual(f.prio, 1)
        self.assertEqual(f.command, 0x04)
        self.assertTrue(f.response)
        self.assertEqual(f.hash_val, 0x8300)
        self.assertEqual(f.dlc, 6)
        self.assertEqual(f.data[:6], bytes.fromhex("00 00 40 09 02 b8"))
        self.assertEqual(f.data[6:], b"\x00\x00")

        with self.assertRaises(ValueError):
            make_frame(0x04, b"\x00" * 9)
        with self.assertRaises(ValueError):
            CanFrame.from_bytes(b"\x00" * 12)

    def test_iter_frames_partial_and_coalesced_chunks(self) -> None:
        stream = self.GLEISBOX_PING_RESP + self.MS2_PING_RESP + self.MSW_PING_RESP
        buf = b""
        decoded: list[CanFrame] = []
        # Feed in awkward non-13-byte chunks (5, 7, 19, rest)
        cuts = [5, 12, 31, len(stream)]
        prev = 0
        for cut in cuts:
            buf += stream[prev:cut]
            frames, buf = iter_frames(buf)
            decoded.extend(frames)
            prev = cut

        self.assertEqual(buf, b"")
        self.assertEqual(len(decoded), 3)
        self.assertEqual(decoded[0].raw, self.GLEISBOX_PING_RESP)
        self.assertEqual(decoded[1].raw, self.MS2_PING_RESP)
        self.assertEqual(decoded[2].raw, self.MSW_PING_RESP)


if __name__ == "__main__":
    unittest.main()
