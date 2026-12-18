"""Correct the fog forecast with what airports are actually reporting.

Weather models are poor at fog: on 18 Dec 2026 at 20:30 IST Varanasi airport
reported 800 m in fog while the forecast said 6.4 km. Airports publish METAR
weather reports every 30-60 minutes with measured visibility, free from the
Aviation Weather Center (aviationweather.gov, no key).

How the correction works, for a point on the route at a given time:
- At each airport, compare the latest report (at or before that time) with
  what the forecast said for the airport at the time of the report. The
  difference, in log-visibility, is the forecast's error there and then.
- Apply that error to the forecast at the point, weighted by distance to the
  airport (fog is regional: full weight nearby, fading out by ~150 km) and by
  the report's age. Weather models tend to miss a fog night as a whole, so an
  error seen in the evening is carried through the night, fading slowly, and
  missed fog is never carried past late morning, when it lifts.
So fog that the forecast missed but airports can see gets added along the
nearby track for the next few hours, and forecast fog that isn't there gets
thinned out. Further ahead the plain forecast takes over.
"""
from __future__ import annotations

import json
import logging
import math
import re
from bisect import bisect_right
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

log = logging.getLogger(__name__)

URL = "https://aviationweather.gov/api/data/metar"
BBOX = "20.5,72.5,31.5,95.5"  # lat0,lon0,lat1,lon1: the plains from Gujarat/MP to Assam
HISTORY_H = 14  # a whole night: older reports are past MAX_AGE_H for any time that matters
BATCH = 15  # stations per history request (the API returns at most 400 reports)
REFRESH_S = 15 * 60

LENGTH_KM = 70.0  # distance weight: exp(-(d/LENGTH_KM)^2)
MAX_KM = 150.0
DECAY_H = 8.0  # time weight: exp(-age/DECAY_H). Fog the model missed in the evening
MAX_AGE_H = 14.0  # usually stays missed all night, so the error is carried well ahead...
LIFT_HOUR = 11  # ...but not past late morning, when winter fog has lifted
CLEAR_M = 10000.0  # "9999" in a METAR means 10 km or more
IST = timezone(timedelta(hours=5, minutes=30))

_VIS = re.compile(r"\s(\d{4})(?:NDV)?\s")


@dataclass
class Station:
    icao: str
    name: str
    lat: float
    lon: float
    obs: list[tuple[datetime, float]]  # (IST naive time, visibility m), oldest first


def visibility_m(report: dict) -> float | None:
    """Measured visibility in metres from a decoded METAR."""
    raw = report.get("rawOb") or ""
    if "CAVOK" in raw:
        return CLEAR_M
    m = _VIS.search(raw)
    if m:
        v = float(m.group(1))
        return CLEAR_M if v >= 9999 else v
    v = report.get("visib")  # statute miles, sometimes "6+"
    if isinstance(v, str):
        return CLEAR_M if v.endswith("+") else None
    return None if v is None else min(CLEAR_M, float(v) * 1609.34)


def _get(params: dict, timeout: float) -> list[dict]:
    req = urllib.request.Request(f"{URL}?{urlencode(params)}", headers={"User-Agent": "FogETA/1.0"})
    for attempt in range(2):  # the service sometimes answers 502 under load: retry once
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            return json.loads(body) if body.strip() else []
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt:
                raise
            time.sleep(1.5)
    return []


def fetch_stations(timeout: float = 15.0) -> list[Station]:
    """All reporting airports in the region, with their recent visibility history."""
    latest = _get({"bbox": BBOX, "hours": 2, "format": "json"}, timeout)
    meta = {r["icaoId"]: r for r in latest}
    ids = sorted(meta)
    batches = [ids[i:i + BATCH] for i in range(0, len(ids), BATCH)]
    reports = [r for b in batches  # one after another: the service allows ~100 requests a minute
               for r in _get({"ids": ",".join(b), "hours": HISTORY_H, "format": "json"}, timeout)]
    obs: dict[str, dict[datetime, float]] = {i: {} for i in ids}
    for r in reports:
        v = visibility_m(r)
        if v is None or r.get("icaoId") not in obs:
            continue
        t = datetime.fromtimestamp(r["obsTime"], IST).replace(tzinfo=None)
        obs[r["icaoId"]][t] = v
    return [Station(i, meta[i].get("name", i), float(meta[i]["lat"]), float(meta[i]["lon"]),
                    sorted(obs[i].items())) for i in ids if obs[i]]


def _km(lat1, lon1, lat2, lon2):
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 6371.0 * math.hypot(x, y)


class _Shared:
    """Airport reports shared by every request in this process, refreshed every 15 minutes."""
    lock = threading.Lock()
    stations: list[Station] | None = None
    fetched = 0.0
    refreshing = False


def _refresh(store) -> None:
    try:
        stations = fetch_stations()
        with _Shared.lock:
            _Shared.stations, _Shared.fetched = stations, time.time()
        if store is not None and stations:  # never share an empty result
            store.put(stations)
    except Exception:  # noqa: BLE001 - observations are a bonus, never a failure
        log.warning("airport reports unavailable; using the plain forecast", exc_info=True)
        with _Shared.lock:
            _Shared.fetched = time.time() - REFRESH_S + 120  # try again in 2 minutes
            _Shared.stations = _Shared.stations or []
    finally:
        _Shared.refreshing = False


def shared_stations(store=None, wait: bool = True) -> list[Station]:
    """Cached airport reports. Never raises: if the report service is down, returns
    what we have (possibly nothing) and the plain forecast is used.

    store: optional get() -> (fetched_at, stations) | None and put(stations); the Lambda
      uses DynamoDB so cold starts reuse reports other instances fetched.
    wait: False refreshes in a background thread and returns at once (the dev server,
      where the report service's ~15 s response time shouldn't hold up anyone).
    """
    now = time.time()
    with _Shared.lock:
        if _Shared.stations is not None and now - _Shared.fetched < REFRESH_S:
            return _Shared.stations
    if store is not None:
        try:
            got = store.get()
        except Exception:  # noqa: BLE001
            log.warning("couldn't read cached airport reports", exc_info=True)
            got = None
        if got and now - got[0] < REFRESH_S:
            with _Shared.lock:
                _Shared.stations, _Shared.fetched = got[1], got[0]
            return got[1]
    if wait:
        _refresh(store)
    else:
        with _Shared.lock:
            start = not _Shared.refreshing
            _Shared.refreshing = True
        if start:
            threading.Thread(target=_refresh, args=(store,), daemon=True).start()
    with _Shared.lock:
        return _Shared.stations or []


class ObservedCorrection:
    """Wraps a forecast provider and corrects it with airport reports."""

    def __init__(self, base, stations: list[Station]):
        self.base = base
        self.stations = stations
        self._near: list[Station] = []
        self._fc_cache: dict[tuple[str, datetime], float] = {}
        self._times = {s.icao: [t for t, _ in s.obs] for s in stations}

    def prepare(self, train) -> None:
        self.base.prepare(train)
        pts = train.points[::3] + [train.points[-1]]
        self._near = [s for s in self.stations
                      if min(_km(s.lat, s.lon, p.lat, p.lon) for p in pts) <= MAX_KM]
        if hasattr(self.base, "prefetch"):  # forecast at the airports, in one batch
            self.base.prefetch([(s.lat, s.lon) for s in self._near])

    def prepare_area(self, south: float, west: float, north: float, east: float) -> None:
        """Use the airports in (or within MAX_KM of) a map area, for correcting a fog map of it."""
        pad_lat = MAX_KM / 111.0
        pad_lon = MAX_KM / (111.0 * max(0.2, math.cos(math.radians((south + north) / 2))))
        self._near = [s for s in self.stations
                      if south - pad_lat <= s.lat <= north + pad_lat and west - pad_lon <= s.lon <= east + pad_lon]
        if hasattr(self.base, "prefetch"):
            self.base.prefetch([(s.lat, s.lon) for s in self._near])

    def _forecast_at(self, s: Station, t: datetime) -> float:
        key = (s.icao, t)
        if key not in self._fc_cache:
            self._fc_cache[key] = self.base.visibility(s.lat, s.lon, t)
        return self._fc_cache[key]

    def _error(self, s: Station, when: datetime) -> tuple[float, float] | None:
        """(log10 error of the forecast at s, age in hours) from the latest report at or before `when`."""
        i = bisect_right(self._times[s.icao], when + timedelta(minutes=30))
        if i == 0:
            return None
        t, obs = s.obs[i - 1]
        age = max(0.0, (when - t).total_seconds() / 3600)
        if age > MAX_AGE_H:
            return None
        fc = min(self._forecast_at(s, t), CLEAR_M)  # reports top out at 10 km
        err = math.log10(max(obs, 20.0)) - math.log10(max(fc, 20.0))
        lift = t.replace(hour=LIFT_HOUR, minute=0, second=0)
        if t.hour >= LIFT_HOUR:
            lift += timedelta(days=1)
        if err < 0 and when > lift:
            return None
        return err, age

    def visibility(self, lat, lon, when: datetime) -> float:
        fc = self.base.visibility(lat, lon, when)
        num = near = 0.0
        for s in self._near:
            d = _km(lat, lon, s.lat, s.lon)
            if d > MAX_KM:
                continue
            e = self._error(s, when)
            if e is None:
                continue
            w = math.exp(-(d / LENGTH_KM) ** 2)
            num += w * math.exp(-e[1] / DECAY_H) * e[0]
            near += w
        if near == 0:
            return fc
        # Weighted mean error when airports are close; distant ones only nudge the forecast.
        shift = num / max(1.0, near)
        return min(max(fc * 10 ** shift, 20.0), 50000.0)

    def used(self, since: datetime | None = None) -> list[dict]:
        """Airports near this route with their latest report, for showing in the app."""
        out = []
        for s in self._near:
            if not s.obs:
                continue
            t, v = s.obs[-1]
            if since and t < since:
                continue
            out.append({"icao": s.icao, "name": s.name.split(",")[0], "time": t.isoformat(timespec="minutes"),
                        "lat": round(s.lat, 3), "lon": round(s.lon, 3),
                        "visibility_m": round(v), "forecast_m": round(min(self._forecast_at(s, t), CLEAR_M))})
        return sorted(out, key=lambda x: x["visibility_m"])


def stations_to_json(stations: list[Station]) -> str:
    return json.dumps([{"icao": s.icao, "name": s.name, "lat": s.lat, "lon": s.lon,
                        "obs": [[t.isoformat(), v] for t, v in s.obs]} for s in stations])


def stations_from_json(text: str) -> list[Station]:
    return [Station(d["icao"], d["name"], d["lat"], d["lon"],
                    [(datetime.fromisoformat(t), v) for t, v in d["obs"]]) for d in json.loads(text)]
