"""Visibility forecast sources.

Every provider answers one question: what is the visibility (metres) at this
place at this time? Times are naive datetimes in IST.

- OpenMeteoProvider: the real hourly forecast (no API key). Fetches once per
  route for a grid of cells along the track, then interpolates in time.
- FogNightScenario: a deterministic, made-up dense-fog night over the
  Indo-Gangetic plain, for testing and demos without network access.
"""
from __future__ import annotations

import json
import math
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

CLEAR_M = 10000.0


class OpenMeteoProvider:
    URL = "https://api.open-meteo.com/v1/forecast"
    CELL = 0.25  # degrees; forecast model grids are about this coarse anyway

    def __init__(self, cache_dir: Path | None = None, timeout: float = 20.0):
        self.series: dict[tuple[float, float], tuple[datetime, list[float]]] = {}
        self.cache_dir = cache_dir
        self.timeout = timeout

    def _cell(self, lat, lon):
        c = self.CELL
        return (round(round(lat / c) * c, 2), round(round(lon / c) * c, 2))

    def prepare(self, train) -> None:
        # Sample the track densely so every cell the simulation will touch is fetched up front.
        wanted = set()
        for a, b in zip(train.points, train.points[1:]):
            n = max(1, int((b.km - a.km) / 2) + 1)
            for k in range(n + 1):
                f = k / n
                wanted.add(self._cell(a.lat + f * (b.lat - a.lat), a.lon + f * (b.lon - a.lon)))
        self._fetch_missing(wanted)

    def prefetch(self, latlons) -> None:
        """Fetch the forecast for extra places (e.g. airports near the route) in batches."""
        self._fetch_missing({self._cell(lat, lon) for lat, lon in latlons})

    def _fetch_missing(self, wanted) -> None:
        cells = sorted(set(wanted) - set(self.series))
        for i in range(0, len(cells), 50):
            self._fetch(cells[i:i + 50])

    DISK_FRESH_S = 3600  # with cache_dir: reuse a cell's forecast from disk for an hour

    def _fetch(self, cells):
        """Fetch cells, going to disk first when cache_dir is set (survives restarts, and keeps
        clear of Open-Meteo's rate limit while developing)."""
        if self.cache_dir is None:
            return self._download(cells)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = lambda c: self.cache_dir / f"{c[0]:.2f},{c[1]:.2f}.json"
        now = time.time()
        missing = []
        for c in cells:
            p = path(c)
            if p.exists() and now - p.stat().st_mtime < self.DISK_FRESH_S:
                try:
                    d = json.loads(p.read_text())
                    self.series[c] = (datetime.fromisoformat(d["t0"]), d["vals"])
                    continue
                except (ValueError, KeyError):
                    pass
            missing.append(c)
        if missing:
            self._download(missing)
            for c in missing:
                t0, vals = self.series[c]
                path(c).write_text(json.dumps({"t0": t0.isoformat(), "vals": vals}))

    def _download(self, cells):
        q = urlencode({
            "latitude": ",".join(str(c[0]) for c in cells),
            "longitude": ",".join(str(c[1]) for c in cells),
            "hourly": "visibility",
            "timezone": "Asia/Kolkata",
            "past_days": 2,  # long trains (e.g. Dibrugarh Rajdhani) may have left two days ago
            "forecast_days": 3,
        })
        with urllib.request.urlopen(f"{self.URL}?{q}", timeout=self.timeout) as r:
            data = json.loads(r.read())
        if isinstance(data, dict):  # single location comes back as an object
            data = [data]
        for cell, d in zip(cells, data):
            times = d["hourly"]["time"]
            vals = [CLEAR_M if v is None else float(v) for v in d["hourly"]["visibility"]]
            self.series[cell] = (datetime.fromisoformat(times[0]), vals)

    def visibility(self, lat, lon, when: datetime) -> float:
        cell = self._cell(lat, lon)
        if cell not in self.series:
            self._fetch([cell])
        t0, vals = self.series[cell]
        h = (when - t0).total_seconds() / 3600
        if h <= 0:
            return vals[0]
        if h >= len(vals) - 1:
            return vals[-1]
        i = int(h)
        f = h - i
        return vals[i] * (1 - f) + vals[i + 1] * f


class FogNightScenario:
    """Dense fog over the plains from late evening to mid-morning: worst in
    western UP and around Delhi, patchier towards Bihar, light in Jharkhand
    and Bengal. Same pattern every night. For testing, not a forecast."""

    MIN_M = 40.0

    def prepare(self, train) -> None:
        pass

    @staticmethod
    def _soft(x, lo, hi, edge):
        if x < lo - edge or x > hi + edge:
            return 0.0
        if x < lo:
            return (x - (lo - edge)) / edge
        if x > hi:
            return ((hi + edge) - x) / edge
        return 1.0

    def _space(self, lat, lon):
        core = self._soft(lon, 76.5, 82.5, 1.5) * self._soft(lat, 24.8, 30.5, 1.0)
        bihar = 0.75 * self._soft(lon, 82.5, 85.5, 1.0) * self._soft(lat, 24.6, 27.5, 0.8)
        texture = 0.85 + 0.15 * math.sin(lat * 7.3 + lon * 4.1)
        return min(1.0, max(core, bihar) * texture)

    @staticmethod
    def _time(when: datetime):
        h = when.hour + when.minute / 60
        h = h + 24 if h < 12 else h  # hours on a 12:00 -> 36:00 axis
        if h < 21 or h > 35:  # 21:00 to 11:00
            return 0.0
        if h < 25:  # builds 21:00 -> 01:00
            return (h - 21) / 4
        if h <= 32:  # peak 01:00 -> 08:00
            return 1.0
        return (35 - h) / 3  # lifts 08:00 -> 11:00

    def visibility(self, lat, lon, when: datetime) -> float:
        k = self._space(lat, lon) * self._time(when)
        lo, hi = math.log10(self.MIN_M), math.log10(CLEAR_M)
        return 10 ** (hi - k * (hi - lo))
