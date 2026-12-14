# ESP32 MicroPython Thermostat (Microstat)

A smart thermostat built with MicroPython for ESP32 (ESP32-C6), featuring temperature control, WiFi connectivity, Home Assistant MQTT auto-discovery, persistent settings, and an OLED display with a rotary encoder interface.

## Features

- **Temperature Control**: Automated heating control via active-low relay (`±0.4` °C hysteresis, `60` s minimum switch interval with deferred switching, and sensor-fault fail-safe)
- **Environmental Monitoring**: BME280 sensor (`5` s polling with a 10-sample moving average, error recovery, and fault reporting) for temperature, humidity, and pressure
- **User Interface**: SH1106 128×64 OLED display with mode icons, `°C` formatting, subtle WiFi/MQTT status indicators, and rotary encoder + button control
- **Connectivity**: Roaming-resilient WiFi (`PM_NONE`) and MQTT integration with Home Assistant device auto-discovery and LWT availability
- **Operating Modes**: Three thermostat modes (`auto`, `heat`, `off`)
- **Persistent Settings & Config**: Mode, target temperature (`files/state.json`), and unified device/network configuration (`files/config.json`) persist across reboots, power loss, and updates with automatic rollback protection
- **Watchdog Protection**: 60 s hardware watchdog (`WDT`) in the main loop

## Hardware Requirements

### Components
- ESP32 variant (tested on an ESP32-C6-Zero)
- BME280 temperature/humidity/pressure sensor (`0x76`)
- SH1106 128×64 I2C OLED display (`0x3c`, optional)
- Rotary encoder with push button
- Active-low relay module (for heating control)

### Pin Configuration

| Component | Pin | ESP32 Pin |
|-----------|-----|-----------|
| Rotary Encoder CLK | Input | GPIO 2 |
| Rotary Encoder DT | Input | GPIO 3 |
| Rotary Encoder SW | Input | GPIO 4 |
| Relay Control | Output (Active-Low) | GPIO 5 |
| I2C SCL | I2C Clock | GPIO 22 |
| I2C SDA | I2C Data | GPIO 21 |

## Software Requirements

### Fleet Management Web App (Docker)

To monitor logs across reboots, edit device/WiFi/MQTT/peripheral config remotely, reboot, and push OTA updates to all thermostats from one web UI:

1. Copy `server/.env.template` to `server/.env` and set your MQTT broker host/credentials (`MQTT_HOST`, `MQTT_USER`, `MQTT_PASSWORD`, `PORT`, and optional `PUBLIC_BASE_URL` for LAN OTA downloads).
2. Start the container:
   ```bash
   cd server
   docker compose up -d --build
   ```
3. Open `http://<your-server-ip>:8080` in your browser.

## Development Environment
- Python 3.14+
- MicroPython 1.29+ firmware on ESP32 (`ESP32_GENERIC_C6` for ESP32-C6)
- `mpremote` tool for deployment (and `esptool` if flashing MicroPython firmware)

### Python Dependencies
These are only required for local development tooling and IDE type stubs.
See `requirements.txt`:
```
micropython-esp32-stubs==1.29.0.post1
micropython-stdlib-stubs==1.29.0.post2
mpremote==1.29.0
platformdirs==4.14.10
pyserial==3.5
```

## Installation

### 1. Setup Development Environment
```bash
# Clone repository
git clone <repository-url>
cd microstat

# Create virtual environment
python -m venv .venv
source ./.venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Device
Copy `template.config.py` to `src/config.py` and update it with your settings.
`ID` should be unique in your MQTT environment:

```python
# src/config.py
from micropython import const

ID = const("your_thermostat_id")
WLAN_SSID = const("your_wifi_ssid")
WLAN_PASSWORD = const("your_wifi_password")
MQTT_BROKER = const("your_homeassistant_host")
MQTT_USER = const("your_mqtt_user")
MQTT_PASSWORD = const("your_mqtt_password")

ENABLE_DISPLAY = const(True)
ENABLE_ROTARY_ENCODER = const(True)
```

### 3. Flash to ESP32
```bash
# Make flash script executable (if needed)
chmod +x flash.sh

# Flash the device
./flash.sh
```

> **Note:** `flash.sh` wipes the board filesystem (`mpremote fs rm -rf :./`) before copying `src/*`, which also clears any saved `files/state.json` and `files/discovery.json` (`boot.py` regenerates `files/discovery.json` on startup).

## Project Structure

```
microstat/
├── src/
│   ├── __init__.py
│   ├── main.py                 # Main application entry point & WDT loop
│   ├── version.py              # Firmware/app semantic version
│   ├── config.py               # Bootstrap device configuration (WLAN, MQTT)
│   ├── boot.py                 # OTA boot rollback & HA MQTT discovery generator
│   ├── ota.py                  # HTTP/SHA-256 app-level OTA updater
│   ├── thermostat.py           # BME280 sensor polling & moving average
│   ├── display.py              # SH1106 OLED UI & status/mode icons
│   ├── rotary_encoder.py       # Rotary encoder & button IRQ handling
│   ├── relay.py                # Active-low relay control logic
│   ├── state.py                # Application state store & temperature limits
│   ├── app_config.py           # Persistent JSON config & rollback guard
│   ├── persistence.py          # Atomic, debounced flash persistence
│   ├── logger.py               # In-memory ring-buffer & MQTT logger
│   ├── mode.py                 # Thermostat operating modes
│   ├── wlan.py                 # WiFi connection & roaming handling
│   ├── mqtt.py                 # MQTT client, keepalive, & topics
│   ├── asyncio_extensions.py   # Async event subscription utilities
│   └── lib/
│       ├── __init__.py
│       ├── bme280.py           # BME280 sensor driver
│       ├── sh1106.py           # SH1106 display driver
│       └── umqtt/
│           ├── __init__.py
│           └── simple.py       # Lightweight MQTT client (micropython-lib)
├── template.config.py          # Configuration template
├── flash.sh                    # Deployment script
├── requirements.txt            # Python dependencies
├── server/                     # Central Docker fleet management web app
│   ├── Dockerfile
│   ├── docker-compose.yml
│   ├── .env.template           # Environment template (copy to server/.env)
│   ├── requirements.txt
│   └── app/
│       ├── main.py             # FastAPI backend, MQTT bridge, & OTA server
│       ├── db.py               # SQLite device & persistent log store
│       ├── ota_builder.py      # SHA-256 OTA manifest & file bundler
│       └── static/index.html   # Fleet dashboard UI
└── README.md                   # This file
```

## Usage

### Physical Interface
- **Rotary Encoder**: Adjust target temperature (`±0.5` °C steps, `7.0`–`25.0` °C)
- **Button**: Cycle through operating modes (`auto` → `heat` → `off`)
- **Display**:
  - Top-left: Mode icon (cycle arrows for `auto`, flame for `heat`, power symbol for `off`)
  - Top-right: Subtle WiFi (`7×5` wave icon / dot when offline) and MQTT (`5×5` `M` / dot when offline) indicators
  - Center: Current temperature (`°C`), or `ERR!` / `CHECK SENSOR` if the BME280 fails for `60` s
  - Bottom-left: Target temperature (`°C`)
  - Bottom-right: Current humidity (`%`)

### MQTT Topics
- `homeassistant/device/<id>/config`: Home Assistant MQTT device discovery payload (retained)
- `<id>/status`: Availability status (`online` / `offline` LWT, retained)
- `<id>/target_temp/set`: Set target temperature (`7.0`–`25.0`)
- `<id>/target_temp/state`: Current target temperature
- `<id>/mode/set`: Set operating mode (`auto`, `heat`, `off`)
- `<id>/mode/state`: Current operating mode
- `<id>/action`: Current HVAC action (`heating`, `idle`, `off`)
- `<id>/sensor/temperature`: Current temperature (°C)
- `<id>/sensor/humidity`: Current humidity (%)
- `<id>/sensor/pressure`: Current pressure (hPa)
- `<id>/sensor/error`: BME280 sensor fault diagnostic (`ON` / `OFF`)
- `<id>/log`: Live JSON log stream (`{"t", "lvl", "src", "msg"}`)
- `<id>/logs/get`: Request buffered log history dump
- `<id>/logs/response`: Full JSON log ring buffer response (`{"count", "entries"}`)
- `<id>/config/get`: Request current sanitized device config & MAC
- `<id>/config/set`: Update config JSON (`id`, `wlan_*`, `mqtt_*`, `enable_display`, `enable_rotary_encoder`, `threshold`, `min_switch_interval_ms`, `heat_mode_max_temp`, `log_to_mqtt`)
- `<id>/config/state`: Current sanitized configuration & device MAC (`retained`)
- `<id>/config/enable_display/set` & `/state`: Toggle OLED display (`ON` / `OFF`)
- `<id>/config/enable_rotary_encoder/set` & `/state`: Toggle rotary encoder (`ON` / `OFF`)
- `<id>/system/reboot`: Trigger remote reboot (`PRESS`)
- `<id>/system/rssi`: WiFi signal strength (`dBm`)
- `<id>/system/version`: Current `APP_VERSION` (`retained`)
- `<id>/ota/set`: Trigger OTA update (`{"version", "manifest_url"}`)
- `<id>/ota/state`: Current OTA progress/status (`idle`, `downloading`, `verifying`, `applying`, `rebooting`, `error`)

### Operating Modes
The thermostat supports three modes controlled via the button or MQTT:
- **Off (`off`)**: Heating disabled
- **Heat (`heat`)**: Heating enabled up to the `25.0` °C safety limit
- **Auto (`auto`)**: Automatic heating around the target temperature

## Temperature Control

### Target Temperature Range
- **Minimum**: `7.0` °C
- **Maximum**: `25.0` °C
- **Step Size**: `0.5` °C

### Control Logic
In `auto` mode, the thermostat compares the moving-average current temperature with the target temperature using a `±0.4` °C hysteresis threshold (turns on at `<= target - 0.4` °C, turns off at `>= target + 0.4` °C). Relay switches are rate-limited to at least `60` seconds between transitions to protect heating hardware.

## Fleet Management Web App (Docker)

To monitor logs across reboots, edit device/WiFi/MQTT/peripheral config remotely, reboot, and push OTA updates to all thermostats from one web UI:

1. Copy `server/.env.template` to `server/.env` and set your MQTT broker host/credentials (`MQTT_HOST`, `MQTT_USER`, `MQTT_PASSWORD`, `PORT`, and optional `PUBLIC_BASE_URL` for LAN OTA downloads).
2. Start the container:
   ```bash
   cd server
   docker compose up -d --build
   ```
3. Open `http://<your-server-ip>:8080` in your browser.

## Development

### Testing
```bash
# Connect to device for debugging
mpremote
```

### Code Style
- Use type hints where possible
- `asyncio` event loop for concurrent operations
- Event-driven architecture with subscriptions and centralized `State`

### Dependencies
The project uses:
- **MicroPython**: Python implementation for microcontrollers
- **Asyncio**: Event loop for concurrent operations
- **MQTT**: Message queuing (`umqtt.simple`) for telemetry and Home Assistant discovery
- **I2C**: Communication protocol for the BME280 sensor and SH1106 display

## Troubleshooting

### Common Issues

1. **WiFi Connection Fails**
   - Check `WLAN_SSID` and `WLAN_PASSWORD` in `src/config.py`
   - Verify 2.4 GHz network availability and signal strength

2. **MQTT Connection Issues**
   - Verify `MQTT_BROKER`, `MQTT_USER`, and `MQTT_PASSWORD` in `src/config.py`
   - Check network connectivity and confirm the broker is reachable

3. **Display Not Working**
   - Check I2C connections (`SCL` GPIO 22 / `SDA` GPIO 21)
   - Verify power supply and `0x3c` I2C address

4. **Sensor Reading Errors**
   - Verify BME280 wiring and power supply
   - Confirm `0x76` I2C address and check for bus conflicts

## License

This project is licensed under the MIT License.
