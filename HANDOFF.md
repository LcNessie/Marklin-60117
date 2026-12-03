# Session Handoff — Märklin 60117 Bridge (`fresh-start`)

Use this file to resume smoothly on another workstation. Start your next conversation with:
> *"Read `HANDOFF.md` and let's pick up from there."*

---

## 1. Branch & Scope Rules

- **Active branch:** `fresh-start` (pushed to `origin/fresh-start`).
- **Legacy code:** Left untouched on `main` (do **not** merge `fresh-start` into `main` yet; plan is to stay on `fresh-start` and only cherry-pick pieces from `main` that earn their keep).
- **MVP v0.1 scope:** Pure Python stdlib (`asyncio` / `socket`), zero external pip packages, zero mocked unit-test suites. Only real hardware verification counts until v0.1 is rock-solid.
- **Parked / dropped for now:** MQTT (likely no longer needed since `bridge.py` natively multiplexes unlimited LAN TCP clients onto 1 upstream 60117 TCP slot), GPIO/LED, `mbviewer`, `systemd`, packaging.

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
- Old `marklin-bridge.service` was stopped before running `bridge.py`.

### Verified CAN Bus Devices
| Device | Article | CAN UID | Hash | Dev Type | Firmware |
|---|---|---|---|---|---|
| Gleisbox 2 | `60116` | `0x474747C7` | `0x8300` | `0x0010` | `1.70` (3 telemetry channels) |
| Mobile Station 2 (wired) | `60653` | `0x4D56E827` | `0x2B71` | `0x0033` | `5.6` |
| Mobile Station WLAN | `60667` | *(powered off during tests)* | — | — | — |

*(Note: Updating wired MS2 / Gleisbox requires a CS2/CS3; the MS2 is already fully up to date. The 60667 MS WLAN updates itself directly over the internet when on home Wi-Fi.)*

### Verified Live Tests (all passed via `bridge.py` + `client.py` on `127.0.0.1:15731`)
- `CMD 0x18` Ping → replies from both `60653` MS2 and `60116` Gleisbox 2, plus live unsolicited MS2 keepalive pings.
- `CMD 0x00` System GO → energized track, triggered live `MFX_DISCOVERY` (found the 38601 on the track, zero dropped frames), read live Gleisbox telemetry (Ch1 current `0x002F`, Ch3 voltage `0x0597`, Ch4 temp `0x0040`), then cleanly sent System STOP (**track power left OFF**).
- `CMD 0x1D` Status Config → read ASCII device descriptors (`60653 Mobile Station 2`, `60116 Gleisbox 2`).
- `CMD 0x20` `lokliste` → read full 6-loco MS2 roster in plain text:
  - `0`: `BR 80 X-MAS` (`uid=0x4005`, `mfxuid=0x7df84e23`)
  - `1`: `KLVM 2024` (`uid=0x4006`, `mfxuid=0x7df8c182`)
  - `2`: `KLVM 2006` (`uid=0x003c`, MM2/DCC addr 60)
  - `3`: `24 044 DB` (`uid=0x4007`, `mfxuid=0x73e26ae4`)
  - `4`: `260 106-0 DB` (`uid=0x4009`, `mfxuid=0x73e08632` — **Märklin 38601**, currently on the rails)
  - `5`: `V 60 334 DB` (`uid=0x4008`, `mfxuid=0x73e17c82`)
- Layout also has **5 DCC turnouts on addresses 1–5** (`0x3800`–`0x3804` in Märklin CAN; one-way DCC, no position readback).

---

## 4. Current Files on `fresh-start`

- `can_frame.py` — 13-byte Märklin CAN frame builder & decoder (`0x0033` labeled `Mobile Station 2`).
- `probe.py` — Pi network, routing, TCP `15731`, and UDP `15730`/`15731` diagnostic probe.
- `bridge.py` — Minimal `asyncio` TCP-to-TCP CAN bridge (1 persistent upstream socket to `192.168.160.1:15731` with auto-reconnect and `TCP_NODELAY`; multiplexes exact 13-byte frames to/from LAN TCP clients on `0.0.0.0:15731`).
- `client.py` — Minimal PC/Pi TCP test client (`--host`, `--port`, `--send`, `--no-ping`, `--timeout`).
- `README.md` — Clean scope and quick-start guide.

---

## 5. Next Steps (Home Workstation)

1. **Test over home LAN (`eth0`):** Make sure `bridge.py` is running on the Pi (after `git pull`), then run from the Windows workstation:
   ```powershell
   python client.py --host 192.168.1.160 --timeout 5
   ```
2. **In-person layout verification:**
   - Run `python client.py --host 192.168.1.160 --no-ping` and press **STOP / GO** on the MS2 to watch live events.
   - Optionally test throwing a DCC turnout (addresses 1–5 → `0x3800`–`0x3804`) or controlling the 38601 (`uid=0x4009`).
3. **Test the 60667 MS2 WLAN on home Wi-Fi:** Try pointing the 60667 at `192.168.1.160:15731` over home Wi-Fi (gives full-house Wi-Fi range + internet firmware updates). Check whether it accepts a manual IP or needs a tiny mDNS (`wica.local`) / UDP discovery shim.
4. **Plan v0.2 (only after v0.1 is verified):**
   - Clean `systemd` unit for `bridge.py` (optionally `--listen-host 192.168.1.160`).
   - Decide whether any old features (e.g. status LED) are worth cherry-picking from `main`.
   - Longer-term idea: build a separate "DIY Central Station" client/UI that simply connects to `192.168.1.160:15731`, keeping `bridge.py` a tiny, rock-solid CAN pipe.
