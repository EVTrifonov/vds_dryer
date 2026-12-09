# VDS Dryer

Filament dryer plugin for **Flashforge VDS** on **Z-Mod** firmware.

Controls the dual-chamber VDS drying box via UART, exposes temperature and humidity as virtual sensors in Fluidd, and provides G-code macros for starting, stopping, and monitoring drying sessions.

## Features

- **Dual-chamber control** — independent or simultaneous drying for chambers A and B
- **Virtual sensors** — temperature and humidity appear in Fluidd's sensor panel and graphs
- **Auto-dehumidification** — configurable humidity threshold and target
- **3 presets** — stored in the dryer's EEPROM, editable via macros
- **Pre-print check** — warns if filament humidity exceeds the threshold before printing
- **Telegram notifications** — state changes, progress, errors (requires `notify` or `telegram_notify` plugin)

## Compatibility

- **Printers**: Creator 5, Creator 5 Pro (with VDS drying box connected via 4-pin cable)
- **Firmware**: Z-Mod 1.7.x+

> The VDS drying box connects to `/dev/ttyS3` on Creator 5 series. Serial port may changed in config.

## Installation

1. Add moonraker.conf configuration

```ini
[update_manager vds_dryer]
type: git_repo
channel: dev
path: /root/printer_data/config/mod_data/plugins/vds_dryer
origin: https://github.com/EVTrifonov/vds_dryer
is_system_service: False
primary_branch: main
```

2. Update vds_dryer repo
3. Execute command: ENABLE_PLUGIN name=vds_dryer

## Uninstallation

Execute command: DISABLE_PLUGIN name=vds_dryer

## Configuration

Edit `mod_data/plugins/vds_dryer/vds_dryer.cfg` (or override in `printer.cfg`):

| Parameter | Default | Description |
|-----------|---------|-------------|
| `serial` | `/dev/ttyS3` | UART port |
| `baud` | `115200` | Baud rate |
| `poll_interval` | `5.0` | Status poll interval (seconds) |
| `timeout` | `2.0` | UART timeout (seconds) |
| `default_temp` | `55` | Default drying temperature (°C, 45–85) |
| `default_time` | `240` | Default drying time (minutes, 60–2880) |
| `dehumidification_threshold` | `50` | Auto-dehumidification start threshold (%) |
| `target_humidity` | `30` | Auto-dehumidification target (%) |
| `enable_virtual_sensors` | `True` | Register temperature/humidity sensors |
| `telegram_notify` | `True` | Send Telegram notifications |
| `telegram_macro` | `TGNOTIFY` | Notification macro name |
| `telegram_preprint_notify` | `False` | Send pre-print warning to Telegram |
| `telegram_progress_interval` | `30` | Progress notification interval (minutes, 0=off) |
| `sync_fluidd_category` | `True` | Auto-create "VDS Dryer" category in Fluidd |

## Macros

| Macro |  Description |
|-------|-------------|
| `VDS_START` | Start drying (CHAMBER, TEMP, MINS) |
| `VDS_START_PRESET` | Start by preset (PRESET 1–3, CHAMBER) |
| `VDS_STOP` | Stop drying (CHAMBER) |
| `VDS_PAUSE` | Pause drying (CHAMBER) |
| `VDS_HUMIDITY_MODE` | Toggle auto-dehumidification (CHAMBER, ENABLE) |
| `VDS_SET_HUMIDITY_LIMITS` | Set thresholds (THRESHOLD, TARGET) |
| `VDS_SET_PRESET` | Edit preset (PRESET, TEMP, MINS) |
| `VDS_STATUS` | Show full status |
| `VDS_REMAINING` | Show remaining time (CHAMBER) |
| `VDS_CHECK_PREPRINT` | Pre-print humidity check (CHAMBER) |
| `VDS_GET_CONFIG` | Read presets and thresholds from EEPROM |
| `VDS_CLEAR_COUNTERS` | Reset cumulative counters |
| `VDS_FAN` | Control fans (ENABLE 0/1) |
| `VDS_RAW` | Send raw command (debug) |
| `VDS_FACTORY_RESET` | Factory reset (CONFIRM=YES) |

`CHAMBER`: `0` or `AB` = both, `1` or `A` = chamber A, `2` or `B` = chamber B.

## Protocol Reference

Based on [Flashforge VDS protocol documentation](https://gitlab.com/parallel-7/flashforge-api-docs/-/wikis/Creator-5-VDS-Drying-Box).

| Command | Description |
|---------|-------------|
| `M10 C<ch> L<temp> S<mins>` | Start drying |
| `M11 C<ch>` | Stop drying |
| `M12 C<ch>` | Pause drying |
| `M13 C<ch> L<0\|1>` | Humidity mode on/off |
| `M14` | Status poll (both chambers) |
| `M15` | Clear cumulative counters |
| `M16` | Firmware version |
| `M18 C<0\|1>` | Fan control (inverted logic) |
| `M20` | Factory reset |
| `M21 A..J` | Write configuration |
| `M22` | Read configuration |