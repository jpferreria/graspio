#!/usr/bin/env python3
"""Multi-host and service watchdog supporting ping, TCP, and HTTP checks."""

import collections
import datetime
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

DEFAULT_TARGETS = [
    {"id": "router", "name": "Router", "kind": "ping", "target": "192.168.1.1", "port": None, "enabled": True},
    {"id": "cf_dns", "name": "CF DNS", "kind": "tcp", "target": "1.1.1.1", "port": 53, "enabled": True},
    {"id": "github", "name": "GitHub", "kind": "http", "target": "https://github.com", "port": None, "enabled": True},
]


def _fmt_dur(secs):
    if secs is None:
        return "0s"
    secs = max(0, int(secs))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _slug_id(name):
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "svc"
    return base[:20]


def _check_ping(host):
    t0 = time.monotonic()
    try:
        r = subprocess.run(["ping", "-n", "-c", "2", "-W", "2", host], capture_output=True, text=True, timeout=6)
        dt = round((time.monotonic() - t0) * 1000.0, 1)
        m_rtt = re.search(r"min/avg/max/(?:mdev|stddev)\s*=\s*[\d.]+/([\d.]+)/", r.stdout)
        ms = round(float(m_rtt.group(1)), 1) if m_rtt else dt
        m_loss = re.search(r"(\d+(?:\.\d+)?)%\s+packet loss", r.stdout)
        loss = float(m_loss.group(1)) if m_loss else (0.0 if r.returncode == 0 else 100.0)
        if loss < 100.0:
            return True, ms, "OK"
        return False, None, "no reply"
    except Exception as exc:
        return False, None, str(exc)[:30]


def _check_tcp(host, port):
    t0 = time.monotonic()
    try:
        p = int(port)
        with socket.create_connection((host, p), timeout=2.5):
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            return True, ms, "OK"
    except Exception as exc:
        return False, None, str(exc)[:30]


def _check_http(url):
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CloudioWatchdog/1.0"})
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            code = getattr(resp, "status", 200)
            if 200 <= code < 400:
                return True, ms, f"HTTP {code}"
            return False, ms, f"HTTP {code}"
    except urllib.error.HTTPError as exc:
        ms = round((time.monotonic() - t0) * 1000.0, 1)
        if 200 <= exc.code < 400:
            return True, ms, f"HTTP {exc.code}"
        return False, ms, f"HTTP {exc.code}"
    except Exception as exc:
        return False, None, str(exc)[:30]


class ServiceWatchdog:
    def __init__(self, interval_s=30, targets=None, history_path=None):
        self.interval_s = max(10, min(600, int(interval_s)))
        default_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchdog_history.json")
        self.history_path = history_path or default_path

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._check_req = False
        self._worker = None

        self.targets = []
        self.results = {}
        self.events = collections.deque(maxlen=50)
        self.last_check_wall = None

        self._load_events()
        self.set_targets(targets if targets is not None else DEFAULT_TARGETS)

    def _load_events(self):
        try:
            if os.path.isfile(self.history_path):
                data = json.load(open(self.history_path, "r", encoding="utf-8"))
                for ev in data.get("events", [])[-50:]:
                    self.events.append(ev)
        except Exception:
            pass

    def _save_events(self):
        with self._lock:
            payload = {"events": list(self.events)}
        try:
            tmp = self.history_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp, self.history_path)
        except OSError:
            pass

    def _init_result(self, t):
        return {
            "id": t["id"],
            "name": t["name"],
            "kind": t["kind"],
            "target": t["target"],
            "port": t["port"],
            "enabled": t["enabled"],
            "status": "CHECKING" if t["enabled"] else "PAUSED",
            "ok": None,
            "latency_ms": None,
            "detail": "pending" if t["enabled"] else "paused",
            "consec_failures": 0,
            "down_since": None,
            "down_duration_s": 0,
            "last_checked": None,
        }

    def set_targets(self, targets_list):
        cleaned = []
        seen = set()
        for idx, item in enumerate(targets_list[:8]):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or f"Svc{idx+1}")[:24]
            kind = str(item.get("kind", "ping")).lower()
            if kind not in ("ping", "tcp", "http"):
                continue
            target = str(item.get("target") or "").strip()
            if not target:
                continue
            port = item.get("port")
            if kind == "tcp":
                try:
                    port = max(1, min(65535, int(port)))
                except (TypeError, ValueError):
                    continue
            else:
                port = None
            if kind == "http" and not target.startswith(("http://", "https://")):
                target = "http://" + target
            tid = str(item.get("id") or _slug_id(name))
            while tid in seen:
                tid = f"{tid[:17]}_{len(seen)}"
            seen.add(tid)
            cleaned.append({
                "id": tid,
                "name": name,
                "kind": kind,
                "target": target,
                "port": port,
                "enabled": bool(item.get("enabled", True)),
            })
        with self._lock:
            self.targets = cleaned
            new_res = {}
            for t in cleaned:
                prev = self.results.get(t["id"])
                if prev:
                    prev.update({
                        "name": t["name"],
                        "kind": t["kind"],
                        "target": t["target"],
                        "port": t["port"],
                        "enabled": t["enabled"],
                    })
                    if not t["enabled"]:
                        prev["status"] = "PAUSED"
                        prev["down_since"] = None
                        prev["consec_failures"] = 0
                    new_res[t["id"]] = prev
                else:
                    new_res[t["id"]] = self._init_result(t)
            self.results = new_res

    def add_target(self, name, kind, target, port=None):
        with self._lock:
            if len(self.targets) >= 8:
                raise ValueError("Maximum 8 watchdog targets supported")
            cur = [dict(t) for t in self.targets]
            cur.append({"name": name, "kind": kind, "target": target, "port": port, "enabled": True})
            self.set_targets(cur)
        self.trigger_check()

    def remove_target(self, tid):
        with self._lock:
            cur = [dict(t) for t in self.targets if t["id"] != tid]
            self.set_targets(cur)

    def toggle_target(self, tid, enabled):
        with self._lock:
            cur = []
            for t in self.targets:
                nt = dict(t)
                if nt["id"] == tid:
                    nt["enabled"] = bool(enabled)
                cur.append(nt)
            self.set_targets(cur)
        if enabled:
            self.trigger_check()

    def configure(self, interval_s=None):
        with self._lock:
            if interval_s is not None:
                self.interval_s = max(10, min(600, int(interval_s)))
        self._wake.set()

    def start(self):
        self._worker = threading.Thread(target=self._loop, name="watchdog-worker", daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=3.0)
        self._save_events()

    def trigger_check(self):
        with self._lock:
            self._check_req = True
        self._wake.set()

    def _loop(self):
        next_run = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                do_run = self._check_req or (now >= next_run)
                self._check_req = False
            if do_run:
                self._check_all()
                next_run = time.monotonic() + self.interval_s
            wait_s = max(0.5, next_run - time.monotonic())
            self._wake.wait(min(wait_s, 1.0))
            self._wake.clear()

    def evaluate_target_result(self, tid, ok, latency_ms, detail, wall_now=None):
        wall_now = wall_now if wall_now is not None else time.time()
        changed = False
        with self._lock:
            res = self.results.get(tid)
            if not res or not res["enabled"]:
                return
            res["ok"] = bool(ok)
            res["latency_ms"] = latency_ms
            res["detail"] = detail
            res["last_checked"] = datetime.datetime.fromtimestamp(wall_now).strftime("%H:%M:%S")
            prev_status = res["status"]

            if ok:
                if prev_status == "DOWN" and res["down_since"]:
                    dur = int(max(1, wall_now - res["down_since"]))
                    self.events.append({
                        "time": datetime.datetime.fromtimestamp(wall_now).strftime("%Y-%m-%d %H:%M:%S"),
                        "target": res["name"],
                        "event": f"RECOVERED ({dur}s)",
                    })
                    changed = True
                res["consec_failures"] = 0
                res["down_since"] = None
                res["down_duration_s"] = 0
                res["status"] = "OK"
            else:
                res["consec_failures"] += 1
                if res["consec_failures"] >= 2:
                    if prev_status != "DOWN":
                        res["down_since"] = wall_now
                        self.events.append({
                            "time": datetime.datetime.fromtimestamp(wall_now).strftime("%Y-%m-%d %H:%M:%S"),
                            "target": res["name"],
                            "event": f"DOWN ({detail})",
                        })
                        changed = True
                    res["status"] = "DOWN"
                    res["down_duration_s"] = int(max(0, wall_now - res["down_since"])) if res["down_since"] else 0
                else:
                    res["status"] = "WARN"
        if changed:
            self._save_events()

    def _check_all(self):
        with self._lock:
            snapshot = [dict(t) for t in self.targets if t["enabled"]]
        for t in snapshot:
            if self._stop.is_set():
                break
            kind = t["kind"]
            if kind == "ping":
                ok, ms, detail = _check_ping(t["target"])
            elif kind == "tcp":
                ok, ms, detail = _check_tcp(t["target"], t["port"])
            else:
                ok, ms, detail = _check_http(t["target"])
            self.evaluate_target_result(t["id"], ok, ms, detail)
        with self._lock:
            self.last_check_wall = datetime.datetime.now().strftime("%H:%M:%S")

    def format_oled_lines(self, now_ts=None):
        now_ts = now_ts if now_ts is not None else time.time()
        with self._lock:
            enabled = [self.results[t["id"]] for t in self.targets if t["enabled"] and t["id"] in self.results]
        if not enabled:
            return ["WATCHDOG: NO TARGETS", "Add via Web UI"]

        down = [r for r in enabled if r["status"] == "DOWN"]
        if down:
            lines = [f"!! SVC DOWN ({len(down)}/{len(enabled)}) !!"]
            for r in down[:3]:
                dur = _fmt_dur(now_ts - r["down_since"]) if r["down_since"] else "now"
                lines.append(f"[DN]{r['name'][:10]} {dur}"[:21])
            for r in [x for x in enabled if x["status"] != "DOWN"][:2]:
                ms_s = f"{r['latency_ms']:.0f}ms" if r["latency_ms"] is not None else r["status"]
                lines.append(f"[OK]{r['name'][:10]} {ms_s}"[:21])
            return lines[:7]

        ok_cnt = sum(1 for r in enabled if r["status"] == "OK")
        lines = [f"WATCHDOG: {ok_cnt}/{len(enabled)} OK"]
        for r in enabled[:6]:
            if r["status"] == "OK" and r["latency_ms"] is not None:
                tag, val = "[OK]", f"{r['latency_ms']:.0f}ms"
            elif r["status"] == "WARN":
                tag, val = "[!]", "WARN"
            else:
                tag, val = "[..]", "..."
            lines.append(f"{tag}{r['name'][:11]} {val}"[:21])
        return lines

    def get_state(self):
        now_ts = time.time()
        with self._lock:
            items = []
            for t in self.targets:
                r = dict(self.results[t["id"]])
                if r["status"] == "DOWN" and r["down_since"]:
                    r["down_duration_s"] = int(max(0, now_ts - r["down_since"]))
                items.append(r)
            enabled = [r for r in items if r["enabled"]]
            down = [r for r in enabled if r["status"] == "DOWN"]
            ok_cnt = sum(1 for r in enabled if r["status"] == "OK")
            return {
                "interval_s": self.interval_s,
                "last_check_wall": self.last_check_wall,
                "enabled_count": len(enabled),
                "ok_count": ok_cnt,
                "down_count": len(down),
                "any_down": len(down) > 0,
                "targets": list(self.targets),
                "results": items,
                "events": list(reversed(list(self.events)))[:12],
            }
