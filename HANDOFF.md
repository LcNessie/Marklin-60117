# Session Handoff — Märklin 60117 Bridge (`fresh-start`)

Use this file to resume smoothly on another workstation. Start your next conversation with:
> *"Read `HANDOFF.md` and let's pick up from there."*

---

## 1. Branch & Scope Rules

- **Active branch:** `fresh-start` (pushed to `origin/fresh-start`).
- **Legacy code:** Left untouched on `main` (do **not** merge `fresh-start` into `main` yet; stay on `fresh-start` and only cherry-pick pieces from `main` that earn their keep).
- **Zero-dependency rule:** Pure Python stdlib (`asyncio` / `socket` / `logging.handlers`), zero external pip packages, zero venvs unless explicitly agreed. Warn the user before introducing any third-party module.
- **Verification rule:** Real hardware verification on the actual layout.
- **Parked / dropped for now:** MQTT (not needed since `bridge.py` natively multiplexes unlimited LAN TCP clients onto 1 upstream 60117 TCP slot), GPIO/LED (optional future cherry-pick from `main`), `mbviewer`, packaging.

---

## 2. Root Cause Proved (Why the Old Bridge Never Worked)

Running `probe.py` on the Raspberry Pi proved:

1. **The Märklin 60117 (`192.168.160.1`, running `lwIP/2.1.3`) bridges real CAN bus traffic over TCP port `15731`** (and serves its web UI on TCP port `80`). It supports up to **4 simultaneous TCP clients**.
2. **Over UDP (`15731` → `15730`), the 60117 only echoed our own `REQ PING` back** without forwarding it onto the Gleisbox CAN bus. That's why the old UDP-only bridge was dead on arrival.

---

## 3. Verified Pi & Hardware State

### Raspberry Pi (`MarklinBridge`)
- **Repo path on Pi:** `/opt/marklin-bridge/Marklin-60117` (checked out on `fresh-start`)
- **`eth0` (Home LAN):** `192.168.1.160/24` (metric `100`, DHCP — verify router DHCP reservation if not already pinned)
- **`wlan0` (60117 Wi-Fi):** `192.168.160.10/24` (metric `600`, DHCP from 60117)
- **Routing:** Verified clean (`ip route get 192.168.160.1` → `dev wlan0 src 192.168.160.10`; no subnet overlap).
- **`systemd` daemon:** `marklin-bridge.service` is **enabled and running** via `systemctl enable --now /opt/marklin-bridge/Marklin-60117/marklin-bridge.service` (symlinked directly to the git repo). Runs as non-privileged `marklin-bridge:marklin-bridge` with `ProtectSystem=strict`, `python3 -B -u`, and RAM-only rotating logs at `/run/marklin-bridge/bridge.log` (`tmpfs`, 2 MiB max, zero SD card writes).

### Windows Workstation
- Python **3.15.2** installed (`python` and `py` both resolve to `C:\Program Files\Python315\python.exe`).

### Verified CAN Bus Devices
| Device | Article | CAN UID | Hash | Dev Type | Firmware |
|---|---|---|---|---|---|
| Gleisbox 2 | `60116` | `0x474747C7` | `0x8300` | `0x0010` | `1.70` (3 telemetry channels) |
| Mobile Station 2 (wired) | `60653` | `0x4D56E827` | `0x2B71` | `0x0033` | `5.6` |
| Mobile Station WLAN | `60667` | `0x6D738E1A` | `0x1B69` | `0x0035` | `5.4` |
| WLAN-Box (60117) | `60117` | `0x57695308` | `0x2361` | `0x0053` | — |

*(Note: Updating wired MS2 / Gleisbox requires a CS2/CS3; the MS2 is already up to date. The 60667 MS WLAN connects over home Wi-Fi directly to `192.168.1.160:15731` — no mDNS or UDP shim needed — and can update over the internet from home Wi-Fi.)*

### Verified Live Tests (all passed end-to-end over home LAN `192.168.1.160:15731`)
- `CMD 0x18` Ping → instant replies from **all 3** devices (`60653` MS2, `60667` MS WLAN via LAN peer fan-out, and `60116` Gleisbox 2) with zero reflection / zero broadcast loops.
- **60667 MS WLAN over home Wi-Fi → Pi `bridge.py` → 60117 → Gleisbox:**
  - Full startup sync (`ms2-conf`, `lokliste`, full `[lokomotive]` profile).
  - Track GO / STOP, forward/reverse driving of **38601 (`uid=0x4009`)** up to 100% (`0x03E8`), horn F3, and throwing **DCC Turnout 1 (`0x3800`)**.
- **60117 firmware quirk noted:** Unused bytes past `dlc` in frames from the 60117 contain uninitialized buffer remnants; `can_frame.py` slices strictly to `[:dlc]`.
- `CMD 0x1D` Status Config & `CMD 0x20` `lokliste` (6-loco MS2 roster):
  - `0`: `BR 80 X-MAS` (`uid=0x4005`, `mfxuid=0x7df84e23`)
  - `1`: `KLVM 2024` (`uid=0x4006`, `mfxuid=0x7df8c182`)
  - `2`: `KLVM 2006` (`uid=0x003c`, MM2/DCC addr 60)
  - `3`: `24 044 DB` (`uid=0x4007`, `mfxuid=0x73e26ae4`)
  - `4`: `260 106-0 DB` (`uid=0x4009`, `mfxuid=0x73e08632` — **Märklin 38601**, on the rails)
  - `5`: `V 60 334 DB` (`uid=0x4008`, `mfxuid=0x73e17c82`)
- Layout also has **5 DCC turnouts on addresses 1–5** (`0x3800`–`0x3804` in Märklin CAN; one-way DCC, no position readback).

---

## 4. Current Files on `fresh-start`

- `can_frame.py` — 13-byte Märklin CAN frame builder & decoder (`0x0033` `Mobile Station 2`, `0x0035` `Mobile Station WLAN`).
- `bridge.py` — Minimal `asyncio` TCP-to-TCP CAN bridge (1 persistent upstream socket to `192.168.160.1:15731` with auto-reconnect and `TCP_NODELAY`; non-reflecting peer fan-out across LAN clients with per-client write locks; optional `--log-file` rotating handler).
- `marklin-bridge.service` — Hardened `systemd` unit symlinked on the Pi, RAM-only rotating logs in `/run/marklin-bridge/bridge.log`.
- `client.py` — Minimal PC/Pi TCP test client (`--host`, `--port`, `--send`, `--no-ping`, `--timeout`).
- `mbviewer.py` — Pure-stdlib ANSI/VT100 live terminal dashboard (auto-discovers CAN devices, queries track power, pulls MS2 `lokliste`, animates live speed bars/directions/functions, tracks DCC turnouts 1–5, Clean/All Frames toggle via `f`, optional `--control` mode).
- `probe.py` — Pi network, routing, TCP `15731`, and UDP `15730`/`15731` diagnostic probe.
- `README.md` — Up-to-date architecture, `systemd` install, and quick-start guide.

---

## 5. Next Ideas (v0.2+ / Future)

1. **Reboot soak test on the Pi** — confirm `marklin-bridge.service` starts cleanly on boot, connects once `wlan0` is up, and both the 60667 MS WLAN and PC reconnect cleanly.
2. **Optional cherry-picks from `main`** — decide if `led.py` (RGB status LED) or anything else earns its keep, keeping `bridge.py` rock-solid.
3. **Separate LAN client / "DIY Central Station"** — build a standalone stdlib client/UI (CLI, web server via `http.server`, or desktop `tkinter`) that simply connects over TCP to `192.168.1.160:15731` (loco throttle, functions, turnout panel for `0x3800`–`0x3804`, Gleisbox telemetry).
4. **When ready:** decide when `fresh-start` is mature enough to replace `main`.
