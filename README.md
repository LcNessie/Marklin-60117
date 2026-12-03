# Märklin 60117 Bridge (Fresh Start)

A clean, minimal, stdlib-only Python bridge to connect a PC on your home LAN to a Märklin 60117 WLAN-Box via a Raspberry Pi.

## Scope — MVP v0.1

**Goal:** Get raw 13-byte Märklin CAN frames flowing reliably in both directions between a PC on the home network and the Märklin 60117.

1. **Step 0 — Hardware Truth Probe (`probe.py`):** Verify Pi routing (`wlan0` vs `eth0`), IP reachability, TCP `15731` vs UDP `15730`/`15731`, and capture real CAN frames from the 60117.
2. **Step 1 — Minimal Bridge (`bridge.py`):** Build the smallest possible bridge matching the exact transport(s) confirmed by `probe.py`, with live decoded CAN logging.
3. **Step 2 — End-to-End Verification:** Send/receive raw CAN frames (Ping, Stop, Go, Loco) from a PC on the home LAN through the Pi to the 60117.

### Explicitly Out of Scope Until v0.1 Works
- GPIO / RGB status LEDs
- MQTT gateway & hybrid modes
- Terminal UI / dashboard (`mbviewer`)
- `systemd` service, packaging scripts, read-only FS setup
- Third-party Python packages (`paho-mqtt`, `psutil`, `rich`, `coloredlogs`, `gpiod`)

---

## Step 0: Run the Diagnostic Probe on the Pi

Copy `can_frame.py` and `probe.py` to your Raspberry Pi (or check out the `fresh-start` branch on the Pi).

First, make sure the old service isn't holding ports `15730`/`15731`:

```bash
sudo systemctl stop marklin-bridge.service 2>/dev/null || true
```

Then run the probe (no venv or `pip install` needed):

```bash
python3 probe.py --ip 192.168.160.1 --listen 8
```

While step 6 (`Passive UDP listen`) runs, press **STOP / GO** on your Mobile Station or layout controller, then share the full output.
