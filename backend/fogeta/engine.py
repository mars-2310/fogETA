"""Fog delay simulation.

Walk the train along its timetable in small steps. At each step, look up the
forecast visibility at the place and time the train will *actually* be there
(not the scheduled time). In fog, speed is capped by visibility band, so the
train falls behind; once late, it reaches later stretches later, which may put
it into thicker fog or after the fog has lifted. In clear stretches a late
train claws back a little time, as Indian timetables carry some slack.

Every number in FogParams is an assumption to calibrate against real running
data (see README). Three parameter sets give an optimistic / likely /
pessimistic range rather than one falsely precise number.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from .timetable import Train

STEP_KM = 5.0


@dataclass(frozen=True)
class FogParams:
    # (visibility below this many metres, speed cap km/h). Railway rules allow
    # up to 75 km/h in fog with fog devices; in dense fog loco pilots run far
    # slower, and fog signalling rules (fewer trains per block section) add queueing.
    bands: tuple[tuple[float, float], ...] = ((50, 25), (200, 45), (500, 75), (1000, 100))
    vis_factor: float = 1.0  # scale forecast visibility (forecast uncertainty)
    recovery: float = 0.05  # share of scheduled running time a late train can make up in clear weather
    min_dwell: float = 2.0  # minutes a late train still spends at a stop

    def cap(self, vis_m: float) -> float | None:
        for limit, speed in self.bands:
            if vis_m < limit:
                return speed
        return None


SCENARIOS = {
    "optimistic": FogParams(bands=((50, 35), (200, 60), (500, 75)), vis_factor=1.4, recovery=0.07),
    "likely": FogParams(),
    "pessimistic": FogParams(bands=((50, 15), (200, 30), (500, 60), (1000, 90)), vis_factor=0.7, recovery=0.03),
}


@dataclass
class StopETA:
    code: str
    name: str
    scheduled: datetime
    predicted: datetime

    @property
    def delay_min(self) -> float:
        return (self.predicted - self.scheduled).total_seconds() / 60


@dataclass
class Section:
    """Stretch between two consecutive stops, with the delay fog added there."""
    from_code: str
    to_code: str
    added_min: float = 0.0
    fog_km: float = 0.0
    worst_vis_m: float = math.inf
    fog_start: datetime | None = None
    fog_end: datetime | None = None


@dataclass
class Run:
    scenario: str
    stops: list[StopETA]
    sections: list[Section] = field(default_factory=list)

    @property
    def final_delay_min(self) -> float:
        return self.stops[-1].delay_min


def service_start(train: Train, service_date: str, dep_override: str | None = None) -> datetime:
    hhmm = dep_override or train.origin_dep_hhmm
    return datetime.fromisoformat(f"{service_date}T{hhmm}")


def simulate(train: Train, start: datetime, provider, params: FogParams, scenario: str = "",
             from_code: str | None = None, late_min: float = 0.0) -> Run:
    """Simulate one run.

    start: scheduled departure from the origin (IST).
    from_code / late_min: live mode. The train is at (or just leaving) station
    from_code, running late_min minutes late; simulate the rest of the route.
    Without from_code, late_min is a late start from the origin.
    """
    pts = train.points
    i0 = train.index_of(from_code) if from_code else 0
    sched = lambda m: start + timedelta(minutes=m)
    t = sched(pts[i0].sched_dep) + timedelta(minutes=late_min)
    delay = late_min

    stops = [StopETA(pts[i0].code, pts[i0].name, sched(pts[i0].sched_dep), t)]
    sections: list[Section] = []
    sec = Section(pts[i0].code, "")

    for a, b in zip(pts[i0:], pts[i0 + 1:]):
        dist = b.km - a.km
        run_min = max(b.sched_arr - a.sched_dep, 0.0)
        n = max(1, math.ceil(dist / STEP_KM))
        sub_km, sub_min = dist / n, run_min / n
        sched_speed = dist / run_min * 60 if run_min > 0 else math.inf
        for k in range(n):
            f = (k + 0.5) / n
            lat = a.lat + f * (b.lat - a.lat)
            lon = a.lon + f * (b.lon - a.lon)
            vis = provider.visibility(lat, lon, t) * params.vis_factor
            cap = params.cap(vis)
            if cap is not None and cap < sched_speed:
                dt = sub_km / cap * 60
                sec.added_min += dt - sub_min
                sec.fog_km += sub_km
                sec.worst_vis_m = min(sec.worst_vis_m, vis)
                sec.fog_start = sec.fog_start or t
                sec.fog_end = t + timedelta(minutes=dt)
            else:
                dt = sub_min - min(sub_min * params.recovery, max(delay, 0.0))
                sec.added_min += dt - sub_min  # negative: time recovered
            t += timedelta(minutes=dt)
            delay += dt - sub_min

        if b.is_stop:
            stops.append(StopETA(b.code, b.name, sched(b.sched_arr), t))
            sec.to_code = b.code
            sections.append(sec)
            sec = Section(b.code, "")
            dwell = b.sched_dep - b.sched_arr
            if b is not pts[-1]:
                dep = max(sched(b.sched_dep), t + timedelta(minutes=min(dwell, params.min_dwell)))
                delay = (dep - sched(b.sched_dep)).total_seconds() / 60
                t = dep
    return Run(scenario, stops, sections)


@dataclass
class Prediction:
    train: Train
    runs: dict[str, Run]

    def stop_table(self):
        """Rows of (stop, likely ETA, earliest, latest) for the stops still ahead."""
        lk = self.runs["likely"]
        op, pe = self.runs["optimistic"], self.runs["pessimistic"]
        return [(s, s, op.stops[i], pe.stops[i]) for i, s in enumerate(lk.stops)]


def predict(train: Train, start: datetime, provider, from_code: str | None = None,
            late_min: float = 0.0, scenarios=None) -> Prediction:
    provider.prepare(train)
    scenarios = scenarios or SCENARIOS
    return Prediction(train, {name: simulate(train, start, provider, p, name, from_code, late_min)
                              for name, p in scenarios.items()})
