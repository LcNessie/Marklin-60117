"""Minimal Märklin CAN-over-IP 13-byte frame parser and builder (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass

FRAME_LEN = 13

# Standard Märklin CAN command IDs (8-bit field, bits 24..17 of the 29-bit CAN ID)
CMD_NAMES = {
    0x00: "SYSTEM",
    0x01: "MFX_DISCOVERY",
    0x02: "MFX_BIND",
    0x03: "MFX_VERIFY",
    0x04: "LOCO_SPEED",
    0x05: "LOCO_DIR",
    0x06: "LOCO_FUNC",
    0x07: "READ_CONFIG",
    0x08: "WRITE_CONFIG",
    0x0B: "ACCESSORY",
    0x10: "S88_POLL",
    0x11: "S88_EVENT",
    0x18: "PING",
    0x1B: "CAN_BOOTLOADER",
    0x1D: "STATUS_CONFIG",
    0x20: "CONFIG_REQUEST",
    0x21: "CONFIG_DATA",
}

SYSTEM_SUBCMD_NAMES = {
    0x00: "STOP",
    0x01: "GO",
    0x02: "HALT",
    0x03: "LOCO_STOP",
    0x04: "LOCO_CYCLE_END",
    0x05: "LOCO_DATA_PROTO",
    0x06: "ACCESSORY_TIME",
    0x07: "MFX_FAST_READ",
    0x08: "TRACK_PROTO",
    0x09: "MFX_RESET_COUNTER",
    0x0A: "OVERLOAD",
    0x0B: "STATUS",
    0x0C: "DEVICE_ID",
    0x30: "CLOCK",
}

DEVICE_TYPES = {
    0x0000: "Gleisformatprozessor",
    0x0010: "Gleisbox",
    0x0011: "Connect 6021",
    0x0020: "MS2",
    0x0030: "Mobile Station 2",
    0x0032: "Mobile Station 2",
    0x0033: "Mobile Station 2",
    0x0035: "Mobile Station WLAN",
    0x0040: "S88/LinkS88",
    0x0050: "CS2-GUI",
    0x0051: "CS2/CS3",
    0x0053: "WLAN-Box (60117)",
    0xFF00: "Wireless",
    0xFFFF: "CS2-GUI (Master)",
}


@dataclass(frozen=True)
class CanFrame:
    prio: int
    command: int
    response: bool
    hash_val: int
    dlc: int
    data: bytes  # always 8 bytes on wire
    raw: bytes

    @classmethod
    def from_bytes(cls, raw: bytes) -> "CanFrame":
        if len(raw) != FRAME_LEN:
            raise ValueError(f"Expected {FRAME_LEN} bytes, got {len(raw)}")
        can_id = int.from_bytes(raw[0:4], "big")
        prio = (can_id >> 25) & 0x0F
        command = (can_id >> 17) & 0xFF
        response = bool((can_id >> 16) & 0x01)
        hash_val = can_id & 0xFFFF
        dlc = raw[4]
        data = raw[5:13]
        return cls(
            prio=prio,
            command=command,
            response=response,
            hash_val=hash_val,
            dlc=dlc,
            data=data,
            raw=raw,
        )

    def describe(self) -> str:
        cmd_name = CMD_NAMES.get(self.command, f"0x{self.command:02X}")
        tag = "RESP" if self.response else "REQ "
        payload = self.data[: min(self.dlc, 8)].hex(" ")
        extra = ""

        if self.command == 0x00 and self.dlc >= 5:
            uid = int.from_bytes(self.data[0:4], "big")
            sub = self.data[4]
            sub_name = SYSTEM_SUBCMD_NAMES.get(sub, f"0x{sub:02X}")
            extra = f" [SYSTEM {sub_name} uid=0x{uid:08X}]"
        elif self.command == 0x18 and self.response and self.dlc == 8:
            uid = int.from_bytes(self.data[0:4], "big")
            ver_hi, ver_lo = self.data[4], self.data[5]
            dev_type = int.from_bytes(self.data[6:8], "big")
            dev_name = DEVICE_TYPES.get(dev_type, f"0x{dev_type:04X}")
            extra = f" [uid=0x{uid:08X} ver={ver_hi}.{ver_lo} dev={dev_name}]"

        return (
            f"{tag} {cmd_name:14s} (0x{self.command:02X}) "
            f"hash=0x{self.hash_val:04X} dlc={self.dlc} "
            f"data=[{payload}]{extra}"
        )


def make_frame(
    command: int,
    data: bytes = b"",
    *,
    response: bool = False,
    prio: int = 0,
    hash_val: int = 0x4711,
    dlc: int | None = None,
) -> bytes:
    """Build a 13-byte Märklin CAN-over-IP frame."""
    if len(data) > 8:
        raise ValueError("CAN data payload cannot exceed 8 bytes")
    actual_dlc = len(data) if dlc is None else dlc
    can_id = (
        ((prio & 0x0F) << 25)
        | ((command & 0xFF) << 17)
        | ((1 if response else 0) << 16)
        | (hash_val & 0xFFFF)
    )
    padded = data.ljust(8, b"\x00")
    return can_id.to_bytes(4, "big") + bytes([actual_dlc]) + padded


def make_ping(hash_val: int = 0x4711) -> bytes:
    """Build a Teilnehmer-Ping / Softwarestand-Anfrage frame (CMD 0x18, Resp=0, DLC=0)."""
    return make_frame(0x18, b"", response=False, hash_val=hash_val, dlc=0)


def iter_frames(buf: bytes) -> tuple[list[CanFrame], bytes]:
    """Decode as many 13-byte CAN frames as possible; return (frames, leftover_bytes)."""
    frames: list[CanFrame] = []
    usable = (len(buf) // FRAME_LEN) * FRAME_LEN
    for offset in range(0, usable, FRAME_LEN):
        frames.append(CanFrame.from_bytes(buf[offset : offset + FRAME_LEN]))
    return frames, buf[usable:]
