#!/usr/bin/env python3
"""Open-Meteo live local weather fetcher (no API key required)."""

import datetime
import json
import threading
import time
import urllib.parse
import urllib.request

WMO_DESC = {
    0: "Clear",
    1: "Mostly Clear",
    2: "Partly Cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime Fog",
    51: "Light Drizzle",
    53: "Drizzle",
    55: "Dense Drizzle",
    61: "Light Rain",
    63: "Rain",
    65: "Heavy Rain",
    71: "Light Snow",
    73: "Snow",
    75: "Heavy Snow",
    80: "Rain Showers",
    81: "Mod Showers",
    82: "Heavy Showers",
    95: "Thunderstorm",
    96: "T-Storm Hail",
    99: "Severe Storm",
}


class WeatherService:
    def __init__(self, city="Manila", lat=14.5995, lon=120.9842, interval_m=15):
        self.city = str(city or "Manila")
        self.lat = float(lat)
        self.lon = float(lon)
        self.interval_m = max(5, int(interval_m))

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._refresh_req = False
        self._worker = None

        self.current = None
        self.last_updated = None
        self.error = None

    def start(self):
        self._worker = threading.Thread(target=self._loop, name="weather-worker", daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=3.0)

    def trigger_refresh(self):
        with self._lock:
            self._refresh_req = True
        self._wake.set()

    def set_location(self, city=None, lat=None, lon=None):
        if lat is not None and lon is not None:
            with self._lock:
                self.lat = float(lat)
                self.lon = float(lon)
                if city:
                    self.city = str(city)[:32]
            self.trigger_refresh()
            return

        if city:
            q = urllib.parse.quote(str(city).strip())
            url = f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=en&format=json"
            req = urllib.request.Request(url, headers={"User-Agent": "CloudioWeather/1.0"})
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            results = data.get("results") or []
            if not results:
                raise ValueError(f"City not found: {city}")
            top = results[0]
            with self._lock:
                self.city = str(top.get("name") or city)[:32]
                self.lat = float(top["latitude"])
                self.lon = float(top["longitude"])
            self.trigger_refresh()

    def _loop(self):
        next_run = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                do_run = self._refresh_req or (now >= next_run)
                self._refresh_req = False
            if do_run:
                self._fetch()
                next_run = time.monotonic() + (self.interval_m * 60.0)
            wait_s = max(0.5, next_run - time.monotonic())
            self._wake.wait(min(wait_s, 1.0))
            self._wake.clear()

    def _fetch(self):
        with self._lock:
            lat, lon = self.lat, self.lon
        url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
            "&forecast_days=1&timezone=auto"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CloudioWeather/1.0"})
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cur = data.get("current", {})
            daily = data.get("daily", {})
            wcode = int(cur.get("weather_code", 0))
            hi = (daily.get("temperature_2m_max") or [None])[0]
            lo = (daily.get("temperature_2m_min") or [None])[0]
            rain = (daily.get("precipitation_probability_max") or [None])[0]
            parsed = {
                "temp_c": cur.get("temperature_2m"),
                "feels_c": cur.get("apparent_temperature"),
                "humidity": cur.get("relative_humidity_2m"),
                "wind_kmh": cur.get("wind_speed_10m"),
                "code": wcode,
                "condition": WMO_DESC.get(wcode, f"Code {wcode}"),
                "hi_c": hi,
                "lo_c": lo,
                "rain_pct": rain,
            }
            with self._lock:
                self.current = parsed
                self.last_updated = datetime.datetime.now().strftime("%H:%M")
                self.error = None
        except Exception as exc:
            with self._lock:
                self.error = str(exc)[:40]

    def format_oled_lines(self):
        with self._lock:
            city = self.city
            c = dict(self.current) if self.current else None
            err = self.error
            upd = self.last_updated
        if not c:
            return [
                f"WEATHER: {city}"[:21],
                err[:21] if err else "Fetching forecast...",
            ]
        hi_s = f"{c['hi_c']:.0f}" if c["hi_c"] is not None else "--"
        lo_s = f"{c['lo_c']:.0f}" if c["lo_c"] is not None else "--"
        rain_s = f"{c['rain_pct']}%" if c["rain_pct"] is not None else "--"
        return [
            f"WEATHER: {city}"[:21],
            f"{c['temp_c']:.1f}C ({c['condition']})"[:21],
            f"Feels:{c['feels_c']:.1f}C Hum:{c['humidity']}%"[:21],
            f"Hi:{hi_s}C Lo:{lo_s}C"[:21],
            f"Wind:{c['wind_kmh']:.0f}km/h Rn:{rain_s}"[:21],
            f"Updated: {upd or '--'}"[:21],
        ]

    def get_state(self):
        with self._lock:
            return {
                "city": self.city,
                "lat": self.lat,
                "lon": self.lon,
                "current": dict(self.current) if self.current else None,
                "last_updated": self.last_updated,
                "error": self.error,
            }
