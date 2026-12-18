"""Load a train's timetable as a time-stamped path of points.

The route files (from the RailRadar API, see scripts/fetch_timetables.py) list
every station a train passes, not just its stops, with a scheduled time and
track distance at each. That gives a position-vs-time trace of the whole run,
which is what lets us ask "where will the train be when the fog is?".
Older files (DataMeet, 2016) have no distances or halt flags; those are estimated.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "trains"
TRACK_CIRCUITY = 1.06  # rail distance / straight-line distance between adjacent stations


@dataclass
class Point:
    code: str
    name: str
    lat: float
    lon: float
    sched_arr: float  # minutes after origin departure
    sched_dep: float
    km: float  # cumulative distance from origin
    is_stop: bool  # commercial halt (dwell > 0, or origin/destination)


@dataclass
class Train:
    number: str
    name: str
    origin_dep_hhmm: str  # scheduled departure time at origin, "HH:MM"
    points: list[Point]
    run_days: tuple[str, ...] = ()  # days it leaves its origin: "mon".."sun"; empty = unknown
    source: str = ""

    def runs_on(self, d) -> bool:
        return not self.run_days or d.strftime("%a").lower()[:3] in self.run_days

    def stops(self) -> list[Point]:
        return [p for p in self.points if p.is_stop]

    def index_of(self, code: str) -> int:
        for i, p in enumerate(self.points):
            if p.code == code.upper():
                return i
        raise KeyError(f"{code} is not on the route of {self.number}")


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def load_train(number: str, data_dir: Path = DATA_DIR) -> Train:
    return train_from_data(json.loads((data_dir / f"{number}.json").read_text()))


def train_from_data(raw: dict) -> Train:
    """Build a Train from a route file's contents (see scripts/fetch_timetables.py)."""
    if len(raw.get("points") or []) < 2:
        raise ValueError(f"{raw.get('number')} has no usable route")
    pts: list[Point] = []
    km = 0.0
    for i, r in enumerate(raw["points"]):
        if r.get("km") is not None:
            km = max(float(r["km"]), km)  # real track distance
        elif pts:
            prev = pts[-1]
            km += haversine_km(prev.lat, prev.lon, r["lat"], r["lon"]) * TRACK_CIRCUITY
        last = i == len(raw["points"]) - 1
        halt = r["halt"] if "halt" in r else r["dep"] - r["arr"] >= 1
        pts.append(Point(r["code"], r["name"], r["lat"], r["lon"], r["arr"], r["dep"], km,
                         is_stop=(i == 0 or last or halt)))
    _smooth_passing_times(pts)
    return Train(raw["number"], raw["name"], raw["origin_dep"], pts,
                 tuple(raw.get("run_days") or ()), raw.get("source", "DataMeet (2016)"))


def _smooth_passing_times(pts: list[Point]) -> None:
    """Passing times in the source are rounded to the minute and station
    coordinates are approximate, which gives silly speeds over short hops.
    Keep the published times at commercial stops and place passing stations
    by distance between them (uniform speed from stop to stop)."""
    stop_idx = [i for i, p in enumerate(pts) if p.is_stop]
    for a, b in zip(stop_idx, stop_idx[1:]):
        t0, t1 = pts[a].sched_dep, pts[b].sched_arr
        k0, k1 = pts[a].km, pts[b].km
        for j in range(a + 1, b):
            f = (pts[j].km - k0) / (k1 - k0) if k1 > k0 else 0.0
            pts[j].sched_arr = pts[j].sched_dep = t0 + f * (t1 - t0)
