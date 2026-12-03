# Märklin 60117 Bridge (Fresh Start)

A clean, minimal, stdlib-only Python TCP bridge connecting a PC on your home LAN to a Märklin 60117 WLAN-Box via a Raspberry Pi.

## What We Proved (`probe.py`)

- The Märklin 60117 (`192.168.160.1`) bridges real CAN bus traffic (Gleisbox + 60667 MS WLAN) over **TCP port `15731`**.
- Over **UDP**, the 60117 only echoes frames back without reaching the Gleisbox CAN bus.
- The bridge holds **one** persistent TCP connection to the 60117 (consuming only 1 of its 4 TCP slots) and multiplexes 13-byte CAN frames to/from any TCP client(s) on the home LAN.

## Scope — MVP v0.1

**Goal:** Raw 13-byte Märklin CAN frames flowing reliably in both directions between a PC on the home LAN and the Märklin 60117.

- `can_frame.py` — 13-byte Märklin CAN frame builder & decoder
- `probe.py` — Raspberry Pi hardware & protocol diagnostic tool
- `bridge.py` — Minimal `asyncio` TCP-to-TCP CAN bridge for the Pi
- `client.py` — Minimal PC-side TCP CAN test client (sends Ping, prints live frames)

### Explicitly Out of Scope Until v0.1 Works
- GPIO / RGB status LEDs
- MQTT gateway & hybrid modes
- Terminal UI / dashboard (`mbviewer`)
- `systemd` service, packaging scripts, read-only FS setup
- Third-party Python packages

---

## Quick Start

### 1. Run the bridge on the Raspberry Pi

```bash
python3 bridge.py --marklin-ip 192.168.160.1 --listen-host 0.0.0.0 --listen-port 15731
```

*(Pass `--quiet` to suppress per-frame console logs once verified.)*

### 2. Test from your PC (home LAN)

```powershell
python client.py --host 192.168.1.160 --timeout 5
```

You should see the CAN Ping go out and decoded `RESP PING` frames come back from both your **Gleisbox** and **MS WLAN (60667)**.

To point **Rocrail** (`mbus`) or **iTrain** at the layout, configure a Märklin CAN **TCP** connection to `<Pi eth0 IP>:15731` (e.g. `192.168.1.160:15731`).

---

## Diagnostic Probe (if needed again)

```bash
python3 probe.py --ip 192.168.160.1 --listen 8
```
