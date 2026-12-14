# GraspIO Cloudio Studio & SPI Firmware

Standalone, open-source **ATmega32U4 SPI firmware** (`cloudio-spi 1.0`), **Python 3 hardware driver**, and **Cloudio Studio** web/OLED application suite for bringing up the discontinued **GraspIO Cloudio** HAT (`CLOUDIO-SMRTDEV-B-V1`) on modern **Raspberry Pi OS Lite (64-bit, Debian Trixie)** without the legacy GraspIO cloud/Node.js stack.

![Cloudio Studio Dashboard](docs/dashboard.jpg)

---

## Why SPI Instead of UART?

Hardware diagnostics on Cloudio hardware revealed a one-way UART fault (`GPIO 14 TXD0 → ATmega32U4 PD2 RXD1` open on the HAT level shifter, while `PD3 TXD1 → GPIO 15 RXD0` still operates at `115200 8N1`). Meanwhile, the HAT's **SPI/ISP mux** (`GPIO 9/10/11` + `GPIO 7` gated by `GPIO 23=0, GPIO 24=1`) works reliably in both directions.

To make every onboard ATmega32U4 peripheral usable without soldering rework, `cloudio_spi` communicates over `/dev/spidev0.0` at `25 kHz` (SPI Mode 0) with 6-byte CRC-8 frames. Everything is 100% reversible — you can back up and restore the stock `3.3.3#` firmware at any time via `./restore_stock.sh`.

---

## Features

- **8-Mode Cloudio Studio (`app.py` + LAN Web UI at `http://<pi-ip>:8080`):**
  1. **`net` *(default)* — Network Checker & Speed Test:**
     - **3-layer health probe** every `15s`: Wi-Fi/Link (`ip route`, `nmcli`) → Gateway ping → WAN ping (`1.1.1.1` / `8.8.8.8`) + DNS lookup (`google.com`), measuring latency, jitter, and packet loss.
     - **Cloudflare Speed Test** every `30m` and on-demand (`GIO` button or web button): measures Ping/Jitter, Download Mbps (`speed.cloudflare.com/__down`), and Upload Mbps (`speed.cloudflare.com/__up`).
     - **Solid Red Outage Alert:** 2 consecutive failed probes transition to `DOWN`, light the RGB LED **solid red (`255, 0, 0`)**, and display exact outage details (`Cause`, `Link`, `GW/WAN/DNS`, `IP`, live `Down` duration, `Loss%`) on the OLED.
     - **Status Colors:** Soft green (`ONLINE`), amber (`DEGRADED`), pulsing cyan (`TESTING`), solid red (`DOWN`).
  2. **`pomodoro` — Focus Timer:** Configurable Work (`25m`) / Break (`5m`) timer with a live OLED ASCII progress bar, session counter, and phase-colored RGB (blue = work, green = break, amber = paused). `GIO` starts/pauses.
  3. **`env` — Environment Monitor:** Live Temperature (°C/°F), Ambient Light, IR Proximity, and external `S1`–`S3` analog inputs with optional temperature-mapped RGB indicator.
  4. **`alarm` — IR Proximity Alarm:** Monitors IR threshold when armed; flashes RGB red + OLED alert (silent by default, optional buzzer/X1 pulse).
  5. **`nightlight` — Smart Nightlight:** Auto-lights RGB when ambient light falls below threshold with selectable presets (`warm`, `amber`, `ocean`, `forest`, `purple`).
  6. **`mood` — RGB Mood Light:** Smooth `rainbow`, `ocean`, `sunset`, `aurora`, or manual `static` color picker.
  7. **`actuators` — Servo & GPO:** Servo `A1` (`0–180°`, detach, auto-sweep) and digital outputs `X1`–`X3`.
  8. **`studio` — OLED Messenger & SysInfo:** Custom multi-line OLED text, Pi system stats, buzzer soundboard (`Ping`, `Chime`, `Alert`, `SOS`).
- **Multi-Host / Service Watchdog (`watchdog.py`):** Monitors up to 8 configurable `ping`, `tcp`, or `http` targets (`30s` default) with 2-miss outage tracking, amber-red (`255, 60, 0`) alert override, and a dedicated `watchdog` OLED screen.
- **Desk Companion Extras:**
  - **Live Local Weather (`weather.py`):** Polls Open-Meteo (no API key needed) every `15m` for current conditions, feels-like, humidity, wind, rain chance, and high/low — searchable by city.
  - **Touchless IR Wave Gestures:** Wave a hand above the IR sensor to step OLED screens, toggle the lamp, trigger a speed test, or start/pause Pomodoro (auto-disabled during `alarm` mode).
  - **OLED Night Mode / Quiet Hours:** Schedule `Sleep (Off)` or `Dim` hours (default `23:00–07:00`); wakes for 30s on any button press or IR wave, and wakes immediately on any Network or Watchdog outage.
  - **Persistent Settings (`config.json`):** Mode, Display Switcher, Watchdog targets, Weather city, IR Wave, Night Mode, Pomodoro, and IF-THEN rules persist across restarts/reboots.
- **OLED Display Switcher:** Choose `Follow Mode`, `Auto-Cycle` (rotates selected screens `net`, `net_detail`, `watchdog`, `weather`, `pomodoro`, `env`, `clock`, `actuators`, `custom` every `2–60s`), or pin any single view while background modes and outage alerts keep running.
- **Automation & Telemetry:** Single-rule **IF-THEN** trigger engine (`Temp/Light/IR/S1–S3` → `X1–X3` or RGB) and live **CSV telemetry export** (`/api/history.csv`).
- **Physical Button Controls:**
  - **`SW` (`GPIO 4`):** Cycles Studio modes (in `Follow Mode`) or steps OLED screens (in `Auto-Cycle` / pinned screen).
  - **`GIO` (`GPIO 25`):** Triggers the active mode's primary action (Speed Test / Re-check in `net`, Start/Pause in `pomodoro`, Toggle RGB in `env`, Arm/Disarm in `alarm`, Cycle color/effect in `nightlight`/`mood`, Step Servo `A1` in `actuators`).

---

## Raspberry Pi Prerequisites

1. **Enable I2C, SPI (`spi0-1cs`), and boot buzzer silence in `/boot/firmware/config.txt`:**
   ```ini
   dtparam=i2c_arm=on
   dtparam=spi=on
   dtoverlay=spi0-1cs

   [all]
   gpio=18=op,dl
   ```
   *(Using `dtoverlay=spi0-1cs` frees `GPIO 7` from `SPI0 CE1` for ATmega32U4 `RESET` while keeping `/dev/spidev0.0` active, and `gpio=18=op,dl` prevents the Cloudio buzzer from sounding continuously at boot.)*
2. **Load `i2c-dev` on boot:**
   ```bash
   echo "i2c-dev" | sudo tee /etc/modules-load.d/i2c-dev.conf
   ```
3. **Install system packages:**
   ```bash
   sudo apt-get update
   sudo apt-get install -y gcc-avr avr-libc avrdude python3-spidev python3-smbus i2c-tools curl
   ```
4. Reboot after editing `/boot/firmware/config.txt`.

---

## Hardware Pin Map

### Raspberry Pi Direct Peripherals

| Peripheral | Pi GPIO | Notes |
| --- | --- | --- |
| 0.96" OLED (SSD1306 128×64) | `GPIO 2` (`SDA1`), `GPIO 3` (`SCL1`) | `/dev/i2c-1`, address `0x3C` |
| Tactile Button `SW` | `GPIO 4` | Active-LOW (`0` when pressed, pull-up) |
| Tactile Button `GIO` | `GPIO 25` | Active-LOW (`0` when pressed, pull-up) |
| Buzzer `BZ` | `GPIO 18` | Active-HIGH (`pinctrl set 18 op dl` keeps it off) |
| IR Emitter Enable | `GPIO 22` | Driven `HIGH` during IR proximity read |
| ATmega32U4 `RESET` | `GPIO 7` | `HIGH` (`op dh`) at runtime; `ip pn` for `avrdude` |
| ATmega32U4 SPI/ISP Mux | `GPIO 23`, `GPIO 24` | `23=0, 24=1` connects SPI0/ISP; `23=0, 24=0` disconnects |
| SPI0 Bus | `GPIO 9` (`MISO`), `GPIO 10` (`MOSI`), `GPIO 11` (`SCLK`) | `/dev/spidev0.0` |

### ATmega32U4 Peripherals (`16 MHz`)

| Peripheral | ATmega32U4 Pin | Details |
| --- | --- | --- |
| RGB LED (`R` / `G` / `B`) | `PB5` (`OC1A`) / `PB6` (`OC1B`) / `PB7` (`OC1C`) | Active-LOW, Timer1 8-bit Fast PWM |
| Temperature Sensor (`Port 5`) | `PF0` (`ADC0`) | `((raw * 0.004) - 0.5) / 0.01` |
| Ambient Light Sensor (`Port 8`) | `PB4` (`ADC11`) | 10-bit ADC (`0..1023`) |
| IR Phototransistor (`Port 3`) | `PF4` (`ADC4`) | Reflected IR with Pi `GPIO 22` driven `HIGH` |
| External Analog `S1` / `S2` / `S3` | `PF7` (`ADC7`) / `PF6` (`ADC6`) / `PF5` (`ADC5`) | Ports `0`, `1`, `2` (`0..1023`) |
| Digital Outputs `X1` / `X2` / `X3` | `PD0` / `PC7` / `PC6` | Active-HIGH (`channel` `1`, `2`, `3`) |
| Servo `A1` | `PD4` (PWM), `PD1` (power enable) | 50 Hz CTC via `TIMER3_COMPA_vect`, `500..2500 µs` |
| SPI Slave (Mode 0, zero-`SS`) | `PB1` (`SCK`), `PB2` (`MOSI`), `PB3` (`MISO`) | Idle frame reset after `~2 ms` via Timer0 |

---

## Installation & Flashing

```bash
git clone https://github.com/jpferreria/graspio.git
cd graspio
```

### 1. Back up your stock ATmega32U4 firmware *(recommended once)*

```bash
mkdir -p ~/cloudio_backup
pinctrl set 18 op dl
pinctrl set 9,10,11 a0
pinctrl set 7 ip pn
pinctrl set 23 op dl
pinctrl set 24 op dh
sudo avrdude -c linuxspi -P /dev/spidev0.0:/dev/gpiochip0:7 -p m32u4 -B 20kHz -U flash:r:$HOME/cloudio_backup/flash.hex:i
```

### 2. Build & flash `cloudio_spi`

```bash
make -C ./firmware
./flash_spi.sh
```

To restore your stock `3.3.3#` firmware at any time (`BACKUP_HEX` defaults to `~/cloudio_backup/flash.hex`):

```bash
./restore_stock.sh
```

---

## Quick Start CLI (`./demo.py`)

```bash
# Inspect all sensors, buttons, and display status on the OLED
python3 ./demo.py --status

# Control individual peripherals
python3 ./demo.py --rgb 0 128 255
python3 ./demo.py --oled "CLOUDIO READY" "Temp OK" "SPI Mode 0"
python3 ./demo.py --gpo 1 1
python3 ./demo.py --servo 90
python3 ./demo.py --servo-off
python3 ./demo.py --beep 0.05
```

> **Silence buzzer anytime:** `pinctrl set 18 op dl`

---

## Cloudio Studio & REST API (`./app.py`)

Launch Cloudio Studio and open **`http://<pi-ip>:8080`** from any browser on your LAN:

```bash
python3 ./app.py --host 0.0.0.0 --port 8080
```

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/`, `/style.css`, `/app.js` | `GET` | Zero-dependency web dashboard (`light-dark()`, responsive cards) |
| `/api/state` | `GET` | Full live state (`telemetry`, `net`, `watchdog`, `weather`, `pomodoro`, `display`, `history`) |
| `/api/history.csv` | `GET` | Download logged sensor telemetry as CSV |
| `/api/mode` | `POST` | Switch mode (`net`, `pomodoro`, `env`, `alarm`, `nightlight`, `mood`, `actuators`, `studio`) |
| `/api/display` | `POST` | Set OLED switcher (`mode`: `follow`/`cycle`/<screen>, `cycle_screens`, `cycle_s`, `step`) |
| `/api/net/probe` | `POST` | Trigger an immediate 3-layer network health check |
| `/api/net/speedtest` | `POST` | Trigger an immediate Cloudflare download/upload speed test |
| `/api/watchdog/check` | `POST` | Trigger immediate checks for all enabled Watchdog targets |
| `/api/watchdog/add` | `POST` | Add a `ping`, `tcp`, or `http` Watchdog target |
| `/api/watchdog/toggle` | `POST` | Enable/disable a Watchdog target by `id` |
| `/api/watchdog/remove` | `POST` | Remove a Watchdog target by `id` |
| `/api/weather` | `POST` | Update `city` (Open-Meteo geocoding), `lat`/`lon`, or trigger `refresh` |
| `/api/pomodoro` | `POST` | Control Pomodoro (`action`: `start`/`pause`/`toggle`/`reset`/`skip`, `work_min`, `break_min`, `beep`) |
| `/api/wake` | `POST` | Wake OLED for `seconds` during Night Mode quiet hours |
| `/api/rgb` | `POST` | Set RGB `(r, g, b)` or mood effect (`rainbow`, `ocean`, `sunset`, `aurora`, `static`) |
| `/api/gpo` | `POST` | Toggle digital outputs `X1`–`X3` (`channel`, `value`) |
| `/api/servo` | `POST` | Set `angle` (`0..180`), `sweep`, or `detach: true` |
| `/api/oled` | `POST` | Update custom OLED `lines` |
| `/api/buzzer` | `POST` | Play short soundboard `pattern` (`ping`, `chime`, `alert`, `sos`) |
| `/api/config` | `POST` | Update thresholds, intervals, Watchdog/Night Mode/IR Wave settings, and IF-THEN rule |

---

## Auto-Start on Boot (`systemd`)

Edit the user/path in `cloudio-studio.service.example` and install it as a systemd service:

```bash
sed "s|/home/pi/graspio|$(pwd)|g; s|User=pi|User=$USER|g" cloudio-studio.service.example \
  | sudo tee /etc/systemd/system/cloudio-studio.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now cloudio-studio.service
```

---

## Python API Example

```python
from cloudio import Cloudio

with Cloudio() as board:
    print("Firmware:", board.ping())
    print("Temp (C):", board.read_temp_c())
    print("Light:", board.read_light(), "IR:", board.read_ir())
    print("S1/S2/S3:", board.read_s1(), board.read_s2(), board.read_s3())
    print("Buttons SW/GIO:", board.read_sw(), board.read_gio())

    board.set_rgb(0, 64, 128)
    board.set_gpo(1, 1)
    board.set_servo(90)
    board.oled_text(["Hello Cloudio", f"Temp: {board.read_temp_c():.1f} C"])
    board.beep(0.05)
    board.detach_servo()
```

---

## SPI Protocol Reference (`25 kHz`, Mode 0)

Every transaction consists of a 6-byte request `[0xA5, cmd, p0, p1, p2, crc8]`, a `5 ms` pause on the Pi for command execution and Timer0 idle resync, and a 6-byte zero-clocked read returning `[0x5A, cmd, r0, r1, r2, crc8]` (CRC-8 polynomial `0x07`, initial value `0x00`).

| `cmd` | Name | Request `(p0, p1, p2)` | Response `(r0, r1, r2)` |
| --- | --- | --- | --- |
| `0x01` | `PING` | `0, 0, 0` | `0x43 ('C'), 1, 0` |
| `0x02` | `SET_RGB` | `r, g, b` (`0..255`) | `r, g, b` |
| `0x03` | `READ_ADC` | `port, samples (1..16), 0` | `val >> 8, val & 0xFF, port` |
| `0x04` | `SET_GPO` | `channel (1..3), value (0\|1), 0` | `gpo_mask, channel, value` |
| `0x05` | `SET_SERVO` | `enable (0\|1), us >> 8, us & 0xFF` | `servo_enabled, us >> 8, us & 0xFF` |
| `0x06` | `GET_STATUS` | `0, 0, 0` | `gpo_mask, servo_enabled, cmd_count` |

---

## Project Layout

- `app.py` — Cloudio Studio backend, hardware worker loop, OLED Display Switcher, Pomodoro, IR Wave, Night Mode, and HTTP server.
- `netcheck.py` — 3-layer network monitor and Cloudflare speed test engine.
- `watchdog.py` — Multi-host / service watchdog (`ping`, `tcp`, `http`) with outage history.
- `weather.py` — Open-Meteo live local weather service.
- `cloudio.py` — Standalone `Cloudio` Python driver class (`atexit` buzzer shutoff, SSD1306 sleep/contrast).
- `demo.py` — CLI tool for testing sensors and actuators.
- `web/` — Web UI assets (`index.html`, `style.css`, `app.js`).
- `firmware/cloudio_spi.c` & `firmware/Makefile` — ATmega32U4 SPI slave firmware (`1610` bytes flash, `12` bytes SRAM).
- `flash_spi.sh` & `restore_stock.sh` — ISP flash and stock firmware restore scripts.
- `cloudio-studio.service.example` — `systemd` unit template.
