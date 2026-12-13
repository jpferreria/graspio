#!/usr/bin/env python3
"""3-layer network health monitor & Cloudflare speed test for GraspIO Cloudio."""

import collections
import datetime
import json
import os
import re
import socket
import subprocess
import threading
import time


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


def _fmt_age(ts):
    if not ts:
        return "never"
    return _fmt_dur(time.time() - ts) + " ago"


def _parse_ping(output):
    loss_pct = 100.0
    m_loss = re.search(r"(\d+(?:\.\d+)?)%\s+packet loss", output)
    if m_loss:
        loss_pct = float(m_loss.group(1))
    avg_ms = None
    mdev_ms = None
    m_rtt = re.search(
        r"(?:rtt|round-trip)\s+min/avg/max/(?:mdev|stddev)\s*=\s*[\d.]+/([\d.]+)/[\d.]+/([\d.]+)",
        output,
    )
    if m_rtt:
        avg_ms = round(float(m_rtt.group(1)), 1)
        mdev_ms = round(float(m_rtt.group(2)), 1)
    return (loss_pct < 100.0), avg_ms, mdev_ms, round(loss_pct, 1)


def _run_ping(host, count=3, timeout_s=2, interval=None):
    cmd = ["ping", "-n", "-c", str(count), "-W", str(timeout_s)]
    if interval is not None:
        cmd.extend(["-i", str(interval)])
    cmd.append(host)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=count * timeout_s + 4)
        return _parse_ping(r.stdout + "\n" + r.stderr)
    except Exception:
        return False, None, None, 100.0


def _check_dns(host="google.com", timeout_s=3):
    t0 = time.monotonic()
    try:
        r = subprocess.run(["getent", "ahosts", host], capture_output=True, text=True, timeout=timeout_s)
        dt = round((time.monotonic() - t0) * 1000.0, 1)
        return (r.returncode == 0 and bool(r.stdout.strip())), dt
    except Exception:
        return False, None


def _read_link_info():
    iface = None
    gateway = None
    ip_addr = None
    ssid = None
    signal = None

    try:
        out = subprocess.check_output(["ip", "route", "show", "default"], text=True, timeout=3)
        for line in out.splitlines():
            m_gw = re.search(r"\bvia\s+(\S+)", line)
            m_dev = re.search(r"\bdev\s+(\S+)", line)
            m_src = re.search(r"\bsrc\s+(\S+)", line)
            if m_dev:
                iface = m_dev.group(1)
            if m_gw:
                gateway = m_gw.group(1)
            if m_src:
                ip_addr = m_src.group(1)
            if iface:
                break
    except Exception:
        pass

    if iface and not ip_addr:
        try:
            out = subprocess.check_output(["ip", "-4", "-br", "addr", "show", iface], text=True, timeout=3)
            m_ip = re.search(r"(\d+\.\d+\.\d+\.\d+)/\d+", out)
            if m_ip:
                ip_addr = m_ip.group(1)
        except Exception:
            pass

    if iface and iface.startswith("wl"):
        try:
            out = subprocess.check_output(
                ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi", "list", "--rescan", "no"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=4,
            )
            for line in out.splitlines():
                if line.startswith("yes:"):
                    parts = line.split(":")
                    if len(parts) >= 3:
                        ssid = ":".join(parts[1:-1]) or None
                        try:
                            signal = int(parts[-1])
                        except ValueError:
                            signal = None
                    break
        except Exception:
            pass

    return {
        "iface": iface,
        "gateway": gateway,
        "ip": ip_addr,
        "ssid": ssid,
        "signal": signal,
    }


class NetworkChecker:
    def __init__(self, probe_interval_s=15, speedtest_interval_m=30, history_path=None):
        self.probe_interval_s = max(5, int(probe_interval_s))
        self.speedtest_interval_m = max(1, int(speedtest_interval_m))
        default_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "net_history.json")
        self.history_path = history_path or default_path

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._probe_req = False
        self._speedtest_req = False
        self._worker = None

        self.status = "CHECKING"
        self.cause = "Initializing"
        self.testing = False
        self.test_phase = ""
        self.consec_failures = 0
        self.down_since = None
        self.last_probe_ts = 0.0
        self.last_probe_wall = None

        self.probe = {
            "iface": None,
            "gateway": None,
            "ip": None,
            "ssid": None,
            "signal": None,
            "gw_ok": False,
            "gw_ms": None,
            "wan_ok": False,
            "wan_ms": None,
            "jitter_ms": None,
            "loss_pct": 100.0,
            "dns_ok": False,
            "dns_ms": None,
        }
        self.last_speedtest = None
        self.speed_history = collections.deque(maxlen=60)
        self.outages = collections.deque(maxlen=50)
        self._active_outage_idx = None
        self._load_history()

    def _load_history(self):
        try:
            if not os.path.isfile(self.history_path):
                return
            data = json.load(open(self.history_path, "r", encoding="utf-8"))
            for item in data.get("speed_history", [])[-60:]:
                self.speed_history.append(item)
            if self.speed_history:
                self.last_speedtest = dict(self.speed_history[-1])
            for item in data.get("outages", [])[-50:]:
                self.outages.append(item)
        except Exception:
            pass

    def _save_history(self):
        with self._lock:
            payload = {
                "speed_history": list(self.speed_history),
                "outages": list(self.outages),
            }
        try:
            tmp = self.history_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp, self.history_path)
        except OSError:
            pass

    def start(self):
        self._worker = threading.Thread(target=self._loop, name="netcheck-worker", daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=3.0)
        self._save_history()

    def configure(self, probe_interval_s=None, speedtest_interval_m=None):
        with self._lock:
            if probe_interval_s is not None:
                self.probe_interval_s = max(5, int(probe_interval_s))
            if speedtest_interval_m is not None:
                self.speedtest_interval_m = max(1, int(speedtest_interval_m))
        self._wake.set()

    def trigger_probe(self):
        with self._lock:
            self._probe_req = True
        self._wake.set()

    def trigger_speedtest(self):
        with self._lock:
            self._speedtest_req = True
        self._wake.set()

    def _loop(self):
        next_probe = 0.0
        next_speedtest = time.monotonic() + 8.0
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                do_probe = self._probe_req or (now >= next_probe)
                do_speed = self._speedtest_req or (now >= next_speedtest)
                self._probe_req = False
                self._speedtest_req = False

            if do_probe:
                self._run_probe()
                next_probe = time.monotonic() + self.probe_interval_s

            if do_speed and not self._stop.is_set():
                with self._lock:
                    cur_status = self.status
                if cur_status in ("ONLINE", "DEGRADED"):
                    self._run_speedtest()
                    next_speedtest = time.monotonic() + (self.speedtest_interval_m * 60.0)
                else:
                    # Wait until connectivity recovers before auto-testing speed
                    next_speedtest = time.monotonic() + 30.0

            wait_s = max(0.5, min(next_probe, next_speedtest) - time.monotonic())
            self._wake.wait(min(wait_s, 1.0))
            self._wake.clear()

    def evaluate_probe_result(self, link, gw_ok, gw_ms, wan_ok, wan_ms, jitter_ms, loss_pct, dns_ok, dns_ms, wall_now=None):
        """Pure state-machine transition so offline failure logic can also be unit-tested."""
        wall_now = wall_now if wall_now is not None else time.time()
        with self._lock:
            self.probe = {
                "iface": link.get("iface"),
                "gateway": link.get("gateway"),
                "ip": link.get("ip"),
                "ssid": link.get("ssid"),
                "signal": link.get("signal"),
                "gw_ok": gw_ok,
                "gw_ms": gw_ms,
                "wan_ok": wan_ok,
                "wan_ms": wan_ms,
                "jitter_ms": jitter_ms,
                "loss_pct": loss_pct,
                "dns_ok": dns_ok,
                "dns_ms": dns_ms,
            }
            self.last_probe_ts = wall_now
            self.last_probe_wall = datetime.datetime.fromtimestamp(wall_now).strftime("%H:%M:%S")

            fail_cause = None
            if not link.get("iface") or not link.get("ip") or not link.get("gateway"):
                fail_cause = "WIFI/LINK DOWN"
            elif not gw_ok:
                fail_cause = "ROUTER/GW FAIL"
            elif not wan_ok:
                fail_cause = "ISP / WAN DOWN"
            elif not dns_ok:
                fail_cause = "DNS FAIL"

            if fail_cause is not None:
                self.consec_failures += 1
                self.cause = fail_cause
                if self.consec_failures >= 2:
                    if self.status != "DOWN":
                        self.down_since = wall_now
                        rec = {
                            "started": datetime.datetime.fromtimestamp(wall_now).strftime("%Y-%m-%d %H:%M:%S"),
                            "ended": None,
                            "duration_s": 0,
                            "cause": fail_cause,
                        }
                        self.outages.append(rec)
                        self._active_outage_idx = len(self.outages) - 1
                    self.status = "DOWN"
                else:
                    self.status = "DEGRADED"
            else:
                if self.status == "DOWN" and self.down_since is not None:
                    dur = int(max(1, wall_now - self.down_since))
                    if self._active_outage_idx is not None and self._active_outage_idx < len(self.outages):
                        self.outages[self._active_outage_idx]["ended"] = datetime.datetime.fromtimestamp(wall_now).strftime("%H:%M:%S")
                        self.outages[self._active_outage_idx]["duration_s"] = dur
                self.consec_failures = 0
                self.down_since = None
                self._active_outage_idx = None

                if loss_pct > 10.0:
                    self.status = "DEGRADED"
                    self.cause = f"LOSS {loss_pct:.0f}%"
                elif wan_ms is not None and wan_ms > 150.0:
                    self.status = "DEGRADED"
                    self.cause = f"PING {wan_ms:.0f}ms"
                else:
                    self.status = "ONLINE"
                    self.cause = "OK"

    def _run_probe(self):
        link = _read_link_info()
        gw = link.get("gateway")
        if link.get("iface") and link.get("ip") and gw:
            gw_ok, gw_ms, _, _ = _run_ping(gw, count=2, timeout_s=2)
        else:
            gw_ok, gw_ms = False, None

        wan_ok, wan_ms, jitter_ms, loss_pct = _run_ping("1.1.1.1", count=3, timeout_s=2)
        if not wan_ok:
            wan2_ok, wan2_ms, j2, loss2 = _run_ping("8.8.8.8", count=2, timeout_s=2)
            if wan2_ok:
                wan_ok, wan_ms, jitter_ms, loss_pct = wan2_ok, wan2_ms, j2, loss2

        dns_ok, dns_ms = _check_dns("google.com", timeout_s=3)
        prev = self.status
        self.evaluate_probe_result(link, gw_ok, gw_ms, wan_ok, wan_ms, jitter_ms, loss_pct, dns_ok, dns_ms)
        if self.status != prev:
            self._save_history()

    def _run_speedtest(self):
        with self._lock:
            if self.testing:
                return
            self.testing = True
            self.test_phase = "Ping"

        ping_ms = None
        jitter_ms = None
        dl_mbps = 0.0
        ul_mbps = 0.0
        error_msg = None

        try:
            ok, p_avg, p_mdev, _ = _run_ping("1.1.1.1", count=5, timeout_s=2, interval=0.2)
            if ok:
                ping_ms = p_avg
                jitter_ms = p_mdev

            with self._lock:
                self.test_phase = "Download"
            r_dl = subprocess.run(
                [
                    "curl", "-s", "-o", "/dev/null",
                    "-w", "%{http_code} %{speed_download}",
                    "--max-time", "12",
                    "https://speed.cloudflare.com/__down?bytes=10000000",
                ],
                capture_output=True, text=True, timeout=16,
            )
            parts = r_dl.stdout.strip().split()
            if len(parts) >= 2 and parts[0] == "200":
                dl_mbps = round(float(parts[1]) * 8.0 / 1_000_000.0, 2)
            else:
                error_msg = f"DL HTTP {parts[0] if parts else r_dl.returncode}"

            with self._lock:
                self.test_phase = "Upload"
            dd_proc = subprocess.Popen(
                ["dd", "if=/dev/zero", "bs=1000000", "count=3"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            try:
                r_ul = subprocess.run(
                    [
                        "curl", "-s", "-o", "/dev/null",
                        "-w", "%{http_code} %{speed_upload}",
                        "--max-time", "12",
                        "-X", "POST", "--data-binary", "@-",
                        "https://speed.cloudflare.com/__up",
                    ],
                    stdin=dd_proc.stdout, capture_output=True, text=True, timeout=16,
                )
                dd_proc.stdout.close()
                dd_proc.wait(timeout=3)
            except Exception:
                dd_proc.kill()
                raise

            parts_u = r_ul.stdout.strip().split()
            if len(parts_u) >= 2 and parts_u[0] == "200":
                ul_mbps = round(float(parts_u[1]) * 8.0 / 1_000_000.0, 2)
            elif not error_msg:
                error_msg = f"UL HTTP {parts_u[0] if parts_u else r_ul.returncode}"

            now_wall = time.time()
            entry = {
                "ts": now_wall,
                "time": datetime.datetime.fromtimestamp(now_wall).strftime("%H:%M:%S"),
                "dl_mbps": dl_mbps,
                "ul_mbps": ul_mbps,
                "ping_ms": ping_ms,
                "jitter_ms": jitter_ms,
                "ok": (dl_mbps > 0.0 and error_msg is None),
                "error": error_msg,
            }
            with self._lock:
                self.last_speedtest = entry
                if dl_mbps > 0.0 or ul_mbps > 0.0:
                    self.speed_history.append(entry)
            self._save_history()
        except Exception as exc:
            with self._lock:
                self.last_speedtest = {
                    "ts": time.time(),
                    "time": datetime.datetime.now().strftime("%H:%M:%S"),
                    "dl_mbps": dl_mbps,
                    "ul_mbps": ul_mbps,
                    "ping_ms": ping_ms,
                    "jitter_ms": jitter_ms,
                    "ok": False,
                    "error": str(exc)[:40],
                }
        finally:
            with self._lock:
                self.testing = False
                self.test_phase = ""

    def format_oled_lines(self, now_ts=None):
        now_ts = now_ts if now_ts is not None else time.time()
        with self._lock:
            p = dict(self.probe)
            st = self.status
            cause = self.cause
            testing = self.testing
            phase = self.test_phase
            sp = dict(self.last_speedtest) if self.last_speedtest else None
            down_since = self.down_since

        if st == "DOWN":
            down_dur = _fmt_dur(now_ts - down_since) if down_since else "now"
            ssid_or_link = p["ssid"] or p["iface"] or "NO LINK"
            gw_s = "OK" if p["gw_ok"] else "FAIL"
            wan_s = "OK" if p["wan_ok"] else "FAIL"
            dns_s = "OK" if p["dns_ok"] else "FAIL"
            return [
                "!! NETWORK DOWN !!",
                f"Cause:{cause}"[:21],
                f"Link:{ssid_or_link}"[:21],
                f"GW:{gw_s} WAN:{wan_s} DNS:{dns_s}",
                f"IP:{p['ip'] or 'none'}"[:21],
                f"Down:{down_dur} Loss:{p['loss_pct']:.0f}%",
                "GIO: Re-check now",
            ]

        if testing:
            ping_str = f"{p['wan_ms']:.0f}ms" if p["wan_ms"] is not None else "--"
            prev_dl = f"{sp['dl_mbps']:.1f}" if sp else "--"
            return [
                "SPEED TEST RUNNING",
                f"Phase: {phase}"[:21],
                f"Link : {p['ssid'] or p['iface'] or 'eth'}"[:21],
                f"Ping : {ping_str}",
                f"Prev : DL {prev_dl} Mbps",
                f"IP   : {p['ip'] or '?'}",
            ]

        if st == "DEGRADED":
            gw_s = f"{p['gw_ms']:.0f}ms" if p["gw_ok"] and p["gw_ms"] is not None else ("OK" if p["gw_ok"] else "FAIL")
            wan_s = f"{p['wan_ms']:.0f}ms" if p["wan_ok"] and p["wan_ms"] is not None else "FAIL"
            dl_s = f"{sp['dl_mbps']:.1f}/{sp['ul_mbps']:.1f}" if sp else "--/--"
            return [
                "NET: DEGRADED",
                f"Issue:{cause}"[:21],
                f"GW:{gw_s} WAN:{wan_s}",
                f"DNS:{'OK' if p['dns_ok'] else 'FAIL'} Loss:{p['loss_pct']:.0f}%",
                f"Spd:{dl_s} Mbps"[:21],
                f"IP:{p['ip'] or 'none'}"[:21],
            ]

        # ONLINE or CHECKING
        ssid = p["ssid"] or p["iface"] or "NET"
        sig = f" {p['signal']}%" if p["signal"] is not None else ""
        if sp:
            spd_line = f"D:{sp['dl_mbps']:.1f} U:{sp['ul_mbps']:.1f}M"
            age_line = f"Test: {_fmt_age(sp['ts'])}"
        else:
            spd_line = "Speed: pending..."
            age_line = "Test: starting"
        wan_s = f"{p['wan_ms']:.0f}ms" if p["wan_ms"] is not None else "--"
        return [
            f"NET:{st} {sig}".strip()[:21],
            f"{ssid}"[:21],
            spd_line[:21],
            f"Ping:{wan_s} Loss:{p['loss_pct']:.0f}%"[:21],
            f"GW:{'OK' if p['gw_ok'] else 'NO'} DNS:{'OK' if p['dns_ok'] else 'NO'}",
            f"IP:{p['ip'] or '?'}"[:21],
            age_line[:21],
        ]

    def get_state(self):
        now_ts = time.time()
        with self._lock:
            down_dur = int(max(0, now_ts - self.down_since)) if (self.status == "DOWN" and self.down_since) else 0
            return {
                "status": self.status,
                "cause": self.cause,
                "testing": self.testing,
                "test_phase": self.test_phase,
                "consec_failures": self.consec_failures,
                "down_duration_s": down_dur,
                "last_probe_wall": self.last_probe_wall,
                "probe_interval_s": self.probe_interval_s,
                "speedtest_interval_m": self.speedtest_interval_m,
                "probe": dict(self.probe),
                "last_speedtest": dict(self.last_speedtest) if self.last_speedtest else None,
                "speed_history": list(self.speed_history)[-30:],
                "outages": list(reversed(list(self.outages)))[:10],
            }
