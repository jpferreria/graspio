#!/usr/bin/env python3
"""Cloudio Studio: Interactive multi-mode hardware suite & LAN web panel for GraspIO Cloudio."""

import argparse
import collections
import csv
import datetime
import io
import json
import math
import mimetypes
import os
import signal
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cloudio import Cloudio
from netcheck import NetworkChecker
from watchdog import ServiceWatchdog
from weather import WeatherService

MODES = ["net", "pomodoro", "env", "alarm", "nightlight", "mood", "actuators", "studio"]
DISPLAY_SCREENS = ["net", "net_detail", "watchdog", "weather", "pomodoro", "env", "clock", "actuators", "custom"]
IR_WAVE_ACTIONS = {"next_screen", "toggle_nightlight", "speedtest", "pomodoro_toggle"}

NIGHTLIGHT_PRESETS = {
    "warm": (255, 165, 60),
    "amber": (255, 95, 10),
    "ocean": (20, 140, 255),
    "forest": (30, 210, 90),
    "purple": (160, 40, 255),
}

MOOD_EFFECTS = ["rainbow", "ocean", "sunset", "aurora", "static"]

VALID_SENSORS = {"temp_c", "light", "ir", "s1", "s2", "s3"}
VALID_OPS = {">", "<="}
VALID_ACTIONS = {"gpo1_on", "gpo2_on", "gpo3_on", "rgb_red", "rgb_green", "rgb_blue"}

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def _hsv_to_rgb(h, s, v):
    h = h % 1.0
    i = int(h * 6.0)
    f = h * 6.0 - i
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    i %= 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def _lerp_palette(palette, phase):
    n = len(palette)
    x = (phase % 1.0) * n
    i0 = int(x) % n
    i1 = (i0 + 1) % n
    frac = x - int(x)
    c0, c1 = palette[i0], palette[i1]
    return tuple(int(round(c0[k] + (c1[k] - c0[k]) * frac)) for k in range(3))


def _get_host_stats():
    ip = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            ip = s.getsockname()[0]
    except OSError:
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            pass

    cpu_temp_c = None
    try:
        with open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="utf-8") as f:
            cpu_temp_c = round(int(f.read().strip()) / 1000.0, 1)
    except OSError:
        pass

    uptime_s = None
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            uptime_s = int(float(f.read().split()[0]))
    except OSError:
        pass

    return {"ip": ip, "cpu_temp_c": cpu_temp_c, "uptime_s": uptime_s}


def _fmt_uptime(secs):
    if secs is None:
        return "?"
    m, s = divmod(secs, 60)
    h, m = divmod(m, 60)
    d, h = divmod(h, 24)
    if d:
        return f"{d}d{h}h{m}m"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m{s:02d}s"


def _parse_hhmm(val):
    try:
        parts = str(val).strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return None


def _is_quiet_hours(now_dt, start_hhmm, end_hhmm):
    s = _parse_hhmm(start_hhmm)
    e = _parse_hhmm(end_hhmm)
    if s is None or e is None or s == e:
        return False
    cur = now_dt.hour * 60 + now_dt.minute
    if s < e:
        return s <= cur < e
    return cur >= s or cur < e


class CloudioSuite:
    def __init__(self, board, config_path=None):
        self.board = board
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.worker = None
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.config_path = config_path or os.path.join(base_dir, "config.json")

        self.firmware = "cloudio-spi 1.0"
        self.mode = "net"
        self.telemetry = {
            "temp_c": 0.0,
            "temp_f": 32.0,
            "temp_raw": 0,
            "light": 0,
            "ir": 0,
            "s1": 0,
            "s2": 0,
            "s3": 0,
            "sw": False,
            "gio": False,
        }
        self.host = _get_host_stats()
        self.rgb = [0, 0, 0]
        self.mood_effect = "rainbow"
        self.mood_static_rgb = [0, 128, 255]
        self.gpo = [False, False, False]
        self.servo = {"enabled": False, "angle": 90, "sweep": False}

        self.config = {
            "net_probe_interval_s": 15,
            "net_speedtest_interval_m": 30,
            "net_alert_override": True,
            "net_alarm_beep": False,
            "watchdog_interval_s": 30,
            "watchdog_alert_override": True,
            "ir_wave_enabled": True,
            "ir_wave_threshold": 150,
            "ir_wave_action": "next_screen",
            "night_mode_enabled": True,
            "night_start": "23:00",
            "night_end": "07:00",
            "night_action": "sleep",
            "env_rgb": True,
            "alarm_armed": False,
            "alarm_threshold": 180,
            "alarm_sound": False,
            "alarm_gpo1": False,
            "nightlight_threshold": 80,
            "nightlight_preset": "warm",
            "rules": [
                {
                    "enabled": False,
                    "sensor": "temp_c",
                    "op": ">",
                    "threshold": 32.0,
                    "action": "gpo1_on",
                }
            ],
        }
        self.alarm_triggered = False
        self.nightlight_active = False
        self.night_lamp_override = False
        self.oled_lines = ["CLOUDIO STUDIO", "Ready on LAN", "Use SW / GIO or Web"]
        self.oled_show_sysinfo = False
        self.display_mode = "cycle"
        self.display_cycle_screens = ["net", "watchdog", "weather", "clock", "env"]
        self.display_cycle_s = 6
        self._cycle_idx = 0
        self._cycle_last_ts = time.monotonic()
        self.active_screen = "net"
        self.last_oled_rendered = []
        self.last_button_event = None
        self.ir_wave_last = None
        self.night_active = False
        self.history = collections.deque(maxlen=120)

        self.pomodoro = {
            "state": "IDLE",
            "phase": "WORK",
            "work_min": 25,
            "break_min": 5,
            "remaining_s": 25 * 60,
            "sessions": 0,
            "beep": False,
        }
        self._pomo_last_ts = time.monotonic()

        self._last_rgb_sent = None
        self._last_gpo_sent = [None, None, None]
        self._last_oled_sent = None
        self._last_oled_power = None
        self._last_oled_contrast = None
        self._prev_sw = False
        self._prev_gio = False
        self._prev_ir_wave = False
        self._last_wave_ts = 0.0
        self._wake_until_ts = 0.0
        self._last_history_ts = 0.0
        self._last_host_ts = 0.0
        self._servo_step_idx = 0
        self._sweep_angle = 10
        self._sweep_dir = 1
        self._last_alarm_beep_ts = 0.0
        self._rule_gpo_prev = set()
        self._prev_net_status = "CHECKING"

        saved = self._load_config_dict()
        self.net = NetworkChecker(
            probe_interval_s=self.config["net_probe_interval_s"],
            speedtest_interval_m=self.config["net_speedtest_interval_m"],
        )
        self.watchdog = ServiceWatchdog(
            interval_s=self.config["watchdog_interval_s"],
            targets=saved.get("watchdog_targets"),
        )
        w_loc = saved.get("weather") or {}
        self.weather = WeatherService(
            city=w_loc.get("city", "Manila"),
            lat=w_loc.get("lat", 14.5995),
            lon=w_loc.get("lon", 120.9842),
        )

        with self.lock:
            self.board.buzzer_off()
            self.firmware = self.board.ping()
            self.board.set_rgb(0, 0, 0)
            self._last_rgb_sent = (0, 0, 0)
            self.board.oled_set_power(True)
            self.board.oled_set_contrast(0xCF)
            self._last_oled_power = True
            self._last_oled_contrast = 0xCF
            self.board.detach_servo()
            for ch in (1, 2, 3):
                self.board.set_gpo(ch, 0)
                self._last_gpo_sent[ch - 1] = False

    def _load_config_dict(self):
        try:
            if not os.path.isfile(self.config_path):
                return {}
            data = json.load(open(self.config_path, "r", encoding="utf-8"))
        except Exception:
            return {}
        if data.get("mode") in MODES:
            self.mode = data["mode"]
        if data.get("display_mode") in (["follow", "cycle"] + DISPLAY_SCREENS):
            self.display_mode = data["display_mode"]
        if isinstance(data.get("display_cycle_screens"), list):
            valid = [s for s in data["display_cycle_screens"] if s in DISPLAY_SCREENS]
            if valid:
                self.display_cycle_screens = valid
        if "display_cycle_s" in data:
            self.display_cycle_s = max(2, min(60, int(data["display_cycle_s"])))
        if isinstance(data.get("oled_lines"), list) and data["oled_lines"]:
            self.oled_lines = [str(x)[:21] for x in data["oled_lines"][:8]]
        if data.get("mood_effect") in MOOD_EFFECTS:
            self.mood_effect = data["mood_effect"]
        if isinstance(data.get("mood_static_rgb"), list) and len(data["mood_static_rgb"]) == 3:
            self.mood_static_rgb = [max(0, min(255, int(v))) for v in data["mood_static_rgb"]]
        if isinstance(data.get("pomodoro"), dict):
            pm = data["pomodoro"]
            w_m = max(1, min(120, int(pm.get("work_min", 25))))
            b_m = max(1, min(60, int(pm.get("break_min", 5))))
            self.pomodoro["work_min"] = w_m
            self.pomodoro["break_min"] = b_m
            self.pomodoro["remaining_s"] = w_m * 60
            self.pomodoro["beep"] = bool(pm.get("beep", False))
        if isinstance(data.get("config"), dict):
            self.config.update(data["config"])
        return data

    def save_config(self):
        with self.lock:
            wd_state = self.watchdog.get_state()
            w_state = self.weather.get_state()
            payload = {
                "mode": self.mode,
                "display_mode": self.display_mode,
                "display_cycle_screens": list(self.display_cycle_screens),
                "display_cycle_s": self.display_cycle_s,
                "oled_lines": list(self.oled_lines),
                "mood_effect": self.mood_effect,
                "mood_static_rgb": list(self.mood_static_rgb),
                "config": json.loads(json.dumps(self.config)),
                "pomodoro": {
                    "work_min": self.pomodoro["work_min"],
                    "break_min": self.pomodoro["break_min"],
                    "beep": self.pomodoro["beep"],
                },
                "watchdog_targets": wd_state["targets"],
                "weather": {
                    "city": w_state["city"],
                    "lat": w_state["lat"],
                    "lon": w_state["lon"],
                },
            }
        try:
            tmp = self.config_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp, self.config_path)
        except OSError:
            pass

    def start(self):
        self.net.start()
        self.watchdog.start()
        self.weather.start()
        self._poll_once(first=True)
        self.worker = threading.Thread(target=self._loop, name="cloudio-worker", daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=2.5)
        self.save_config()
        self.net.stop()
        self.watchdog.stop()
        self.weather.stop()
        with self.lock:
            try:
                self.board.buzzer_off()
                self.board.detach_servo()
                self.board.set_rgb(0, 0, 0)
                for ch in (1, 2, 3):
                    self.board.set_gpo(ch, 0)
                self.board.oled_set_power(True)
                self.board.oled_set_contrast(0xCF)
                self.board.oled_text(["CLOUDIO STOPPED", "Safe idle state"])
            finally:
                self.board.close()

    def _apply_rgb(self, r, g, b):
        rgb_t = (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
        if self._last_rgb_sent != rgb_t:
            self.board.set_rgb(*rgb_t)
            self._last_rgb_sent = rgb_t
        self.rgb = [rgb_t[0], rgb_t[1], rgb_t[2]]

    def _apply_gpo(self, ch, val):
        val_b = bool(val)
        if self._last_gpo_sent[ch - 1] != val_b:
            self.board.set_gpo(ch, 1 if val_b else 0)
            self._last_gpo_sent[ch - 1] = val_b
        self.gpo[ch - 1] = val_b

    def _apply_oled(self, lines):
        norm = [str(x)[:21] for x in lines[:8]]
        if self._last_oled_sent != norm:
            self.board.oled_text(norm)
            self._last_oled_sent = list(norm)
        self.last_oled_rendered = norm

    def _set_oled_power_state(self, power_on, contrast=0xCF):
        if self._last_oled_power != power_on:
            self.board.oled_set_power(power_on)
            self._last_oled_power = power_on
        if power_on and self._last_oled_contrast != contrast:
            self.board.oled_set_contrast(contrast)
            self._last_oled_contrast = contrast

    def _tick_pomodoro(self, now):
        dt = max(0.0, now - self._pomo_last_ts)
        self._pomo_last_ts = now
        if self.pomodoro["state"] not in ("WORK", "BREAK"):
            return
        rem = self.pomodoro["remaining_s"] - dt
        if rem > 0:
            self.pomodoro["remaining_s"] = rem
            return
        if self.pomodoro["phase"] == "WORK":
            self.pomodoro["sessions"] += 1
            self.pomodoro["phase"] = "BREAK"
            self.pomodoro["state"] = "BREAK"
            self.pomodoro["remaining_s"] = self.pomodoro["break_min"] * 60
        else:
            self.pomodoro["phase"] = "WORK"
            self.pomodoro["state"] = "WORK"
            self.pomodoro["remaining_s"] = self.pomodoro["work_min"] * 60
        if self.pomodoro.get("beep"):
            try:
                self.board.beep(0.06)
            finally:
                self.board.buzzer_off()

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                self._poll_once()
            except Exception as exc:
                print(f"[worker error] {exc}", flush=True)
            self.stop_event.wait(0.22)

    def _poll_once(self, first=False):
        now = time.monotonic()
        with self.lock:
            temp_raw = self.board.read_adc(5)
            temp_c = round(((temp_raw * 0.004) - 0.5) / 0.01, 2)
            temp_f = round(temp_c * 1.8 + 32.0, 2)
            light = self.board.read_light()
            ir = self.board.read_ir()
            s1 = self.board.read_s1()
            s2 = self.board.read_s2()
            s3 = self.board.read_s3()
            sw = self.board.read_sw()
            gio = self.board.read_gio()

            self.telemetry = {
                "temp_c": temp_c,
                "temp_f": temp_f,
                "temp_raw": temp_raw,
                "light": light,
                "ir": ir,
                "s1": s1,
                "s2": s2,
                "s3": s3,
                "sw": sw,
                "gio": gio,
            }

            if first or (now - self._last_host_ts >= 5.0):
                self.host = _get_host_stats()
                self._last_host_ts = now

            if first or (now - self._last_history_ts >= 2.0):
                self.history.append({
                    "ts": datetime.datetime.now().strftime("%H:%M:%S"),
                    "temp_c": temp_c,
                    "light": light,
                    "ir": ir,
                    "s1": s1,
                    "s2": s2,
                    "s3": s3,
                })
                self._last_history_ts = now

            if not first:
                if sw and not self._prev_sw:
                    self._wake_until_ts = now + 30.0
                    self._on_sw_press()
                if gio and not self._prev_gio:
                    self._wake_until_ts = now + 30.0
                    self._on_gio_press()
                wave_on = (
                    self.config.get("ir_wave_enabled", True)
                    and self.mode != "alarm"
                    and ir >= int(self.config.get("ir_wave_threshold", 150))
                )
                if wave_on and not self._prev_ir_wave and (now - self._last_wave_ts >= 1.2):
                    self._last_wave_ts = now
                    self._wake_until_ts = now + 30.0
                    self._on_ir_wave()
                self._prev_ir_wave = wave_on
            self._prev_sw = sw
            self._prev_gio = gio

            self._tick_pomodoro(now)
            # Run active mode logic & OLED
            rule_rgb = self._eval_rules()
            self._run_mode(now, rule_rgb)

    def _on_ir_wave(self):
        act = self.config.get("ir_wave_action", "next_screen")
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.ir_wave_last = f"{act} @ {ts}"
        if act == "next_screen":
            self.set_display(step=1, source="IR")
        elif act == "toggle_nightlight":
            self.night_lamp_override = not self.night_lamp_override
        elif act == "speedtest":
            self.net.trigger_speedtest()
        elif act == "pomodoro_toggle":
            self.pomodoro_action("toggle")

    def _on_sw_press(self):
        if self.display_mode == "follow":
            idx = (MODES.index(self.mode) + 1) % len(MODES)
            self.set_mode(MODES[idx], source="SW")
        else:
            self.set_display(step=1, source="SW")

    def _on_gio_press(self):
        self.last_button_event = f"GIO @ {datetime.datetime.now().strftime('%H:%M:%S')}"
        if self.mode == "net":
            if self.net.get_state()["status"] == "DOWN":
                self.net.trigger_probe()
            else:
                self.net.trigger_speedtest()
        elif self.mode == "pomodoro":
            self.pomodoro_action("toggle")
        elif self.mode == "env":
            self.config["env_rgb"] = not self.config["env_rgb"]
        elif self.mode == "alarm":
            self.config["alarm_armed"] = not self.config["alarm_armed"]
            if not self.config["alarm_armed"]:
                self.alarm_triggered = False
        elif self.mode == "nightlight":
            keys = list(NIGHTLIGHT_PRESETS.keys())
            cur = self.config["nightlight_preset"]
            nxt = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
            self.config["nightlight_preset"] = nxt
        elif self.mode == "mood":
            nxt = MOOD_EFFECTS[(MOOD_EFFECTS.index(self.mood_effect) + 1) % len(MOOD_EFFECTS)]
            self.mood_effect = nxt
        elif self.mode == "actuators":
            self.servo["sweep"] = False
            steps = [0, 90, 180, None]
            self._servo_step_idx = (self._servo_step_idx + 1) % len(steps)
            ang = steps[self._servo_step_idx]
            if ang is None:
                self.board.detach_servo()
                self.servo["enabled"] = False
            else:
                self.board.set_servo(angle=ang)
                self.servo["enabled"] = True
                self.servo["angle"] = ang
        elif self.mode == "studio":
            self.oled_show_sysinfo = not self.oled_show_sysinfo

    def _eval_rules(self):
        rule_rgb = None
        desired_gpo_on = set()
        for rule in self.config.get("rules", []):
            if not rule.get("enabled"):
                continue
            sensor = rule.get("sensor")
            op = rule.get("op")
            action = rule.get("action")
            try:
                thresh = float(rule.get("threshold", 0))
            except (TypeError, ValueError):
                continue
            if sensor not in VALID_SENSORS or op not in VALID_OPS or action not in VALID_ACTIONS:
                continue
            val = self.telemetry[sensor]
            matched = (val > thresh) if op == ">" else (val <= thresh)
            if not matched:
                continue
            if action == "gpo1_on":
                desired_gpo_on.add(1)
            elif action == "gpo2_on":
                desired_gpo_on.add(2)
            elif action == "gpo3_on":
                desired_gpo_on.add(3)
            elif action == "rgb_red":
                rule_rgb = (255, 0, 0)
            elif action == "rgb_green":
                rule_rgb = (0, 220, 40)
            elif action == "rgb_blue":
                rule_rgb = (0, 80, 255)

        for ch in desired_gpo_on:
            self._apply_gpo(ch, True)
        for ch in (self._rule_gpo_prev - desired_gpo_on):
            self._apply_gpo(ch, False)
        self._rule_gpo_prev = desired_gpo_on
        return rule_rgb

    def _run_mode(self, now, rule_rgb):
        t = self.telemetry
        if self.servo["sweep"] and self.mode == "actuators":
            self._sweep_angle += self._sweep_dir * 10
            if self._sweep_angle >= 170:
                self._sweep_angle = 170
                self._sweep_dir = -1
            elif self._sweep_angle <= 10:
                self._sweep_angle = 10
                self._sweep_dir = 1
            self.board.set_servo(angle=self._sweep_angle)
            self.servo["enabled"] = True
            self.servo["angle"] = self._sweep_angle

        net_state = self.net.get_state()
        wd_state = self.watchdog.get_state()
        if (
            self.config.get("net_alarm_beep")
            and net_state["status"] == "DOWN"
            and self._prev_net_status != "DOWN"
        ):
            try:
                self.board.beep(0.08)
            finally:
                self.board.buzzer_off()
        self._prev_net_status = net_state["status"]

        if net_state["status"] == "DOWN" and (self.mode == "net" or self.config.get("net_alert_override", True)):
            self._set_oled_power_state(True, 0xCF)
            self._apply_rgb(255, 0, 0)
            self.active_screen = "net_alert"
            self._apply_oled(self.net.format_oled_lines())
            return

        if wd_state.get("any_down") and self.config.get("watchdog_alert_override", True):
            self._set_oled_power_state(True, 0xCF)
            self._apply_rgb(255, 60, 0)
            self.active_screen = "watchdog"
            self._apply_oled(self.watchdog.format_oled_lines())
            return

        quiet = self.config.get("night_mode_enabled", True) and _is_quiet_hours(
            datetime.datetime.now(), self.config.get("night_start", "23:00"), self.config.get("night_end", "07:00")
        )
        self.night_active = bool(quiet and now >= self._wake_until_ts)

        mode_screen = self.mode
        mode_oled = None

        if self.mode == "net":
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            elif net_state["testing"]:
                pulse = int(round(120 + 95 * math.sin(now * 4.5)))
                self._apply_rgb(0, max(30, pulse // 2), pulse)
            elif net_state["status"] == "DEGRADED":
                self._apply_rgb(255, 130, 0)
            else:
                self._apply_rgb(0, 64, 16)
            mode_oled = self.net.format_oled_lines()

        elif self.mode == "pomodoro":
            st = self.pomodoro["state"]
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            elif st == "WORK":
                self._apply_rgb(0, 80, 255)
            elif st == "BREAK":
                self._apply_rgb(0, 180, 60)
            elif st == "PAUSED":
                self._apply_rgb(255, 130, 0)
            else:
                self._apply_rgb(0, 0, 0)
            mode_oled = self._render_screen("pomodoro", net_state, wd_state)

        elif self.mode == "pomodoro":
            self.pomodoro_action("toggle")
        elif self.mode == "env":
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            elif self.config["env_rgb"]:
                tc = t["temp_c"]
                if tc < 22.0:
                    self._apply_rgb(0, 80, 255)
                elif tc < 28.0:
                    self._apply_rgb(0, 140, 40)
                elif tc < 33.0:
                    self._apply_rgb(255, 130, 0)
                else:
                    self._apply_rgb(255, 20, 0)
            else:
                self._apply_rgb(0, 0, 0)
            mode_oled = self._render_screen("env", net_state)

        elif self.mode == "alarm":
            armed = self.config["alarm_armed"]
            trig = armed and (t["ir"] >= int(self.config["alarm_threshold"]))
            self.alarm_triggered = trig
            if trig:
                flash = int(now * 4) % 2 == 0
                self._apply_rgb(255, 0, 0) if flash else self._apply_rgb(0, 0, 0)
                if self.config["alarm_gpo1"]:
                    self._apply_gpo(1, flash)
                if self.config["alarm_sound"] and (now - self._last_alarm_beep_ts >= 1.2):
                    self._last_alarm_beep_ts = now
                    try:
                        self.board.beep(0.06)
                    finally:
                        self.board.buzzer_off()
                mode_oled = [
                    "!! IR ALERT !!",
                    f"IR={t['ir']} >= {self.config['alarm_threshold']}",
                    "Object detected!",
                    "GIO: Disarm",
                ]
            else:
                if rule_rgb:
                    self._apply_rgb(*rule_rgb)
                elif armed:
                    self._apply_rgb(0, 32, 0)
                else:
                    self._apply_rgb(0, 0, 0)
                mode_oled = [
                    "IR ALARM",
                    f"State: {'ARMED' if armed else 'DISARMED'}",
                    f"IR:{t['ir']:4d} Th:{self.config['alarm_threshold']}",
                    f"Sound: {'ON' if self.config['alarm_sound'] else 'SILENT'}",
                    "GIO: Arm/Disarm",
                ]

        elif self.mode == "nightlight":
            thresh = int(self.config["nightlight_threshold"])
            active = t["light"] < thresh
            self.nightlight_active = active
            preset = self.config["nightlight_preset"]
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            elif active:
                self._apply_rgb(*NIGHTLIGHT_PRESETS.get(preset, (255, 165, 60)))
            else:
                self._apply_rgb(0, 0, 0)
            mode_oled = [
                "NIGHTLIGHT",
                f"Light:{t['light']:4d} Th:{thresh}",
                f"Lamp : {'ON' if active else 'STANDBY'}",
                f"Color: {preset.upper()}",
                "GIO: Next Color",
            ]

        elif self.mode == "mood":
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            elif self.mood_effect == "rainbow":
                self._apply_rgb(*_hsv_to_rgb(now * 0.14, 1.0, 0.75))
            elif self.mood_effect == "ocean":
                self._apply_rgb(*_lerp_palette([(0, 40, 180), (0, 190, 210), (20, 80, 255), (0, 220, 140)], now * 0.12))
            elif self.mood_effect == "sunset":
                self._apply_rgb(*_lerp_palette([(255, 45, 0), (255, 130, 10), (210, 20, 110), (255, 70, 0)], now * 0.12))
            elif self.mood_effect == "aurora":
                self._apply_rgb(*_lerp_palette([(0, 220, 90), (0, 160, 220), (140, 20, 230), (20, 255, 120)], now * 0.12))
            else:
                self._apply_rgb(*self.mood_static_rgb)
            mode_oled = [
                "MOOD LIGHT",
                f"Effect: {self.mood_effect.upper()}",
                f"RGB: {self.rgb[0]},{self.rgb[1]},{self.rgb[2]}",
                f"Light: {t['light']}  Temp:{t['temp_c']:.1f}C",
                "GIO: Next Effect",
            ]

        elif self.mode == "actuators":
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            mode_oled = self._render_screen("actuators", net_state)

        elif self.mode == "studio":
            if rule_rgb:
                self._apply_rgb(*rule_rgb)
            mode_screen = "clock" if self.oled_show_sysinfo else "custom"
            mode_oled = self._render_screen(mode_screen, net_state)

        if self.night_lamp_override:
            self._apply_rgb(*NIGHTLIGHT_PRESETS.get(self.config.get("nightlight_preset", "warm"), (255, 165, 60)))

        if self.night_active:
            if self.config.get("night_action", "sleep") == "sleep":
                if not self.night_lamp_override:
                    self._apply_rgb(0, 0, 0)
                self._set_oled_power_state(False)
                return
            self._set_oled_power_state(True, 0x05)
        else:
            self._set_oled_power_state(True, 0xCF)

        if self.display_mode == "follow":
            self.active_screen = mode_screen
            self._apply_oled(mode_oled or self._render_screen("net", net_state, wd_state))
        elif self.display_mode == "cycle":
            screens = self.display_cycle_screens or ["net"]
            if now - self._cycle_last_ts >= self.display_cycle_s:
                self._cycle_idx = (self._cycle_idx + 1) % len(screens)
                self._cycle_last_ts = now
            idx = self._cycle_idx % len(screens)
            cur = screens[idx]
            self.active_screen = cur
            lines = list(self._render_screen(cur, net_state, wd_state))
            if lines:
                tag = f"[{idx + 1}/{len(screens)}]"
                head = lines[0][: max(0, 21 - len(tag) - 1)]
                lines[0] = f"{head:<{21 - len(tag)}}{tag}"[:21]
            self._apply_oled(lines)
        else:
            self.active_screen = self.display_mode
            self._apply_oled(self._render_screen(self.display_mode, net_state, wd_state))

    def _render_screen(self, screen, net_state, wd_state=None):
        t = self.telemetry
        h = self.host
        p = net_state.get("probe", {})
        if screen == "net":
            return self.net.format_oled_lines()
        if screen == "watchdog":
            return self.watchdog.format_oled_lines()
        if screen == "weather":
            return self.weather.format_oled_lines()
        if screen == "pomodoro":
            pm = self.pomodoro
            rem = max(0, int(round(pm["remaining_s"])))
            mm, ss = divmod(rem, 60)
            total = max(1, (pm["work_min"] if pm["phase"] == "WORK" else pm["break_min"]) * 60)
            done = max(0, min(14, int(round(((total - rem) / total) * 14))))
            bar = "#" * done + "-" * (14 - done)
            return [
                f"POMODORO: {pm['state']}"[:21],
                f"{pm['phase']} {mm:02d}:{ss:02d}",
                f"[{bar}]",
                f"Sessions: {pm['sessions']}",
                f"Plan: {pm['work_min']}m/{pm['break_min']}m",
                "GIO: Start/Pause",
            ]
        if screen == "net_detail":
            gw_s = f"{p['gw_ms']:.0f}ms" if p.get("gw_ok") and p.get("gw_ms") is not None else "FAIL"
            wan_s = f"{p['wan_ms']:.0f}ms" if p.get("wan_ok") and p.get("wan_ms") is not None else "FAIL"
            jit_s = f"{p['jitter_ms']:.1f}ms" if p.get("jitter_ms") is not None else "--"
            dns_s = f"{p['dns_ms']:.0f}ms" if p.get("dns_ok") and p.get("dns_ms") is not None else "FAIL"
            out_n = len(net_state.get("outages", []))
            link = p.get("ssid") or p.get("iface") or "none"
            return [
                "NET DETAILS",
                f"Link:{link}"[:21],
                f"GW:{gw_s} WAN:{wan_s}"[:21],
                f"Jit:{jit_s} DNS:{dns_s}"[:21],
                f"Loss:{p.get('loss_pct', 0):.0f}% Outages:{out_n}"[:21],
                f"IP:{p.get('ip') or h.get('ip') or '?'}"[:21],
                f"Probe:{net_state.get('last_probe_wall') or '--'}"[:21],
            ]
        if screen == "env":
            return [
                "ENV MONITOR",
                f"Temp:{t['temp_c']:5.1f}C ({t['temp_f']:.0f}F)",
                f"Light:{t['light']:4d} IR:{t['ir']:4d}",
                f"S1:{t['s1']:4d} S2:{t['s2']:4d}",
                f"S3:{t['s3']:4d} RGB:{'ON' if self.config['env_rgb'] else 'OFF'}",
                f"IP:{h['ip']}",
            ]
        if screen == "clock":
            now_dt = datetime.datetime.now()
            return [
                "CLOCK & SYSINFO",
                now_dt.strftime("%a %Y-%m-%d %H:%M"),
                f"Time: {now_dt.strftime('%H:%M:%S')}",
                f"Net : {net_state.get('status', '?')}",
                f"Temp:{t['temp_c']:.1f}C L:{t['light']}",
                f"CPU:{h['cpu_temp_c']}C UP:{_fmt_uptime(h['uptime_s'])}"[:21],
                f"IP:{h['ip']}",
            ]
        if screen == "actuators":
            srv = f"{self.servo['angle']}d" if self.servo["enabled"] else "OFF"
            if self.servo["sweep"]:
                srv += " SWP"
            return [
                "ACTUATORS & LED",
                f"Servo A1: {srv}"[:21],
                f"X1:{int(self.gpo[0])} X2:{int(self.gpo[1])} X3:{int(self.gpo[2])}",
                f"RGB:{self.rgb[0]},{self.rgb[1]},{self.rgb[2]}"[:21],
                f"Mode:{self.mode.upper()}"[:21],
                f"S1:{t['s1']:4d} S2:{t['s2']:4d}",
            ]
        if screen == "custom":
            return list(self.oled_lines)
        return self.net.format_oled_lines()

    # --- Public control methods called from HTTP API ---
    def set_mode(self, mode, source="WEB"):
        if mode not in MODES:
            raise ValueError(f"Unsupported mode: {mode}")
        with self.lock:
            self.mode = mode
            self.alarm_triggered = False
            self.last_button_event = f"{source} -> {mode} @ {datetime.datetime.now().strftime('%H:%M:%S')}"
            if mode != "actuators" and self.servo["sweep"]:
                self.servo["sweep"] = False
        self.save_config()

    def set_rgb_manual(self, r=None, g=None, b=None, effect=None):
        with self.lock:
            if effect is not None:
                if effect not in MOOD_EFFECTS:
                    raise ValueError(f"Invalid effect: {effect}")
                self.mood_effect = effect
            if r is not None and g is not None and b is not None:
                rgb_vals = [max(0, min(255, int(v))) for v in (r, g, b)]
                self.mood_static_rgb = rgb_vals
                if effect is None:
                    self.mood_effect = "static"
                self._apply_rgb(*rgb_vals)

    def set_gpo_state(self, channel, value):
        if channel not in (1, 2, 3):
            raise ValueError("GPO channel must be 1, 2, or 3")
        with self.lock:
            self._apply_gpo(channel, bool(value))

    def set_servo_state(self, angle=None, detach=False, sweep=None):
        with self.lock:
            if sweep is not None:
                self.servo["sweep"] = bool(sweep)
                if self.servo["sweep"] and self.mode != "actuators":
                    self.mode = "actuators"
            if detach:
                self.servo["sweep"] = False
                self.board.detach_servo()
                self.servo["enabled"] = False
            elif angle is not None:
                self.servo["sweep"] = False
                ang = max(0, min(180, int(round(float(angle)))))
                self.board.set_servo(angle=ang)
                self.servo["enabled"] = True
                self.servo["angle"] = ang

    def set_oled_message(self, lines=None, show_sysinfo=None):
        with self.lock:
            if show_sysinfo is not None:
                self.oled_show_sysinfo = bool(show_sysinfo)
            if lines is not None:
                clean = [str(line)[:21] for line in lines[:8]]
                self.oled_lines = clean if clean else [""]
                self.oled_show_sysinfo = False
            if self.display_mode == "custom" or (self.mode == "studio" and not self.oled_show_sysinfo):
                self._apply_oled(self.oled_lines)

    def set_display(self, mode=None, cycle_screens=None, cycle_s=None, step=0, source="WEB"):
        with self.lock:
            if cycle_screens is not None:
                valid = [s for s in cycle_screens if s in DISPLAY_SCREENS]
                if not valid:
                    raise ValueError("cycle_screens must contain at least one valid screen")
                self.display_cycle_screens = valid
                self._cycle_idx = 0
            if cycle_s is not None:
                self.display_cycle_s = max(2, min(60, int(cycle_s)))
            if mode is not None:
                valid_modes = ["follow", "cycle"] + DISPLAY_SCREENS
                if mode not in valid_modes:
                    raise ValueError(f"Invalid display mode: {mode}")
                self.display_mode = mode
                if mode == "cycle":
                    self._cycle_idx = 0
                    self._cycle_last_ts = time.monotonic()
            if step:
                step_i = 1 if int(step) > 0 else -1
                if self.display_mode == "cycle":
                    screens = self.display_cycle_screens or ["net"]
                    self._cycle_idx = (self._cycle_idx + step_i) % len(screens)
                    self._cycle_last_ts = time.monotonic()
                elif self.display_mode in DISPLAY_SCREENS:
                    idx = DISPLAY_SCREENS.index(self.display_mode)
                    self.display_mode = DISPLAY_SCREENS[(idx + step_i) % len(DISPLAY_SCREENS)]
                else:
                    self.display_mode = DISPLAY_SCREENS[0 if step_i > 0 else -1]
                self.last_button_event = f"{source} disp -> {self.display_mode} @ {datetime.datetime.now().strftime('%H:%M:%S')}"
            self._last_oled_sent = None
            net_state = self.net.get_state()
            if self.display_mode in DISPLAY_SCREENS:
                self.active_screen = self.display_mode
                self._apply_oled(self._render_screen(self.display_mode, net_state))
            elif self.display_mode == "cycle":
                screens = self.display_cycle_screens or ["net"]
                idx = self._cycle_idx % len(screens)
                cur = screens[idx]
                self.active_screen = cur
                lines = list(self._render_screen(cur, net_state))
                if lines:
                    tag = f"[{idx + 1}/{len(screens)}]"
                    head = lines[0][: max(0, 21 - len(tag) - 1)]
                    lines[0] = f"{head:<{21 - len(tag)}}{tag}"[:21]
                self._apply_oled(lines)
        self.save_config()

    def pomodoro_action(self, action="toggle", work_min=None, break_min=None, beep=None):
        with self.lock:
            if work_min is not None:
                self.pomodoro["work_min"] = max(1, min(120, int(work_min)))
            if break_min is not None:
                self.pomodoro["break_min"] = max(1, min(60, int(break_min)))
            if beep is not None:
                self.pomodoro["beep"] = bool(beep)

            pm = self.pomodoro
            self._pomo_last_ts = time.monotonic()
            if action == "start":
                if pm["state"] == "IDLE":
                    pm["phase"] = "WORK"
                    pm["remaining_s"] = pm["work_min"] * 60
                pm["state"] = pm["phase"]
            elif action == "pause":
                if pm["state"] in ("WORK", "BREAK"):
                    pm["state"] = "PAUSED"
            elif action == "toggle":
                if pm["state"] in ("WORK", "BREAK"):
                    pm["state"] = "PAUSED"
                elif pm["state"] == "PAUSED":
                    pm["state"] = pm["phase"]
                else:
                    pm["phase"] = "WORK"
                    pm["remaining_s"] = pm["work_min"] * 60
                    pm["state"] = "WORK"
            elif action == "reset":
                pm["state"] = "IDLE"
                pm["phase"] = "WORK"
                pm["remaining_s"] = pm["work_min"] * 60
            elif action == "skip":
                if pm["phase"] == "WORK":
                    pm["phase"] = "BREAK"
                    pm["remaining_s"] = pm["break_min"] * 60
                else:
                    pm["phase"] = "WORK"
                    pm["remaining_s"] = pm["work_min"] * 60
                if pm["state"] in ("WORK", "BREAK"):
                    pm["state"] = pm["phase"]
            else:
                raise ValueError(f"Unknown pomodoro action: {action}")
        self.save_config()

    def wake_oled(self, seconds=30):
        with self.lock:
            self._wake_until_ts = time.monotonic() + max(5, int(seconds))
            self._set_oled_power_state(True, 0xCF)

    def play_buzzer_pattern(self, pattern="ping"):
        patterns = {
            "ping": [(0.05, 0.0)],
            "chime": [(0.04, 0.06), (0.07, 0.0)],
            "alert": [(0.08, 0.06), (0.08, 0.06), (0.08, 0.0)],
            "sos": [(0.04, 0.05)] * 3 + [(0.11, 0.05)] * 3 + [(0.04, 0.05)] * 3,
        }
        seq = patterns.get(pattern)
        if seq is None:
            raise ValueError(f"Unknown buzzer pattern: {pattern}")
        with self.lock:
            try:
                for on_s, gap_s in seq:
                    self.board.beep(on_s)
                    if gap_s > 0:
                        time.sleep(gap_s)
            finally:
                self.board.buzzer_off()

    def update_config(self, patch):
        with self.lock:
            for k in (
                "net_alert_override", "net_alarm_beep", "watchdog_alert_override",
                "ir_wave_enabled", "night_mode_enabled",
                "env_rgb", "alarm_armed", "alarm_sound", "alarm_gpo1",
            ):
                if k in patch:
                    self.config[k] = bool(patch[k])
            if "net_probe_interval_s" in patch:
                self.config["net_probe_interval_s"] = max(5, min(300, int(patch["net_probe_interval_s"])))
            if "net_speedtest_interval_m" in patch:
                self.config["net_speedtest_interval_m"] = max(1, min(1440, int(patch["net_speedtest_interval_m"])))
            self.net.configure(
                probe_interval_s=self.config["net_probe_interval_s"],
                speedtest_interval_m=self.config["net_speedtest_interval_m"],
            )
            if "watchdog_interval_s" in patch:
                self.config["watchdog_interval_s"] = max(10, min(600, int(patch["watchdog_interval_s"])))
                self.watchdog.configure(interval_s=self.config["watchdog_interval_s"])
            if "ir_wave_threshold" in patch:
                self.config["ir_wave_threshold"] = max(20, min(900, int(patch["ir_wave_threshold"])))
            if patch.get("ir_wave_action") in IR_WAVE_ACTIONS:
                self.config["ir_wave_action"] = patch["ir_wave_action"]
            for tk in ("night_start", "night_end"):
                if tk in patch and _parse_hhmm(patch[tk]) is not None:
                    self.config[tk] = str(patch[tk]).strip()
            if patch.get("night_action") in ("sleep", "dim"):
                self.config["night_action"] = patch["night_action"]
            if "alarm_threshold" in patch:
                self.config["alarm_threshold"] = max(0, min(1023, int(patch["alarm_threshold"])))
            if "nightlight_threshold" in patch:
                self.config["nightlight_threshold"] = max(0, min(1023, int(patch["nightlight_threshold"])))
            if "nightlight_preset" in patch and patch["nightlight_preset"] in NIGHTLIGHT_PRESETS:
                self.config["nightlight_preset"] = patch["nightlight_preset"]
            if "rules" in patch and isinstance(patch["rules"], list):
                cleaned = []
                for item in patch["rules"][:4]:
                    if not isinstance(item, dict):
                        continue
                    sensor = item.get("sensor", "temp_c")
                    op = item.get("op", ">")
                    action = item.get("action", "gpo1_on")
                    if sensor in VALID_SENSORS and op in VALID_OPS and action in VALID_ACTIONS:
                        cleaned.append({
                            "enabled": bool(item.get("enabled", False)),
                            "sensor": sensor,
                            "op": op,
                            "threshold": float(item.get("threshold", 0)),
                            "action": action,
                        })
                if cleaned:
                    self.config["rules"] = cleaned
            if not self.config["alarm_armed"]:
                self.alarm_triggered = False
        self.save_config()

    def get_state(self):
        with self.lock:
            return {
                "firmware": self.firmware,
                "mode": self.mode,
                "modes": MODES,
                "telemetry": dict(self.telemetry),
                "host": dict(self.host),
                "rgb": list(self.rgb),
                "mood_effect": self.mood_effect,
                "mood_effects": MOOD_EFFECTS,
                "mood_static_rgb": list(self.mood_static_rgb),
                "gpo": list(self.gpo),
                "servo": dict(self.servo),
                "config": json.loads(json.dumps(self.config)),
                "nightlight_presets": list(NIGHTLIGHT_PRESETS.keys()),
                "alarm_triggered": self.alarm_triggered,
                "nightlight_active": self.nightlight_active,
                "oled_lines": list(self.oled_lines),
                "oled_rendered": list(self.last_oled_rendered),
                "oled_show_sysinfo": self.oled_show_sysinfo,
                "display": {
                    "mode": self.display_mode,
                    "active_screen": self.active_screen,
                    "screens": DISPLAY_SCREENS,
                    "cycle_screens": list(self.display_cycle_screens),
                    "cycle_s": self.display_cycle_s,
                },
                "last_button_event": self.last_button_event,
                "ir_wave_last": self.ir_wave_last,
                "night_active": self.night_active,
                "history": list(self.history)[-60:],
                "net": self.net.get_state(),
                "watchdog": self.watchdog.get_state(),
                "weather": self.weather.get_state(),
                "pomodoro": {
                    **self.pomodoro,
                    "remaining_s": max(0, int(round(self.pomodoro["remaining_s"]))),
                },
            }

    def export_csv(self):
        with self.lock:
            rows = list(self.history)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["timestamp", "temp_c", "light", "ir", "s1", "s2", "s3"])
        for r in rows:
            writer.writerow([r["ts"], r["temp_c"], r["light"], r["ir"], r["s1"], r["s2"], r["s3"]])
        return buf.getvalue()


def make_handler(suite):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_json(self, payload, status=HTTPStatus.OK):
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _read_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _serve_file(self, rel_path):
            safe = os.path.normpath(rel_path).lstrip("/")
            full = os.path.abspath(os.path.join(WEB_DIR, safe))
            if not full.startswith(os.path.abspath(WEB_DIR) + os.sep) or not os.path.isfile(full):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            ctype, _ = mimetypes.guess_type(full)
            if full.endswith(".js"):
                ctype = "application/javascript; charset=utf-8"
            elif full.endswith(".css"):
                ctype = "text/css; charset=utf-8"
            elif full.endswith(".html"):
                ctype = "text/html; charset=utf-8"
            data = open(full, "rb").read()
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/":
                return self._serve_file("index.html")
            if path in ("/style.css", "/app.js"):
                return self._serve_file(path.lstrip("/"))
            if path == "/api/state":
                return self._send_json(suite.get_state())
            if path == "/api/history.csv":
                csv_bytes = suite.export_csv().encode("utf-8")
                try:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", "attachment; filename=cloudio-telemetry.csv")
                    self.send_header("Content-Length", str(len(csv_bytes)))
                    self.end_headers()
                    self.wfile.write(csv_bytes)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            try:
                data = self._read_json()
                if path == "/api/mode":
                    suite.set_mode(data.get("mode"))
                elif path == "/api/rgb":
                    suite.set_rgb_manual(
                        r=data.get("r"),
                        g=data.get("g"),
                        b=data.get("b"),
                        effect=data.get("effect"),
                    )
                elif path == "/api/gpo":
                    suite.set_gpo_state(int(data.get("channel")), data.get("value"))
                elif path == "/api/servo":
                    suite.set_servo_state(
                        angle=data.get("angle"),
                        detach=bool(data.get("detach", False)),
                        sweep=data.get("sweep"),
                    )
                elif path == "/api/oled":
                    suite.set_oled_message(
                        lines=data.get("lines"),
                        show_sysinfo=data.get("show_sysinfo"),
                    )
                elif path == "/api/display":
                    suite.set_display(
                        mode=data.get("mode"),
                        cycle_screens=data.get("cycle_screens"),
                        cycle_s=data.get("cycle_s"),
                        step=data.get("step", 0),
                    )
                elif path == "/api/buzzer":
                    suite.play_buzzer_pattern(data.get("pattern", "ping"))
                elif path == "/api/config":
                    suite.update_config(data)
                elif path == "/api/net/probe":
                    suite.net.trigger_probe()
                elif path == "/api/net/speedtest":
                    suite.net.trigger_speedtest()
                elif path == "/api/watchdog/check":
                    suite.watchdog.trigger_check()
                elif path == "/api/watchdog/add":
                    suite.watchdog.add_target(
                        data.get("name", "Service"),
                        data.get("kind", "ping"),
                        data.get("target", ""),
                        data.get("port"),
                    )
                    suite.save_config()
                elif path == "/api/watchdog/remove":
                    suite.watchdog.remove_target(data.get("id", ""))
                    suite.save_config()
                elif path == "/api/watchdog/toggle":
                    suite.watchdog.toggle_target(data.get("id", ""), data.get("enabled", True))
                    suite.save_config()
                elif path == "/api/weather":
                    if data.get("refresh"):
                        suite.weather.trigger_refresh()
                    if any(k in data for k in ("city", "lat", "lon")):
                        suite.weather.set_location(city=data.get("city"), lat=data.get("lat"), lon=data.get("lon"))
                        suite.save_config()
                elif path == "/api/pomodoro":
                    suite.pomodoro_action(
                        action=data.get("action", "toggle"),
                        work_min=data.get("work_min"),
                        break_min=data.get("break_min"),
                        beep=data.get("beep"),
                    )
                elif path == "/api/wake":
                    suite.wake_oled(seconds=data.get("seconds", 30))
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"ok": True, "state": suite.get_state()})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Cloudio Studio web & hardware suite")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    board = Cloudio()
    suite = CloudioSuite(board)
    suite.start()

    class Server(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = Server((args.host, args.port), make_handler(suite))

    def shutdown_handler(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    print(f"Cloudio Studio serving on http://{suite.host['ip']}:{args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        suite.stop()


if __name__ == "__main__":
    main()
