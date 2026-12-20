"""How far off a forecast usually is, by how long ago the train was last really seen.

The engine's three scenarios only cover fog. Real trains are also held for traffic, crossings
and late rakes, so on a clear night its range collapses to nothing. This widens each stop's range
by the errors actually measured when finished runs were replayed station by station.

Measured by scripts/measure_spread.py on 17 runs from ONE night, 18 Dec 2026, which had large
delays leaving Delhi. Treat as rough, and re-measure as more nights are recorded.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from math import hypot

# (hours since last seen, 10th and 90th percentile of actual minus forecast arrival, minutes)
MEASURED = ((0.0, 0, 0), (0.25, -10, 9), (0.75, -16, 22), (1.5, -24, 35), (2.5, -27, 43),
            (4.0, -27, 68), (6.5, -27, 87), (10.0, -27, 207), (20.0, -27, 240))


def usual_error(hours: float, table=MEASURED) -> tuple[float, float]:
    """(minutes early, minutes late) that 8 in 10 arrivals fell between."""
    if hours <= table[0][0]:
        return table[0][1], table[0][2]
    for (h0, lo0, hi0), (h1, lo1, hi1) in zip(table, table[1:]):
        if hours <= h1:
            f = (hours - h0) / (h1 - h0)
            return lo0 + f * (lo1 - lo0), hi0 + f * (hi1 - hi0)
    return table[-1][1], table[-1][2]


def widen(stops: list[dict]) -> None:
    """Widen the ranges of to_json()'s stops in place. The first stop is where the forecast
    starts: the origin, or the station the train was last seen leaving."""
    since = datetime.fromisoformat(stops[0]["likely"])
    for s in stops[1:]:
        likely, sched = datetime.fromisoformat(s["likely"]), datetime.fromisoformat(s["scheduled"])
        early, late = usual_error((likely - since).total_seconds() / 3600)
        d = s["delay_min"]
        # Fog and everything else are separate causes, so they add like independent errors.
        low = likely - timedelta(minutes=hypot(d["likely"] - d["low"], early))
        high = likely + timedelta(minutes=hypot(d["high"] - d["likely"], late))
        s["earliest"] = max(low, since).isoformat(timespec="minutes")
        s["latest"] = high.isoformat(timespec="minutes")
        for key, t in (("low", s["earliest"]), ("high", s["latest"])):
            d[key] = round((datetime.fromisoformat(t) - sched).total_seconds() / 60)
