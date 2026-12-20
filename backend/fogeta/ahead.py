"""What trains ahead of ours have just experienced on the same track.

The fog engine only knows about fog. A train that has just run the stretch we're coming to
shows everything at once: fog, signals, queues, cautious driving. So where a recent one
exists, the simulation blends its running speed with the engine's.

Only times RailRadar marks as observed are used. Between stations it carries the last known
delay forward, which says nothing about the track. The numbers below are starting guesses;
scripts/backtest_ahead.py measures whether they help.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import median

from .timetable import Train

MIN_KM = 20.0  # shorter stretches are mostly station approach and rounding
SLOWED = 1.05  # took this much longer than its own schedule: the track was slow, not the train
FULL_H, GONE_H = 1.0, 5.0  # a train this recent counts fully; this old, not at all
HALF_LIFE_H = 1.0  # among trains ahead, newer ones count more


@dataclass(frozen=True)
class Stretch:
    """One train's run between two stations where it was actually observed."""
    number: str
    from_code: str
    to_code: str
    left: datetime
    reached: datetime
    km: float
    run_min: float  # without booked halts in between
    sched_min: float

    @property
    def pace(self) -> float:
        return self.run_min / self.km

    @property
    def slowed(self) -> bool:
        return self.run_min > self.sched_min * SLOWED


def stretches(train: Train, seen: list[dict] | None) -> list[Stretch]:
    """`seen`: [{code, arr, dep, observed}] as returned by RailRadar.live()."""
    index = {p.code: i for i, p in enumerate(train.points)}
    obs = sorted((index[s["code"]], s) for s in seen or [] if s.get("observed") and s["code"] in index)
    out = []
    for (i, a), (j, b) in zip(obs, obs[1:]):
        left, reached = a.get("dep"), b.get("arr")
        if not left or not reached:
            continue
        pts = train.points
        left, reached = datetime.fromisoformat(left), datetime.fromisoformat(reached)
        halts = sum(p.sched_dep - p.sched_arr for p in pts[i + 1:j] if p.is_stop)
        km, sched = pts[j].km - pts[i].km, pts[j].sched_arr - pts[i].sched_dep - halts
        run = (reached - left).total_seconds() / 60 - halts
        if km >= MIN_KM and run > 0 and sched > 0:
            out.append(Stretch(train.number, pts[i].code, pts[j].code, left, reached, km, run, sched))
    return out


class TrainsAhead:
    """Evidence along one train's route, as known at `now`."""

    def __init__(self, train: Train, found: list[Stretch], now: datetime):
        at = {p.code: p for p in train.points}
        self.items: list[tuple[float, float, Stretch]] = []
        for s in found:
            a, b = at.get(s.from_code), at.get(s.to_code)
            if s.number == train.number or s.reached > now or not a or not b:
                continue
            # Same direction, and the same line rather than another way round.
            if b.km > a.km and abs((b.km - a.km) - s.km) <= max(3.0, 0.05 * s.km):
                self.items.append((a.km, b.km, s))
        self.used: set[Stretch] = set()

    def step(self, km: float, when: datetime, step_km: float, sched_min: float, clear_min: float):
        """(weight, {scenario: minutes}) for a step of track at `km` reached at `when`, or None."""
        found = []
        for k0, k1, s in self.items:
            if not k0 <= km < k1:
                continue
            passed = s.left + (s.reached - s.left) * ((km - k0) / (k1 - k0))
            gap = (when - passed).total_seconds() / 3600
            if not 0 <= gap < GONE_H:
                continue
            slow = s.pace * step_km
            if not s.slowed and slow > sched_min * SLOWED:
                continue  # a slower train keeping its own time says nothing about ours
            minutes = slow if s.slowed and slow > sched_min else clear_min
            found.append((gap, minutes, s))
        if not found:
            return None
        self.used.update(s for _, _, s in found)
        n, newest = len(found), min(g for g, _, _ in found)
        recent = min(1.0, (GONE_H - newest) / (GONE_H - FULL_H))
        minutes = [m for _, m, _ in found]
        if n >= 4:
            likely = median(minutes)
        else:
            w = [0.5 ** (g / HALF_LIFE_H) for g, _, _ in found]
            likely = sum(a * b for a, b in zip(w, minutes)) / sum(w)
        # One train alone may have had its own trouble, so it never counts for more than half.
        return recent * n / (n + 1), {"optimistic": min(minutes), "likely": likely, "pessimistic": max(minutes)}

    def to_json(self) -> list[dict]:
        return [{
            "number": s.number, "from": s.from_code, "to": s.to_code,
            "left": s.left.isoformat(timespec="minutes"), "reached": s.reached.isoformat(timespec="minutes"),
            "speed_kmh": round(60 / s.pace), "scheduled_kmh": round(s.km / s.sched_min * 60),
            "lost_min": round(s.run_min - s.sched_min),
        } for s in sorted(self.used, key=lambda s: s.reached, reverse=True)]
