"""Fog delay simulation.

Walk the train along its timetable in small steps. At each step, look up the
forecast visibility at the place and time the train will *actually* be there
(not the scheduled time). In fog, speed is capped by the railway's fog working
rules, which depend on the signalling, so the train falls behind; once late, it reaches later stretches later, which may put
it into thicker fog or after the fog has lifted. In clear stretches a late
train claws back a little time, as Indian timetables carry some slack.

The speed limits come from Northern Railway's rules, SR 3.61/4
(https://gsrnr.netlify.app), repeated in Delhi Division Safety Circular 08/2024.
With a fog safe device on the locomotive:
- absolute block: at most 75 km/h
- automatic block: 75 km/h after a green signal, 30 km/h after a double yellow
Without a working device: 60 km/h in automatic or double-distant territory, below
50 km/h elsewhere. Fog procedure at a station starts when a test object 180 m away
can't be seen; on automatic sections at most two trains are then let in between
stations, so a train following another meets more double yellows.

The rules don't tie speed to visibility in metres beyond that: the loco pilot
judges. The numbers marked "assumed" in FogParams fill that gap and need
calibrating against real running data (see README). Three parameter sets give an optimistic / likely /
pessimistic range rather than one falsely precise number.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from .signalling import automatic_hops
from .timetable import Train

STEP_KM = 5.0
VERY_DENSE_M = 50.0


@dataclass(frozen=True)
class FogParams:
    auto_kmh: float = 75  # rule: automatic block, after a green signal
    absolute_kmh: float = 75  # rule: absolute block
    caution_kmh: float = 30  # rule: automatic block, after a double yellow
    spacing_vis_m: float = 180  # rule: fog procedure starts when this far can't be seen
    fog_vis_m: float = 500  # assumed: loco pilots treat visibility below this as fog
    caution_share: float = 0.25  # assumed: distance run on double yellow during fog procedure
    very_dense_kmh: float = 25  # assumed: what loco pilots do below 50 m, whatever the rule allows
    vis_factor: float = 1.0  # scale forecast visibility (forecast uncertainty)
    recovery: float = 0.05  # share of scheduled running time a late train can make up in clear weather
    min_dwell: float = 2.0  # minutes a late train still spends at a stop

    def cap(self, vis_m: float, automatic: bool = False) -> float | None:
        """Speed limit in km/h, or None if it isn't foggy."""
        if vis_m >= self.fog_vis_m:
            return None
        speed = self.auto_kmh if automatic else self.absolute_kmh
        if automatic and vis_m < self.spacing_vis_m:
            # Average speed over a mix of green and double yellow signals.
            speed = 1 / ((1 - self.caution_share) / speed + self.caution_share / self.caution_kmh)
        return min(speed, self.very_dense_kmh) if vis_m < VERY_DENSE_M else speed


SCENARIOS = {
    "optimistic": FogParams(caution_share=0.1, very_dense_kmh=35, vis_factor=1.4, recovery=0.07),
    "likely": FogParams(),
    # No working fog safe device on the locomotive, and a train ahead half the way.
    "pessimistic": FogParams(auto_kmh=60, absolute_kmh=50, caution_share=0.5, very_dense_kmh=15,
                             vis_factor=0.7, recovery=0.03),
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
    ahead_min: float = 0.0  # delay taken from what trains ahead lost here, on top of added_min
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
             from_code: str | None = None, late_min: float = 0.0, ahead=None) -> Run:
    """Simulate one run.

    start: scheduled departure from the origin (IST).
    from_code / late_min: live mode. The train is at (or just leaving) station
    from_code, running late_min minutes late; simulate the rest of the route.
    Without from_code, late_min is a late start from the origin.
    ahead: a TrainsAhead, blended in wherever a train has just run the same track.
    """
    pts = train.points
    automatic = automatic_hops(pts)
    i0 = train.index_of(from_code) if from_code else 0
    sched = lambda m: start + timedelta(minutes=m)
    t = sched(pts[i0].sched_dep) + timedelta(minutes=late_min)
    delay = late_min

    stops = [StopETA(pts[i0].code, pts[i0].name, sched(pts[i0].sched_dep), t)]
    sections: list[Section] = []
    sec = Section(pts[i0].code, "")

    for a, b, auto in zip(pts[i0:], pts[i0 + 1:], automatic[i0:]):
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
            cap = params.cap(vis, auto)
            clear = sub_min - min(sub_min * params.recovery, max(delay, 0.0))
            known = ahead.step(a.km + f * dist, t, sub_km, sub_min, clear) if ahead and sub_min > 0 else None
            weight, seen_min = known if known else (0.0, None)
            if cap is not None and cap < sched_speed:
                dt = sub_km / cap * 60
                sec.fog_km += sub_km
                sec.worst_vis_m = min(sec.worst_vis_m, vis)
                sec.fog_start = sec.fog_start or t
                sec.fog_end = t + timedelta(minutes=dt)
            else:
                dt = clear
            sec.added_min += (1 - weight) * (dt - sub_min)  # negative: time recovered
            if known:
                extra = weight * (seen_min[scenario or "likely"] - sub_min)
                sec.ahead_min += extra
                dt = sub_min + (1 - weight) * (dt - sub_min) + extra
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
            late_min: float = 0.0, scenarios=None, ahead=None) -> Prediction:
    provider.prepare(train)
    scenarios = scenarios or SCENARIOS
    return Prediction(train, {name: simulate(train, start, provider, p, name, from_code, late_min, ahead)
                              for name, p in scenarios.items()})
