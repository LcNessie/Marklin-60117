# Märklin 60117 Bridge (`fresh-start`)

A clean, minimal, stdlib-only Python TCP bridge connecting devices on your home LAN (PCs, Rocrail/iTrain, and even a **60667 Mobile Station WLAN** on home Wi-Fi) to a Märklin 60117 WLAN-Box via a Raspberry Pi.

## What We Proved (`probe.py` & Live Hardware)

- The Märklin 60117 (`192.168.160.1`) bridges real CAN bus traffic over **TCP port `15731`** (up to 4 simultaneous TCP clients).
- Over **UDP**, the 60117 only echoes frames back without reaching the Gleisbox CAN bus.
- `bridge.py` holds **one** persistent TCP connection upstream to the 60117 (using only 1 of its 4 slots) and multiplexes exact 13-byte CAN frames across unlimited LAN TCP clients — including **non-reflecting LAN peer fan-out** (each client's frames go to the 60117 and all *other* LAN clients, never back to the sender).
- Verified live on real hardware with a **60116 Gleisbox 2**, wired **60653 Mobile Station 2**, and **60667 Mobile Station WLAN** connected over home Wi-Fi directly to `<Pi LAN IP>:15731` (no mDNS or UDP discovery shim required).

---

## Files

- `can_frame.py` — 13-byte Märklin CAN frame builder & decoder (`0x0010` Gleisbox, `0x0033` MS2, `0x0035` MS WLAN, etc.)
- `bridge.py` — Minimal `asyncio` TCP-to-TCP CAN bridge with auto-reconnect, non-reflecting peer fan-out, and optional size-capped rotating log file (`--log-file`)
- `marklin-bridge.service` — Hardened `systemd` unit running non-privileged with RAM-only rotating logs (`/run/marklin-bridge/bridge.log`, zero SD card writes)
- `client.py` — Minimal PC/Pi TCP CAN test client (sends Ping or raw frames, prints live decoded frames)
- `mbviewer.py` — Live pure-stdlib ANSI/VT100 terminal dashboard (devices, track power, MS2 loco roster with speed bars & functions, DCC turnouts, live CAN feed)
- `probe.py` — Raspberry Pi network, routing, TCP `15731`, and UDP diagnostic tool

Zero external Python packages — pure Python standard library only.

---

## Quick Start

### 1. Run as a `systemd` Service on the Raspberry Pi (Recommended)

Symlink the unit straight from the repo so `git pull` keeps it in sync:

```bash
sudo systemctl disable --now marklin-bridge.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/marklin-bridge.service
sudo systemctl enable --now /opt/marklin-bridge/Marklin-60117/marklin-bridge.service
sudo systemctl status marklin-bridge.service
```

Logs rotate strictly in RAM (`tmpfs`, capped at `1 MiB` × 2 files = `2 MiB` max) with `ProtectSystem=strict` and `python3 -B` (no `.pyc` writes to the SD card):

```bash
tail -f /run/marklin-bridge/bridge.log
```

After pulling updates that touch `marklin-bridge.service`, run:

```bash
sudo systemctl daemon-reload && sudo systemctl restart marklin-bridge.service
```

### 2. Run Manually on the Pi (Foreground / Debugging)

```bash
python3 bridge.py --marklin-ip 192.168.160.1 --listen-host 0.0.0.0 --listen-port 15731
```

*(Optional flags: `--quiet` to suppress per-frame logs, `--log-file PATH` and `--log-max-bytes N` for rotating file logs.)*

### 3. Test from Your PC (Home LAN)

```powershell
python client.py --host 192.168.1.160 --timeout 5
```

You should see the CAN Ping go out and decoded `RESP PING` frames come back from your **Gleisbox**, wired **Mobile Station 2**, and **Mobile Station WLAN (60667)**.

To watch live bus traffic passively:

```powershell
python -u client.py --host 192.168.1.160 --no-ping
```

Or launch the full-screen terminal dashboard (zero external packages):

```powershell
python mbviewer.py --host 192.168.1.160
# Add --control to enable live hotkeys (g=GO, Space=STOP, 1-5=DCC turnouts)
```

To connect a **60667 MS WLAN** over home Wi-Fi, or **Rocrail** (`mbus`) / **iTrain**, point it at `<Pi eth0 IP>:15731` (e.g. `192.168.1.160:15731`) over **TCP**.

---

## Diagnostic Probe

```bash
python3 probe.py --ip 192.168.160.1 --listen 8
```
