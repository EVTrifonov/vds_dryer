# VDS Dryer — dual-chamber filament dryer Flashforge VDS.
# Partially based on documentation from https://gitlab.com/parallel-7/flashforge-api-docs/-/wikis/Creator-5-VDS-Drying-Box
#

import csv
import json
import logging
import os
import re
import serial
import threading
import time
import urllib.request

#
TEMPERATURE_MIN, TEMPERATURE_MAX = 45, 85
TIME_MIN, TIME_MAX = 60, 2880
HUMIDITY_MIN, HUMIDITY_MAX = 5, 95
PRESET_MIN, PRESET_MAX = 1, 3

#
CH_A, CH_B, CH_BOTH = 0, 1, 2
STATE_OFF, STATE_HUMIDITY, STATE_TIMER = 0, 1, 2

# M14 status field order according to the VDS protocol (fields 1..11).
M14_STATUS_FIELDS = (
    'internal',          # 1: internal run-state, ignored
    'state',             # 2: 0=off, 1=humidity mode, 2=timer mode
    'humidity',          # 3: relative humidity, %
    'temperature',       # 4: current temperature, °C
    'remaining_min',     # 5: remaining time, min
    'humidity_mode',     # 6: humidity auto-mode enabled
    'cumulative_min',    # 7: cumulative operating time, min
    'fault_humidity',    # 8: humidity sensor fault
    'fault_thermistor',  # 9: thermistor open/short circuit (T reads 0)
    'fault_overtemp',    # 10: overtemperature > 99.99 °C
    'fault_fan',         # 11: fan fault
)
M14_STATUS_FIELD_COUNT = len(M14_STATUS_FIELDS)

# M22 response order; the same positions map to M21 parameters A through J.
M22_CONFIG_FIELDS = (
    'dehumidification_threshold',  # 1 / A: dehumidification start threshold, %
    'target_humidity',             # 2 / B: target humidity, %
    'finish_sound_enabled',        # 3 / C: finish sound enabled
    'finish_notify_enabled',       # 4 / D: finish notification enabled
    'preset_1_temperature',        # 5 / E: preset 1 temperature, °C
    'preset_1_minutes',            # 6 / F: preset 1 duration, minutes
    'preset_2_temperature',        # 7 / G: preset 2 temperature, °C
    'preset_2_minutes',            # 8 / H: preset 2 duration, minutes
    'preset_3_temperature',        # 9 / I: preset 3 temperature, °C
    'preset_3_minutes',            # 10 / J: preset 3 duration, minutes
)
M22_CONFIG_FIELD_COUNT = len(M22_CONFIG_FIELDS)

PRESET_CONFIG_FIELDS = {
    1: ('preset_1_temperature', 'preset_1_minutes'),
    2: ('preset_2_temperature', 'preset_2_minutes'),
    3: ('preset_3_temperature', 'preset_3_minutes'),
}

FAULT_KEYS = (
    ('fault_humidity',   "humidity sensor"),
    ('fault_thermistor', "thermistor"),
    ('fault_overtemp',   "overtemp >100°C"),
    ('fault_fan',        "fan"),
)

RESPONSE_RE = re.compile(r"(?<![A-Za-z])(?P<command>M\d+)\s+(?P<status>ok)\.")
M14_BLOCK_RE = re.compile(r"\s*\d+\s+A:\s*(.*?)\s+B:\s*(.*?)\s*$")

MOONRAKER_URL = "http://127.0.0.1:7125"
FLUIDD_CATEGORY_NAME = "VDS Dryer"
FLUIDD_CATEGORY_ID = "vds-dryer-cat-01"

COLOR_START = '#4caf50'
COLOR_STOP = '#ff5252'
COLOR_PAUSE = '#ffa726'
COLOR_INFO = '#29b6f6'
COLOR_DEBUG = '#A5A5A5'
COLOR_DANGER = '#d32f2f'

# VdsDryer
class VdsDryer:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')

        self._load_config(config)
        self._init_state()
        self._macro_specs = self._build_macro_specs()
        self._register_commands()
        self._register_runtime_macros(config)
        self._register_moonraker_sensors(config)

        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        self.printer.register_event_handler("klippy:disconnect", self._handle_disconnect)

    def _load_config(self, config):
        lang = config.get('lang', 'en')
        self.i18n = VdsTranslator(lang)
        self._ = self.i18n.t

        self.serial_port = config.get('serial', '/dev/ttyS3')
        self.baudrate = config.getint('baud', 115200)
        self.poll_interval = config.getfloat('poll_interval', 5.0, minval=1.0)
        self.timeout = config.getfloat('timeout', 2.0, minval=0.5)

        self.default_temp = config.getint('default_temp', 55, minval=TEMPERATURE_MIN, maxval=TEMPERATURE_MAX)
        self.default_time = config.getint('default_time', 240, minval=TIME_MIN, maxval=TIME_MAX)

        self.tg_notify = config.getboolean('telegram_notify', True)
        self.tg_macro = config.get('telegram_macro', 'TGNOTIFY')
        self.tg_preprint_notify = config.getboolean('telegram_preprint_notify', False)
        self.tg_progress_interval = config.getint('telegram_progress_interval', 30, minval=0)

    def _hms(self, minutes):
        h, m = divmod(minutes, 60)

        if h and m:
            return self._("%d h %02d min", h, m)
        if h:
            return self._("%d h", h)

        return self._("%d min", m)

    def _on_off(self, enabled):
        return self._("ON") if enabled else self._("OFF")

    def _format_temperature_range(self, current, target):
        if current is None and target is None:
            return self._("?°C → ?°C")
        if current is None:
            return self._("?°C → %d°C", target)
        if target is None:
            return self._("%d°C → ?°C", current)
        return self._("%d°C → %d°C", current, target)

    def _chamber_message(self, label, template, *args):
        return self._("VDS Chamber %s: " + template, label, *args)

    def _build_macro_specs(self):
        ch_hint = self._("CHAMBER: 0/AB=Both, 1/A=Chamber A, 2/B=Chamber B")

        return (
            ('VDS_START',
             self._("Start drying (%s)", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{% set temp = params.TEMP|default(printer.vds_dryer.default_temp) %}\n"
             "{% set mins = params.MINS|default(printer.vds_dryer.default_time) %}\n"
             "{cmd} CHAMBER={ch} TEMP={temp} MINS={mins}",
             COLOR_START),

            ('VDS_START_PRESET',
             self._("Start drying using preset (PRESET: 1..3 | %s)", ch_hint),
             "{% set p = params.PRESET|default(1) %}\n"
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} PRESET={p} CHAMBER={ch}",
             COLOR_START),

            ('VDS_STOP',
             self._("Stop drying (%s)", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} CHAMBER={ch}",
             COLOR_STOP),

            ('VDS_PAUSE',
             self._("Pause drying (%s)", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} CHAMBER={ch}",
             COLOR_PAUSE),

            ('VDS_HUMIDITY_MODE',
             self._("Humidity auto-mode (%s | ENABLE: 0/1, omit ENABLE to show current mode). ENABLE=0 also stops the chamber", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} CHAMBER={ch}{% if params.ENABLE is defined %} ENABLE={params.ENABLE}{% endif %}"),

            ('VDS_CONFIG',
             self._("Show or set dryer config (THRESHOLD/TARGET: 5..95, SOUND/NOTIFY: 0/1)"),
             "{% set _threshold = params.THRESHOLD|default(none) %}\n"
             "{% set _target = params.TARGET|default(none) %}\n"
             "{% set _sound = params.SOUND|default(none) %}\n"
             "{% set _notify = params.NOTIFY|default(none) %}\n"
             "{cmd}"
             "{% if _threshold is not none %} THRESHOLD={_threshold}{% endif %}"
             "{% if _target is not none %} TARGET={_target}{% endif %}"
             "{% if _sound is not none %} SOUND={_sound}{% endif %}"
             "{% if _notify is not none %} NOTIFY={_notify}{% endif %}"),

            ('VDS_SET_PRESET',
             self._("Edit built-in preset (PRESET: 1..3 | TEMP: 45..85 | MINS: 60..2880)"),
             "{% set p = params.PRESET|default(none) %}\n"
             "{% set t = params.TEMP|default(55) %}\n"
             "{% set m = params.MINS|default(480) %}\n"
             "{cmd}{% if p is not none %} PRESET={p}{% endif %} TEMP={t} MINS={m}"),

            ('VDS_STATUS',
             self._("Show current dryer status (%s)", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} CHAMBER={ch}",
             COLOR_INFO),

            ('VDS_STATS',
             self._("Show cumulative operating time (%s)", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} CHAMBER={ch}",
             COLOR_INFO),

            ('VDS_CHECK_PREPRINT',
             self._("Pre-print humidity check (%s)", ch_hint),
             "{% set ch = params.CHAMBER|default('0') %}\n"
             "{cmd} CHAMBER={ch}",
             COLOR_INFO),

            ('VDS_RESET_STATS',
             self._("Reset dryer operating time counters"),
             "{cmd}",
             COLOR_DANGER),

            ('VDS_FAN',
             self._("Fan control (ENABLE: 0/1)"),
             "{% set en = params.ENABLE|default(1) %}\n"
             "{cmd} ENABLE={en}"),

            ('VDS_RAW',
             self._("Send raw command and show response (debug)"),
             '{% set c = params.CMD|default("M14") %}\n'
             '{cmd} CMD="{c}"',
             COLOR_DEBUG),

            ('VDS_FACTORY_RESET',
             self._("Reset dryer to factory defaults (CONFIRM=YES)"),
             "{% set c = params.CONFIRM|default('NO') %}\n"
             "{cmd} CONFIRM={c}",
             COLOR_DANGER)
        )

    def _init_state(self):
        self.lock = threading.Lock()
        self._config_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._worker_sem = threading.BoundedSemaphore(4)

        self.firmware_version = "unknown"
        self.poll_timer = None

        self.status = {
            'data_valid': False,
            'chamber_a': self._empty_chamber(),
            'chamber_b': self._empty_chamber(),
        }

        self.temperature_sensors = {}
        self.moonraker_sensor_objects = {}
        self.runtime_macros = {}

        self._sensor_lock = threading.Lock()
        self._last_conn_state = None
        self._connection_generation = 0
        self._open_error_logged = False

        self._last_progress_notify = {'a': 0.0, 'b': 0.0}
        self._prev_state = {'a': None, 'b': None}
        self._prev_faults = {'a': 0, 'b': 0}

    @staticmethod
    def _empty_chamber():
        return {
            'state': STATE_OFF,
            'humidity': 0,
            'temperature': 0,
            'target_temperature': None,
            'remaining_min': 0,
            'humidity_mode': 0,
            'cumulative_min': 0,
            'fault_humidity': 0,
            'fault_thermistor': 0,
            'fault_overtemp': 0,
            'fault_fan': 0,
        }

    def _snapshot(self):
        with self._state_lock:
            return {
                'data_valid': self.status['data_valid'],
                'chamber_a': dict(self.status['chamber_a']),
                'chamber_b': dict(self.status['chamber_b']),
            }

    def get_status(self, eventtime):
        snap = self._snapshot()
        snap['firmware'] = self.firmware_version
        snap['default_temp'] = self.default_temp
        snap['default_time'] = self.default_time
        return snap

    #
    def _register_commands(self):
        for name, _desc, _body, *_rest in self._macro_specs:
            self.gcode.register_command('_' + name, getattr(self, 'cmd_' + name))

    def _register_runtime_macros(self, config):
        """Creates public [gcode_macro VDS_...] macros in memory without writing to disk."""
        fileconfig = config.fileconfig
        self.printer.load_object(config, 'gcode_macro')

        for name, desc, body, *_rest in self._macro_specs:
            obj_name = 'gcode_macro ' + name

            if '{cmd}' not in body:
                raise ValueError("VDS: marker {cmd} missing in macro %s" % name)

            body = body.replace('{cmd}', '_' + name)

            if self.printer.lookup_object(obj_name, None) is not None:
                raise self.printer.config_error("VDS: macro %s already exists." % name)

            if not fileconfig.has_section(obj_name):
                fileconfig.add_section(obj_name)

            fileconfig.set(obj_name, 'description', desc)
            fileconfig.set(obj_name, 'gcode', body)

            sub_config = config.getsection(obj_name)
            sub_config.get('description', desc)
            sub_config.get('gcode', body)

            macro = VdsRuntimeGCodeMacro(self.printer, config, name, desc, body)

            self.runtime_macros[name] = macro
            self.printer.add_object(obj_name, macro)

    #
    def _register_moonraker_sensors(self, config):
        heaters = self.printer.load_object(config, 'heaters')
        fileconfig = config.fileconfig

        for key, display_name in (('a', 'VDS_Chamber_A'), ('b', 'VDS_Chamber_B')):
            sensor = VdsVirtualSensor(display_name)
            self.temperature_sensors[key] = sensor
            heaters.add_sensor_factory(sensor.name, lambda cfg, s=sensor: s)

            section = 'temperature_sensor ' + sensor.name
            if not fileconfig.has_section(section):
                fileconfig.add_section(section)
                fileconfig.set(section, 'sensor_type', sensor.name)
                fileconfig.set(section, 'min_temp', str(int(sensor.min_temp)))
                fileconfig.set(section, 'max_temp', str(int(sensor.max_temp)))
                self.printer.load_object(config, section)

            humidity_object = VdsMoonrakerHumidityObject(self, key, display_name)
            moonraker_obj = humidity_object.moonraker_obj
            if fileconfig.has_section(moonraker_obj):
                logging.warning(
                    "VDS Dryer: cannot register Moonraker humidity adapter '%s'; "
                    "a config section with that name already exists",
                    moonraker_obj
                )
            elif self.printer.lookup_object(moonraker_obj, None) is not None:
                logging.warning(
                    "VDS Dryer: cannot register Moonraker humidity adapter '%s'; "
                    "a printer object with that name already exists",
                    moonraker_obj
                )
            else:
                self.printer.add_object(moonraker_obj, humidity_object)
                self.moonraker_sensor_objects[moonraker_obj] = humidity_object

    def _restore_moonraker_sensors(self):
        for name, sensor in self.moonraker_sensor_objects.items():
            if self.printer.lookup_object(name, None) is None:
                self.printer.add_object(name, sensor)
                logging.info("VDS Dryer: restored Moonraker sensor object '%s'", name)

    #
    def _run_async(self, fn, on_error=None, notify_if_busy=True):
        def wrapper():
            try:
                logging.debug("VDS Dryer: async operation started: %s", getattr(fn, '__name__', 'anonymous'))
                fn()
                logging.debug("VDS Dryer: async operation finished: %s", getattr(fn, '__name__', 'anonymous'))
            except self.gcode.error as e:
                logging.warning("VDS Dryer: async G-code error: %s", e)
                if on_error is not None:
                    on_error(str(e))
                else:
                    self._notify_async(str(e), is_error=True)
            except Exception as e:
                logging.exception("VDS Dryer: async operation error")
                text = self._("VDS: internal error: %s", e)
                if on_error is not None:
                    on_error(text)
                else:
                    self._notify_async(text, is_error=True)
            finally:
                self._worker_sem.release()

        if not self._worker_sem.acquire(blocking=False):
            text = self._("VDS: too many concurrent operations, try again later.")
            if on_error is not None:
                on_error(text)
            elif notify_if_busy:
                self._notify_async(text, is_error=True)
            return

        threading.Thread(target=wrapper, daemon=True).start()

    @staticmethod
    def _respond(gcmd, text, is_error=False):
        if is_error:
            gcmd.respond_raw("!! " + text)
        else:
            gcmd.respond_info(text)
        logging.debug(
            "VDS Dryer: G-code response: %s%s",
            "ERROR " if is_error else "",
            text
        )

    def _respond_async(self, gcmd, text, is_error=False):
        if not text:
            return

        def cb(eventtime):
            try:
                self._respond(gcmd, text, is_error=is_error)
            except Exception:
                logging.exception("VDS Dryer: gcode response error")

        self.reactor.register_async_callback(cb)

    def _schedule_telegram_script(self, script):
        cmd_name = script.split()[0]
        deadline = self.reactor.monotonic() + 10.0

        def cb(eventtime):
            macro = self.printer.lookup_object('gcode_macro ' + cmd_name, None)

            if getattr(macro, 'in_script', False):
                if eventtime >= deadline:
                    logging.error(
                        "VDS Dryer: Telegram macro '%s' stayed active; notification was dropped",
                        cmd_name
                    )
                    return self.reactor.NEVER
                return eventtime + 0.1

            try:
                self.gcode.run_script_from_command(script)
            except Exception as e:
                logging.error("VDS Dryer: Telegram script execution failed: %s", e)

            return self.reactor.NEVER

        self.reactor.register_timer(cb, self.reactor.monotonic() + 0.1)

    def _notify_async(self, text, is_error=False, telegram=False):
        if not text:
            return

        gcode = self.gcode
        script = self._build_tg_script(text) if telegram else None

        def cb(eventtime):
            try:
                self._respond(gcode, text, is_error=is_error)

                if script is not None:
                    cmd_name = script.split()[0]

                    if cmd_name in gcode.gcode_handlers:
                        self._schedule_telegram_script(script)
                    else:
                        logging.warning("VDS Dryer: Telegram macro '%s' not found, skipping.", cmd_name)

            except Exception as e:
                logging.error("VDS Dryer: Critical error in notification callback: %s", e)

        try:
            self.reactor.register_async_callback(cb)
        except Exception as e:
            logging.error("VDS Dryer: Failed to register notification callback: %s", e)

    def _build_tg_script(self, text):
        if not self.tg_notify or not text:
            return None

        safe = (text.replace('\\', '\\\\')
                    .replace('"', '\\"')
                    .replace('\n', ' ')
                    .replace('\r', ' '))

        return '%s MSG="%s"' % (self.tg_macro, safe)

    def _notify(self, text, is_error=False, telegram=True):
        self._notify_async(text, is_error=is_error, telegram=telegram)

    #
    def _parse_chamber(self, raw_val):
        val = str(raw_val).strip().upper().replace(" ", "")

        if val in ('0', 'AB', 'A+B', 'BA', 'B+A', 'ALL', self._("ALL"), 'BOTH', self._("BOTH")):
            return CH_BOTH, self._("Both (A+B)")
        if val in ('1', 'A', 'А'):
            return CH_A, "A"
        if val in ('2', 'B', 'В', 'Б'):
            return CH_B, "B"

        raise self.gcode.error(self._("VDS: invalid chamber '%s'. Allowed: 0, AB, A+B, 1/A, 2/B", raw_val))

    def _selected_chambers(self, proto_ch, snap=None):
        snap = snap if snap is not None else self._snapshot()
        result = []

        if proto_ch in (CH_A, CH_BOTH):
            result.append(('A', snap['chamber_a']))
        if proto_ch in (CH_B, CH_BOTH):
            result.append(('B', snap['chamber_b']))

        return result

    def _get_chamber_faults(self, ch):
        faults = [self._(label) for field, label in FAULT_KEYS if ch[field]]
        mask = sum(ch[field] << i for i, (field, _label) in enumerate(FAULT_KEYS))
        return faults, mask

    def _format_chamber_state(self, ch):
        state = ch['state']
        remaining = self._hms(ch['remaining_min'])

        if state == STATE_OFF:
            text = self._("off")
        elif state == STATE_HUMIDITY:
            text = self._("humidity drying (%s left)", remaining)
        elif state == STATE_TIMER:
            text = self._("timer drying (%s left)", remaining)
        else:
            text = self._("mode %d (%s left)", state, remaining)

        faults, _mask = self._get_chamber_faults(ch)

        if faults:
            text += " " + self._("[FAULT: %s]", ", ".join(faults))

        return text

    def _send_command(self, cmd, attempts=5):
        cmd = cmd.strip()
        command = cmd.split()[0]
        payload = (cmd + "\n").encode('ascii')

        with self.lock:
            last_error = None

            for attempt in range(attempts):
                ser = None
                try:
                    ser = serial.Serial(
                        port=self.serial_port,
                        baudrate=self.baudrate,
                        bytesize=serial.EIGHTBITS,
                        parity=serial.PARITY_NONE,
                        stopbits=serial.STOPBITS_ONE,
                        timeout=self.timeout,
                        exclusive=False
                    )

                    logging.debug("VDS Dryer: UART TX: %r", payload)
                    time.sleep(0.25)
                    ser.write(payload)
                    ser.flush()

                    deadline = time.monotonic() + self.timeout
                    while True:
                        raw_line = ser.readline()
                        if not raw_line:
                            break

                        line = raw_line.decode('ascii', errors='ignore').strip()

                        if self._response_blocks(line, command):
                            logging.debug("VDS Dryer: UART RX for %s: %r", cmd, line)
                            return line

                        logging.debug("VDS Dryer: ignoring unrelated UART response: %r", line)

                        if time.monotonic() >= deadline:
                            break

                    last_error = "Timeout or invalid response"

                except serial.SerialException as e:
                    last_error = str(e)
                    logging.warning("VDS Dryer: UART error (attempt %d/%d): %s", attempt + 1, attempts, e)

                    if "busy" in str(e).lower():
                        time.sleep(0.25)
                        continue

                except Exception as e:
                    last_error = str(e)
                    logging.error("VDS Dryer: Unexpected UART error: %s", e)
                    break

                finally:
                    if ser is not None and ser.is_open:
                        try:
                            ser.close()
                        except Exception:
                            pass

                if attempt < attempts - 1:
                    time.sleep(0.25)

            logging.warning("VDS Dryer: Command %s failed after %d attempts. Last error: %s", cmd, attempts, last_error)
            return None

    def _exec_uart_cmd(self, cmd_str, refresh=True):
        reply = self._send_command(cmd_str)
        ok = bool(reply)

        logging.debug(
            "VDS Dryer: command %s result: ok=%s refresh=%s reply=%r",
            cmd_str, ok, refresh, reply
        )

        if ok and refresh:
            threading.Thread(target=self._poll_worker, daemon=True).start()

        return ok, reply

    def _fetch_firmware_version(self, attempts=5):
        if self.firmware_version != "unknown":
            return self.firmware_version

        fallback_version = None
        min_version_length = len("Vx.x.x")

        logging.info("VDS Dryer: requesting firmware version (M16), attempts=%d", attempts)

        for attempt in range(attempts):
            reply = self._send_command("M16", attempts=1)

            blocks = self._response_blocks(reply or "", "M16")
            if blocks:
                version = next((block.strip() for block in reversed(blocks) if block.strip()), "")
                logging.info(
                    "VDS Dryer: M16 reply (attempt %d/%d): %r",
                    attempt + 1,
                    attempts,
                    reply
                )

                if version and version.lower() not in ("unknown", "none", "null"):
                    if len(version) < min_version_length:
                        logging.warning(
                            "VDS Dryer: firmware version is too short (attempt %d/%d): %r",
                            attempt + 1,
                            attempts,
                            version
                        )
                    elif not any(ch.isspace() for ch in version):
                        self.firmware_version = version
                        logging.info("VDS Dryer: firmware version detected: %s", version)
                        return version
                    else:
                        fallback_version = version
            else:
                logging.info(
                    "VDS Dryer: M16 no response (attempt %d/%d)",
                    attempt + 1,
                    attempts
                )

            time.sleep(0.15)

        if fallback_version is not None:
            self.firmware_version = fallback_version

        return self.firmware_version

    # M21 / M22
    @staticmethod
    def _ints(block, expected):
        text = block.strip()
        if not re.fullmatch(r"-?\d+(?:\s+-?\d+)*", text):
            return None

        vals = [int(value) for value in text.split()]
        return vals if len(vals) == expected else None

    @staticmethod
    def _response_blocks(reply, command):
        markers = list(RESPONSE_RE.finditer(reply))
        blocks = []

        for index, marker in enumerate(markers):
            if marker.group('command') != command or marker.group('status') != 'ok':
                continue

            end = markers[index + 1].start() if index + 1 < len(markers) else len(reply)
            blocks.append(reply[marker.end():end])

        return blocks

    def _read_m22_config(self):
        with self._config_lock:
            return self._read_m22_config_locked()

    def _read_m22_config_locked(self):
        attempts = 5
        for attempt in range(attempts):
            reply = self._send_command("M22", attempts=1)

            nums = None
            for block in reversed(self._response_blocks(reply or "", "M22")):
                nums = self._ints(block, M22_CONFIG_FIELD_COUNT)
                if nums is not None:
                    break

            if nums is not None:
                return dict(zip(M22_CONFIG_FIELDS, nums))

            logging.warning(
                "VDS Dryer: no complete M22 config block (attempt %d/%d): %r",
                attempt + 1,
                attempts,
                reply
            )
            if attempt + 1 < attempts:
                time.sleep(0.2)

        return None

    def _send_m21_config(self, config):
        missing_fields = [name for name in M22_CONFIG_FIELDS if name not in config]
        if missing_fields or len(config) != M22_CONFIG_FIELD_COUNT:
            logging.error(
                "VDS Dryer: invalid M21 config: expected %d fields, got %d (missing: %s)",
                M22_CONFIG_FIELD_COUNT,
                len(config),
                ", ".join(missing_fields) or "none"
            )
            return False

        params = " ".join(
            "%s%d" % (chr(ord('A') + index), int(round(config[field])))
            for index, field in enumerate(M22_CONFIG_FIELDS)
        )
        cmd = "M21 " + params
        reply = self._send_command(cmd)
        return bool(self._response_blocks(reply or "", "M21"))

    def _update_m22_config(self, updates):
        with self._config_lock:
            config = self._read_m22_config_locked()
            if config is None:
                return None, 'read'

            for field, value in updates.items():
                if field not in M22_CONFIG_FIELDS:
                    raise ValueError("unknown VDS config field: %s" % field)
                config[field] = int(round(value))

            if not self._send_m21_config(config):
                return None, 'write'

            refreshed_config = self._read_m22_config_locked()
            if refreshed_config is None:
                return config, 'verify'

            return refreshed_config, None

    def _handle_ready(self):
        self._run_async(self._init_hardware_and_ui)

    def _init_hardware_and_ui(self):
        if self.tg_notify:
            handlers = getattr(self.gcode, 'gcode_handlers', {})
            macro_upper = self.tg_macro.upper()
            if macro_upper not in handlers:
                logging.warning(
                    "VDS Dryer: macro '%s' not found. "
                    "Install notify or telegram_notify plugin, "
                    "or disable telegram_notify in config."
                    % self.tg_macro
                )
                self.tg_notify = False

        self._poll_worker()

        snapshot = self._snapshot()
        if snapshot['data_valid']:
            self._fetch_firmware_version(attempts=2)

        snapshot = self._snapshot()

        if snapshot['data_valid'] or self.firmware_version != "unknown":
            msg = self._("VDS Dryer: connected (%s).", self.firmware_version)
        else:
            msg = self._("VDS Dryer: dryer not connected.")

        self._notify(msg)

        for _ in range(5):
            if self._sync_fluidd_category(timeout=2.0):
                self._fluidd_synced = True
                break
            time.sleep(2.0)

        self.reactor.register_async_callback(lambda et: self._start_poll_timer())

    def _start_poll_timer(self):
        if self.poll_timer is None:
            self.poll_timer = self.reactor.register_timer(
                self._poll_event,
                self.reactor.monotonic() + self.poll_interval
            )

    def _poll_event(self, eventtime):
        self._run_async(lambda: self._poll_worker(eventtime), notify_if_busy=False)
        return eventtime + self.poll_interval

    def _poll_worker(self, eventtime=None, wait_for_lock=False):
        if wait_for_lock:
            acquired = self._poll_lock.acquire(timeout=max(1.0, self.timeout * 3 + 0.5))
        else:
            acquired = self._poll_lock.acquire(blocking=False)

        if not acquired:
            logging.debug("VDS Dryer: skipped overlapping M14 poll")
            return False

        try:
            with self._state_lock:
                connection_generation = self._connection_generation

            for attempt in range(3):
                with self._state_lock:
                    if connection_generation != self._connection_generation:
                        return False

                reply = self._send_command("M14", attempts=1)

                if reply:
                    if self._parse_m14(
                            reply,
                            eventtime or self.reactor.monotonic(),
                            connection_generation
                    ):
                        return self._on_poll_success(connection_generation)

                    logging.warning(
                        "VDS Dryer: incomplete M14 response (attempt %d/3): %r",
                        attempt + 1,
                        reply
                    )

                    with self._state_lock:
                        if connection_generation != self._connection_generation:
                            return False
                else:
                    logging.warning(
                        "VDS Dryer: missing M14 response (attempt %d/3)",
                        attempt + 1
                    )

                if attempt < 2:
                    time.sleep(0.15)

            self._on_poll_failure()
            return False
        finally:
            self._poll_lock.release()

    def _on_poll_success(self, connection_generation):
        with self._state_lock:
            if connection_generation != self._connection_generation:
                return False

            was_disconnected = self._last_conn_state is False
            self._last_conn_state = True

        if was_disconnected:
            self.reactor.register_async_callback(
                lambda eventtime: self._restore_moonraker_sensors()
            )
            self._fetch_firmware_version(attempts=5)
            with self._state_lock:
                still_connected = (
                    connection_generation == self._connection_generation
                    and self.status['data_valid']
                )
            if still_connected:
                self._notify(self._("VDS Dryer: connection restored (%s).", self.firmware_version))

        return True

    def _on_poll_failure(self):
        with self._state_lock:
            disconnected = self._last_conn_state is True
            self._last_conn_state = False
            self.status['data_valid'] = False

        if disconnected:
            self._notify(self._("VDS Dryer: dryer is disconnected or not responding."), is_error=True)

        self._clear_virtual_sensors()

    def _clear_virtual_sensors(self):
        if not self.temperature_sensors:
            return

        eventtime = self.reactor.monotonic()
        with self._sensor_lock:
            for sensor in self.temperature_sensors.values():
                sensor.update_values(0.0, eventtime, 0.0, available=False)

    @staticmethod
    def _map_status_fields(vals):
        data = dict(zip(M14_STATUS_FIELDS, vals))
        data.pop('internal')
        return data

    def _parse_m14(self, reply, eventtime, connection_generation):
        chambers = None
        for block in reversed(self._response_blocks(reply, "M14")):
            match = M14_BLOCK_RE.fullmatch(block)
            if match is None:
                continue

            a_vals = self._ints(match.group(1), M14_STATUS_FIELD_COUNT)
            b_vals = self._ints(match.group(2), M14_STATUS_FIELD_COUNT)
            if a_vals is None or b_vals is None:
                continue

            chambers = {
                'a': self._map_status_fields(a_vals),
                'b': self._map_status_fields(b_vals),
            }
            break

        if chambers is None:
            logging.warning("VDS Dryer: no complete M14 A/B block in reply %r", reply)
            return False

        with self._state_lock:
            if connection_generation != self._connection_generation:
                logging.debug("VDS Dryer: discarded M14 response from previous connection")
                return False

            for key in ('a', 'b'):
                previous = self.status['chamber_' + key].get('target_temperature')
                chambers[key]['target_temperature'] = (
                    None if chambers[key]['state'] == STATE_OFF else previous
                )
            self.status['chamber_a'] = chambers['a']
            self.status['chamber_b'] = chambers['b']
            self.status['data_valid'] = True

        with self._sensor_lock:
            with self._state_lock:
                generation_is_current = connection_generation == self._connection_generation

            if generation_is_current:
                for key, chamber in chambers.items():
                    sensor = self.temperature_sensors.get(key)
                    if sensor is not None:
                        sensor.update_values(chamber['temperature'], eventtime, chamber['humidity'])

        self._check_events_and_notify(eventtime, chambers)
        return True

    def _check_events_and_notify(self, eventtime, chambers):
        for key, label in (('a', 'A'), ('b', 'B')):
            ch = chambers[key]
            cur_state = ch['state']
            prev_state = self._prev_state[key]

            if prev_state is not None and cur_state != prev_state:
                self._notify(self._chamber_message(
                    label,
                    "%s (T=%d°C, humidity=%d%%)",
                    self._format_chamber_state(ch),
                    ch['temperature'],
                    ch['humidity']
                ))

            running = cur_state in (STATE_HUMIDITY, STATE_TIMER)

            if (prev_state is None or prev_state == STATE_OFF) and running:
                self._last_progress_notify[key] = eventtime

            elif running and self.tg_progress_interval > 0:
                interval_sec = self.tg_progress_interval * 60.0

                if eventtime - self._last_progress_notify[key] >= interval_sec:
                    self._last_progress_notify[key] = eventtime

                    self._notify(self._chamber_message(
                        label,
                        "T=%d°C, humidity=%d%%, %s left",
                        ch['temperature'],
                        ch['humidity'],
                        self._hms(ch['remaining_min'])
                    ))

            self._prev_state[key] = cur_state
            faults, fault_mask = self._get_chamber_faults(ch)

            if fault_mask != 0 and fault_mask != self._prev_faults[key]:
                self._notify(self._chamber_message(label, "FAULT: %s", ", ".join(faults)), is_error=True)

            self._prev_faults[key] = fault_mask

    # Fluidd
    @staticmethod
    def _merge_fluidd_macros(existing, macro_specs):
        cfg = dict(existing) if isinstance(existing, dict) else {}

        categories = [dict(c) for c in cfg.get('categories', []) if isinstance(c, dict)]
        stored = [dict(m) for m in cfg.get('stored', []) if isinstance(m, dict)]
        changed = False

        cat_id = next((c.get('id') for c in categories
                       if c.get('name') == FLUIDD_CATEGORY_NAME), None)

        if not cat_id:
            cat_id = FLUIDD_CATEGORY_ID
            categories.append({'id': cat_id, 'name': FLUIDD_CATEGORY_NAME})
            changed = True

        retired_names = {
            'vds_get_config', 'vds_set_config', 'vds_set_humidity_limits',
            'vds_set_finish_options', 'vds_set_finish_sound', 'vds_set_finish_notify'
        }
        retained = []
        for entry in stored:
            name = str(entry.get('name', '')).lower()
            if name in retired_names and entry.get('categoryId') == cat_id:
                changed = True
                continue
            retained.append(entry)
        stored = retained

        by_name = {str(m.get('name', '')).lower(): m for m in stored}
        for name, color in macro_specs:
            entry = by_name.get(name.lower())
            if entry is None:
                entry = {'name': name, 'visible': True, 'categoryId': cat_id}
                if color:
                    entry['color'] = color
                stored.append(entry)
                changed = True
                continue

            if entry.get('name') != name:
                entry['name'] = name
                changed = True
            if entry.get('categoryId') != cat_id:
                entry['categoryId'] = cat_id
                changed = True
            if color and not entry.get('color'):
                entry['color'] = color
                changed = True

        cfg['categories'] = categories
        cfg['stored'] = stored
        return cfg, changed

    def _sync_fluidd_category(self, timeout=1.5):
        macro_specs = [
            (name, rest[0] if rest else None)
            for name, _description, _body, *rest in self._macro_specs
        ]

        try:
            url = "%s/server/database/item?namespace=fluidd&key=macros" % MOONRAKER_URL
            request = urllib.request.Request(url, method='GET')
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read().decode('utf-8'))
                current = data.get('result', {}).get('value') or {}

            merged, changed = self._merge_fluidd_macros(current, macro_specs)
            if not changed:
                logging.debug("VDS Dryer: Fluidd category already up to date")
                return True

            post_data = json.dumps({
                'namespace': 'fluidd',
                'key': 'macros',
                'value': merged,
            }).encode('utf-8')
            request = urllib.request.Request(
                "%s/server/database/item" % MOONRAKER_URL,
                data=post_data,
                headers={'Content-Type': 'application/json'},
                method='POST'
            )
            urllib.request.urlopen(request, timeout=timeout).close()
            logging.info("VDS Dryer: category '%s' synced with Fluidd", FLUIDD_CATEGORY_NAME)
            return True
        except Exception as error:
            logging.debug("VDS Dryer: Fluidd sync failed: %s", error)
            return False

    def _handle_disconnect(self):
        with self._state_lock:
            self._connection_generation += 1
            self._last_conn_state = False
            self.status['data_valid'] = False

        self._clear_virtual_sensors()

    def _get_temperature_arguments(self, gcmd):
        temp = gcmd.get_int('TEMP', self.default_temp, minval=TEMPERATURE_MIN, maxval=TEMPERATURE_MAX)
        mins = gcmd.get_int('MINS', self.default_time, minval=TIME_MIN, maxval=TIME_MAX)
        return temp, mins

    def _set_chamber_target(self, proto_ch, temp):
        with self._state_lock:
            if proto_ch in (CH_A, CH_BOTH):
                self.status['chamber_a']['target_temperature'] = temp
            if proto_ch in (CH_B, CH_BOTH):
                self.status['chamber_b']['target_temperature'] = temp

    def _format_start_response(self, proto_ch, temp, mins, snap, preset_num=None):
        lines = []
        for label, chamber in self._selected_chambers(proto_ch, snap):
            temperature_range = self._format_temperature_range(
                chamber['temperature'] if snap['data_valid'] else None,
                temp
            )
            if preset_num is None:
                line = self._chamber_message(
                    label, "drying started [T=%s, %s]", temperature_range, self._hms(mins)
                )
            else:
                line = self._chamber_message(
                    label, "started preset %d [T=%s, %s]", preset_num, temperature_range, self._hms(mins)
                )
            lines.append(line)
        return "\n".join(lines)

    def cmd_VDS_START(self, gcmd):
        proto_ch, _label = self._parse_chamber(gcmd.get('CHAMBER', '0'))
        temp, mins = self._get_temperature_arguments(gcmd)

        def work():
            self._poll_worker(wait_for_lock=True)
            before_start = self._snapshot()
            ok, reply = self._exec_uart_cmd("M10 C%d L%d S%d" % (proto_ch, temp, mins))

            if ok:
                self._set_chamber_target(proto_ch, temp)
                self._respond_async(gcmd, self._format_start_response(proto_ch, temp, mins, before_start))
            else:
                self._respond_async(gcmd, self._("VDS: failed to start drying (reply: %s)", reply), is_error=True)

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_START_PRESET(self, gcmd):
        preset_num = gcmd.get_int('PRESET', PRESET_MIN, minval=PRESET_MIN, maxval=PRESET_MAX)
        proto_ch, label = self._parse_chamber(gcmd.get('CHAMBER', '0'))

        def work():
            self._poll_worker(wait_for_lock=True)
            before_start = self._snapshot()
            cur_cfg = self._read_m22_config()

            if cur_cfg is None:
                self._respond_async(gcmd, self._("VDS: failed to read presets (M22)"), is_error=True)
                return

            temp_field, minutes_field = PRESET_CONFIG_FIELDS[preset_num]
            temp = cur_cfg[temp_field]
            mins = cur_cfg[minutes_field]

            ok, reply = self._exec_uart_cmd("M10 C%d L%d S%d" % (proto_ch, temp, mins))

            if ok:
                self._set_chamber_target(proto_ch, temp)
                self._respond_async(gcmd, self._format_start_response(proto_ch, temp, mins, before_start, preset_num))
            else:
                self._respond_async(gcmd, self._chamber_message(
                    label, "failed to start preset %d (reply: %s)", preset_num, reply
                ), is_error=True)

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def _simple_uart_cmd(self, gcmd, cmd, success_key, error_key, success_args=(), refresh=True):
        def work():
            ok, reply = self._exec_uart_cmd(cmd, refresh=refresh)

            if ok:
                self._respond_async(gcmd, self._(success_key, *success_args))
            else:
                self._respond_async(gcmd, self._(error_key, reply), is_error=True)

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def _simple_chamber_cmd(self, gcmd, cmd_fmt, success_template):
        proto_ch, label = self._parse_chamber(gcmd.get('CHAMBER', '0'))

        def work():
            ok, reply = self._exec_uart_cmd(cmd_fmt % proto_ch)
            if ok:
                self._respond_async(gcmd, self._chamber_message(label, success_template))
            else:
                self._respond_async(
                    gcmd,
                    self._("VDS: error or timeout (reply: %s)", reply),
                    is_error=True
                )

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_STOP(self, gcmd):
        self._simple_chamber_cmd(gcmd, "M11 C%d", "drying stopped")

    def cmd_VDS_PAUSE(self, gcmd):
        self._simple_chamber_cmd(gcmd, "M12 C%d", "drying paused")

    def cmd_VDS_HUMIDITY_MODE(self, gcmd):
        proto_ch, _label = self._parse_chamber(gcmd.get('CHAMBER', '0'))
        en = gcmd.get_int('ENABLE', None, minval=0, maxval=1)

        def work():
            if en is not None:
                ok, reply = self._exec_uart_cmd("M13 C%d L%d" % (proto_ch, en), refresh=False)
                if not ok:
                    if self._respond_no_connection_if_disconnected(gcmd):
                        return
                    self._respond_async(gcmd, self._("VDS: failed to switch mode (reply: %s)", reply), is_error=True)
                    return

            if not self._poll_worker(wait_for_lock=True):
                self._respond_no_connection(gcmd)
                return

            snapshot = self._snapshot()
            messages = []
            for chamber_label, chamber in self._selected_chambers(proto_ch, snapshot):
                state = self._on_off(chamber['humidity_mode'])
                msg = self._chamber_message(chamber_label, "humidity control is %s", state)
                if en == 0:
                    msg += " " + self._("(chamber stopped)")
                messages.append(msg)
            self._respond_async(gcmd, "\n".join(messages))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def _format_config(self, config):
        return self._(
            "VDS (%s)\n"
            "Start dehumidification: %d%%, target: %d%%\n"
            "Finish sound: %s | Notify sound: %s\n"
            "Preset 1: %d°C/%s | Preset 2: %d°C/%s | Preset 3: %d°C/%s",
            self.firmware_version,
            config['dehumidification_threshold'],
            config['target_humidity'],
            self._on_off(config['finish_sound_enabled']),
            self._on_off(config['finish_notify_enabled']),
            config['preset_1_temperature'], self._hms(config['preset_1_minutes']),
            config['preset_2_temperature'], self._hms(config['preset_2_minutes']),
            config['preset_3_temperature'], self._hms(config['preset_3_minutes'])
        )

    def _respond_config_read_error(self, gcmd):
        if self._respond_no_connection_if_disconnected(gcmd):
            return

        self._respond_async(
            gcmd,
            self._("VDS: failed to read configuration (M22)"),
            is_error=True
        )

    def _respond_no_connection(self, gcmd):
        self._respond_async(gcmd, self._("VDS: no connection to dryer"), is_error=True)

    def _respond_no_connection_if_disconnected(self, gcmd):
        if self._poll_worker(wait_for_lock=True):
            return False

        self._respond_no_connection(gcmd)
        return True

    def cmd_VDS_CONFIG(self, gcmd):
        threshold = gcmd.get_int('THRESHOLD', None, minval=HUMIDITY_MIN, maxval=HUMIDITY_MAX)
        target = gcmd.get_int('TARGET', None, minval=HUMIDITY_MIN, maxval=HUMIDITY_MAX)
        sound = gcmd.get_int('SOUND', None, minval=0, maxval=1)
        notify = gcmd.get_int('NOTIFY', None, minval=0, maxval=1)

        def work():
            if not self._poll_worker(wait_for_lock=True):
                self._respond_no_connection(gcmd)
                return

            self._fetch_firmware_version(attempts=2)

            changes = {
                field: value
                for field, value in (
                    ('dehumidification_threshold', threshold),
                    ('target_humidity', target),
                    ('finish_sound_enabled', sound),
                    ('finish_notify_enabled', notify),
                )
                if value is not None
            }
            if not changes:
                config = self._read_m22_config()
                error = 'read' if config is None else None
            else:
                config, error = self._update_m22_config(changes)

            if error == 'read':
                self._respond_config_read_error(gcmd)
                return
            if error == 'write':
                if self._respond_no_connection_if_disconnected(gcmd):
                    return
                self._respond_async(gcmd, self._("VDS: failed to write configuration (M21)"), is_error=True)
                return
            if error == 'verify':
                if self._respond_no_connection_if_disconnected(gcmd):
                    return
                self._respond_async(gcmd, self._(
                    "VDS: M21 accepted the configuration, but M22 verification failed.\n%s",
                    self._format_config(config)
                ), is_error=True)
                return
            self._respond_async(gcmd, self._format_config(config))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_SET_PRESET(self, gcmd):
        preset_num = gcmd.get_int('PRESET', None, minval=PRESET_MIN, maxval=PRESET_MAX)
        if preset_num is None:
            raise gcmd.error(self._("VDS: PRESET is required (1..3)"))

        temp, mins = self._get_temperature_arguments(gcmd)

        def work():
            temp_field, minutes_field = PRESET_CONFIG_FIELDS[preset_num]
            config, error = self._update_m22_config({
                temp_field: temp,
                minutes_field: mins
            })

            if error == 'read':
                self._respond_config_read_error(gcmd)
                return
            if error == 'write':
                self._respond_async(gcmd, self._("VDS: failed to save preset %d (M21)", preset_num), is_error=True)
            elif error == 'verify':
                self._respond_async(gcmd, self._(
                    "VDS: M21 accepted preset %d, but M22 verification failed",
                    preset_num
                ), is_error=True)
            else:
                self._respond_async(gcmd, self._("VDS: preset %d saved (%d°C, %s)", preset_num, temp, self._hms(mins)))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_RESET_STATS(self, gcmd):
        self._simple_uart_cmd(
            gcmd,
            "M15",
            "VDS: operating counters cleared",
            "VDS: failed to clear counters (reply: %s)"
        )

    def cmd_VDS_STATUS(self, gcmd):
        proto_ch, _label = self._parse_chamber(gcmd.get('CHAMBER', '0'))

        def work():
            if not self._poll_worker(wait_for_lock=True):
                self._respond_no_connection(gcmd)
                return

            snap = self._snapshot()
            lines = []

            if not snap['data_valid']:
                lines.append(self._("WARNING: chamber data not received (check M14 response format)"))
                for label, _ch in self._selected_chambers(proto_ch, snap):
                    lines.append(self._chamber_message(label, "%s", self._("unknown")))
            else:
                for label, ch in self._selected_chambers(proto_ch, snap):
                    humidity_mode = self._on_off(ch['humidity_mode'])
                    if ch['state'] == STATE_OFF:
                        temperature = self._("%d°C", ch['temperature'])
                    else:
                        temperature = self._format_temperature_range(ch['temperature'], ch['target_temperature'])

                    lines.append(self._chamber_message(
                        label, "%s, humidity %d%% (humidity control %s), %s",
                        temperature, ch['humidity'], humidity_mode,
                        self._format_chamber_state(ch)
                    ))

            self._respond_async(gcmd, "\n".join(lines))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_STATS(self, gcmd):
        proto_ch, _label = self._parse_chamber(gcmd.get('CHAMBER', '0'))

        def work():
            if not self._poll_worker(wait_for_lock=True):
                self._respond_no_connection(gcmd)
                return
            snapshot = self._snapshot()

            if not snapshot['data_valid']:
                self._respond_no_connection(gcmd)
                return

            lines = [
                self._chamber_message(label, "operating time %s", self._hms(ch['cumulative_min']))
                for label, ch in self._selected_chambers(proto_ch, snapshot)
            ]

            self._respond_async(gcmd, "\n".join(lines))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_CHECK_PREPRINT(self, gcmd):
        proto_ch, _label = self._parse_chamber(gcmd.get('CHAMBER', '0'))

        def work():
            poll_ok = self._poll_worker(wait_for_lock=True)
            snapshot = self._snapshot()

            if not poll_ok or not snapshot['data_valid']:
                self._respond_async(gcmd, self._("VDS: dryer not responding, humidity check skipped."))
                return

            cfg = self._read_m22_config()
            if cfg is None:
                if not self._poll_worker(wait_for_lock=True):
                    self._respond_async(gcmd, self._("VDS: dryer not responding, humidity check skipped."))
                else:
                    self._respond_async(
                        gcmd,
                        self._("VDS: failed to read configuration (M22)"),
                        is_error=True
                    )
                return
            threshold = cfg['dehumidification_threshold']

            warnings = []

            for label, ch in self._selected_chambers(proto_ch, snapshot):
                faults, _mask = self._get_chamber_faults(ch)

                if faults:
                    warnings.append(self._chamber_message(
                        label, "active fault (%s) — check the dryer!", ", ".join(faults)
                    ))

                if ch['humidity'] > threshold:
                    warnings.append(self._chamber_message(
                        label, "humidity %d%% exceeds threshold %d%% — filament drying recommended.",
                        ch['humidity'], threshold
                    ))

            if warnings:
                self._respond_async(gcmd, self._("VDS Pre-print recommendation:") + "\n" + "\n".join(warnings))

                if self.tg_preprint_notify:
                    self._notify_async(" | ".join(warnings), telegram=True)
            else:
                self._respond_async(gcmd, self._("VDS Pre-print check: no faults, humidity is normal."))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_FAN(self, gcmd):
        # M18: inverted logic. C0 sets bits, C1 clears.
        enable = gcmd.get_int('ENABLE', 1, minval=0, maxval=1)
        proto_val = 0 if enable else 1
        self._simple_uart_cmd(
            gcmd,
            "M18 C%d" % proto_val,
            "VDS: fans=%d",
            "VDS: fan control error (reply: %s)",
            success_args=(enable,),
            refresh=False
        )

    def cmd_VDS_RAW(self, gcmd):
        cmd = gcmd.get('CMD', 'M14').strip()

        if cmd.upper().startswith('M17'):
            self._respond_async(gcmd, self._("VDS: M17 is blocked. Firmware can only be updated via the printer."), is_error=True)
            return

        def work():
            reply = self._send_command(cmd)
            self._respond_async(gcmd, "VDS RAW %s -> %r" % (cmd, reply))

        self._run_async(work, on_error=lambda m: self._respond_async(gcmd, m, is_error=True))

    def cmd_VDS_FACTORY_RESET(self, gcmd):
        confirm = gcmd.get('CONFIRM', 'NO').strip().upper()

        if confirm != 'YES':
            self._respond_async(gcmd, self._("VDS: factory reset requires CONFIRM=YES"), is_error=True)
            return

        self._simple_uart_cmd(
            gcmd,
            "M20",
            "VDS: factory defaults restored, drying stopped",
            "VDS: factory reset error (reply: %s)"
        )


#
class VdsTranslator:
    def __init__(self, lang='en'):
        self.lang = (lang or 'en').strip().lower()
        self.translations = {}
        if self.lang != 'en':
            self._load_csv()

    def _load_csv(self):
        base_dir = os.path.dirname(os.path.realpath(__file__))
        csv_path = os.path.join(base_dir, 'translate', '%s.csv' % self.lang)
        if not os.path.isfile(csv_path):
            logging.info("VDS Dryer: translation file not found: %s (using 'en')", csv_path)
            return

        try:
            with open(csv_path, 'r', encoding='utf-8') as f:
                reader = csv.reader(f, delimiter=';')
                for row in reader:
                    if len(row) >= 2 and row[0]:
                        src = row[0].replace('\\n', '\n')
                        dst = row[1].replace('\\n', '\n')
                        if dst:
                            self.translations[src] = dst
        except Exception as e:
            logging.warning("VDS Dryer: failed to load translation %s: %s", csv_path, e)

    def t(self, text, *args):
        template = self.translations.get(text, text)

        if not args:
            return template
        try:
            return template % args
        except Exception as e:
            logging.warning("VDS Dryer: translation format error for %r (%s): %s", text, self.lang, e)

            try:
                return text % args
            except Exception:
                return text


class VdsVirtualSensor:
    def __init__(self, name):
        self.name = name
        self.temp = 0.0
        self.humidity = 0.0
        self.available = False
        self._callback = None
        self._status_patched = set()
        self.setup_minmax(-50.0, 200.0)

    def setup_minmax(self, min_temp, max_temp):
        self.min_temp = min_temp
        self.max_temp = max_temp

    def setup_callback(self, callback):
        self._callback = callback
        self._patch_owner_status(callback)

    def _patch_owner_status(self, callback):
        owner = getattr(callback, '__self__', None)
        if owner is None or not hasattr(owner, 'get_status'):
            return
        if id(owner) in self._status_patched:
            return

        original_get_status = owner.get_status

        def get_status_with_humidity(eventtime, original=original_get_status, sensor=self):
            status = original(eventtime)
            if sensor.available:
                status['humidity'] = round(sensor.humidity, 1)
            else:
                status['temperature'] = None
                status['humidity'] = None
            return status

        owner.get_status = get_status_with_humidity
        self._status_patched.add(id(owner))

    def get_report_time_delta(self):
        return 2.0

    def get_temp(self, eventtime):
        return self.temp, 0.0

    def update_values(self, temperature, eventtime, humidity, available=True):
        self.temp = float(temperature)
        self.humidity = float(humidity)
        self.available = available
        if self._callback is not None:
            self._callback(eventtime, self.temp)


class VdsMoonrakerHumidityObject:
    """Expose VDS temperature and humidity in Moonraker's environmental format."""
    def __init__(self, dryer, chamber_key, sensor_name):
        self.dryer = dryer
        self.chamber_key = 'chamber_' + chamber_key
        self.moonraker_obj = '%s %s' % ('bme280', sensor_name)

    def get_status(self, eventtime):
        snapshot = self.dryer._snapshot()
        if not snapshot['data_valid']:
            return {'temperature': None, 'humidity': None}

        chamber = snapshot[self.chamber_key]
        return {
            'temperature': round(chamber['temperature'], 2),
            'humidity': round(chamber['humidity'], 1),
        }


# Runtime macro (equivalent to [gcode_macro ...] without writing to disk)
class VdsRuntimeGCodeMacro:
    def __init__(self, printer, config, name, description, script):
        self.printer = printer
        self.name = name
        self.alias = name.upper()
        self.description = description
        self.variables = {}
        self.in_script = False

        self.gcode = printer.lookup_object('gcode')
        gcode_macro = printer.load_object(config, 'gcode_macro')
        sub_config = config.getsection('gcode_macro ' + name)
        self.template = gcode_macro.load_template(sub_config, 'gcode', script)

        self.gcode.register_command(self.alias, self.cmd, desc=self.description)

    def get_status(self, eventtime=None):
        return dict(self.variables)

    def cmd(self, gcmd):
        if self.in_script:
            raise gcmd.error("Macro %s called recursively" % self.alias)

        kwparams = dict(self.variables)
        kwparams.update(self.template.create_template_context())
        kwparams['params'] = gcmd.get_command_parameters()
        kwparams['rawparams'] = gcmd.get_raw_command_parameters()

        logging.info(
            "VDS Dryer: macro %s called: params=%r rawparams=%r",
            self.alias,
            kwparams['params'],
            kwparams['rawparams']
        )

        self.in_script = True
        try:
            self.template.run_gcode_from_command(kwparams)
        finally:
            self.in_script = False


def load_config(config):
    return VdsDryer(config)
