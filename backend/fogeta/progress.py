"""Where a running train was last really seen, so the forecast can restart from there.

Each time a train is observed at another station, everything before it is settled: the forecast
becomes that station's actual departure plus the fog engine for the track still ahead.

RailRadar's "current station" isn't enough on its own. Between stations it often carries the last
known delay forward along the timetable, which looks live but holds no new information.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .timetable import Train


@dataclass(frozen=True)
class Anchor:
    code: str
    left: datetime  # when it left (or, if it's still standing there, the soonest it can)
    late_min: float


def last_observed(train: Train, start: datetime, position: dict) -> Anchor | None:
    """The furthest station the train is reported standing at now, or was observed leaving.
    None if there isn't one: use RailRadar's own position instead.

    position: RailRadar.live()'s answer. start: scheduled departure from the origin."""
    index = {p.code: i for i, p in enumerate(train.points)}
    left_from = [s for s in position.get("seen") or [] if s.get("observed") and s.get("dep") and s["code"] in index]
    last = max(left_from, key=lambda s: index[s["code"]], default=None)

    here = position.get("station")
    if position.get("where") == "at-station" and here in index and (last is None or index[here] > index[last["code"]]):
        # Standing at a station is new information even when no passenger's GPS confirmed it. It
        # hasn't left yet, so it leaves no earlier than the report, nor before a short stop.
        p = train.points[index[here]]
        due = start + timedelta(minutes=p.sched_dep)
        arr = next((s.get("arr") for s in position.get("seen") or [] if s["code"] == here), None)
        left = (max(due, datetime.fromisoformat(arr) + timedelta(minutes=min(p.sched_dep - p.sched_arr, 2))) if arr
                else due + timedelta(minutes=position.get("delay_min") or 0))
        if position.get("updated"):
            left = max(left, datetime.fromisoformat(position["updated"]))
        return Anchor(here, left, (left - due).total_seconds() / 60)
    if last is None:
        return None
    due = start + timedelta(minutes=train.points[index[last["code"]]].sched_dep)
    left = datetime.fromisoformat(last["dep"])
    return Anchor(last["code"], left, (left - due).total_seconds() / 60)
