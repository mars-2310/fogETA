"""Will you make your connection, and when is it worth telling you that you might not?

Two things make this hard:

* Train updates are patchy. A GPS position can be minutes or an hour old. A train that hasn't
  reported for a while has most likely stopped somewhere (fog, a signal, a crossing): it can only
  have lost time since, not gained it. So the older the last position, the later the arrival could
  be. `widen` stretches the late end of the arrival range by the silence.
* The time it takes to change platforms varies: a quick hop at a small station, a footbridge and
  crowds at a big junction, slower still with luggage or children. `change_time` gives a range
  instead of one number, and `chance` draws from it.

`decide` then turns each new reading into at most one alert: escalate only when the reading is
trustworthy (a fresh position near the change, confirmed by a second check, or no time left to wait), never repeat a
level already sent, and only say "back on track" once the chance has clearly recovered.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

# minutes to get off, find the platform, cross and board: (quickest, usual, slowest)
PACE = {
    "quick": (5, 10, 20),     # light bag, knows the station
    "normal": (8, 15, 30),
    "luggage": (12, 25, 45),  # heavy bags, children, elderly, or a first visit
}
# Big junctions with many platforms, long footbridges and crowds: add this much.
BIG_STATIONS = {
    "NDLS", "DLI", "NZM", "ANVT", "HWH", "SDAH", "KOAA", "CSMT", "LTT", "BCT", "MMCT", "DR", "MAS", "MS",
    "SBC", "YPR", "SC", "HYB", "PNBE", "DNR", "LKO", "LJN", "CNB", "PRYJ", "DDU", "BSB", "GKP", "ADI",
    "JP", "BPL", "NGP", "ET", "JHS", "AGC", "MTJ", "GWL", "KOTA", "UMB", "LDH", "ASR", "JAT", "GHY",
    "BBS", "VSKP", "BZA", "PUNE", "ERS", "TVC", "CBE", "MAO", "RNC", "TATA", "ASN", "MFP", "BJU",
}
BIG_EXTRA = (2, 5, 10)

FRESH_MIN = 15  # a GPS position this recent is as good as it gets
LEVELS = ("ok", "at_risk", "likely_miss")


def change_time(code: str, pace: str = "normal") -> tuple[int, int, int]:
    lo, mode, hi = PACE.get(pace, PACE["normal"])
    if code in BIG_STATIONS:
        lo, mode, hi = lo + BIG_EXTRA[0], mode + BIG_EXTRA[1], hi + BIG_EXTRA[2]
    return lo, mode, hi


ACROSS_TOWN_KM = 6  # when we don't know how far apart two stations are


def transfer_time(from_code: str, to_code: str, km: float | None, pace: str = "normal") -> tuple[int, int, int]:
    """Minutes from getting off one train to boarding the next. At the same station, just the
    platform change. At another station in the same city, add the trip across town (auto or
    taxi; roads are about 1.4x the straight line, slow in fog and traffic)."""
    lo, mode, hi = change_time(to_code, pace)
    if from_code == to_code:
        return lo, mode, hi
    km = ACROSS_TOWN_KM if km is None else km
    return round(lo + 5 + 2 * km), round(mode + 8 + 4 * km), round(hi + 15 + 8 * km)


def silence(updated: str | None, now: datetime) -> float | None:
    """Minutes since the train last reported its position (None: not tracked)."""
    if not updated:
        return None
    try:
        return max(0.0, (now - datetime.fromisoformat(updated[:16])).total_seconds() / 60)
    except ValueError:
        return None


def confidence(silent: float | None) -> str:
    """observed: a fresh position. patchy: a position, but an old one. forecast: none at all."""
    if silent is None:
        return "forecast"
    return "observed" if silent <= FRESH_MIN else "patchy"


def widen(stop: dict, silent: float | None) -> dict:
    """An arrival forecast made from an old position, stretched for the time the train has been
    silent: it may have been standing still all that while."""
    if not silent or silent <= FRESH_MIN:
        return stop
    lost = silent - FRESH_MIN
    shift = lambda iso, m: (datetime.fromisoformat(iso) + timedelta(minutes=m)).isoformat(timespec="minutes")
    out = {**stop, "likely": shift(stop["likely"], lost / 3), "latest": shift(stop["latest"], lost)}
    if stop.get("scheduled") and "delay_min" in stop:
        late = lambda iso: round((datetime.fromisoformat(iso) - datetime.fromisoformat(stop["scheduled"])).total_seconds() / 60)
        out["delay_min"] = {**stop["delay_min"], "likely": late(out["likely"]), "high": late(out["latest"])}
    return out


def chance(arrive: dict, depart: dict, change: tuple[int, int, int], n: int = 4000) -> float:
    """Chance of making a change: the arrival anywhere in its forecast range (most likely the
    likely time), the next train's departure the same, and the change itself anywhere in its range."""
    rnd = random.Random(7)  # the same answer every time for the same forecast
    t = lambda x: datetime.fromisoformat(x).timestamp() / 60
    a = t(arrive["earliest"]), t(arrive["likely"]), t(arrive["latest"])
    d = t(depart["earliest"]), t(depart["likely"]), t(depart["latest"])
    tri = lambda lo, mode, hi: lo if hi - lo < 0.5 else rnd.triangular(lo, hi, min(max(mode, lo), hi))
    made = sum(tri(*a) + tri(change[0], change[1], change[2]) <= tri(*d) for _ in range(n))
    return made / n


# ---------- when to alert ----------

AT_RISK = 0.7      # below this, the connection is at risk
LIKELY_MISS = 0.3  # below this, you'll probably miss it
RECOVERED = 0.8    # an alerted connection is back on track only above this
CONFIRM = 2        # readings in a row needed to escalate on patchy or forecast-only data
URGENT_MIN = 60    # this close to the change, don't wait for a second reading
NEAR_MIN = 180     # a fresh position counts as sure only this close: further out, most of the risk is still forecast


def level_for(p: float, current: str = "ok") -> str:
    """The level a chance puts you at, with some stickiness so a reading that wobbles around a
    threshold doesn't flip the level back and forth."""
    if p < LIKELY_MISS:
        return "likely_miss"
    if p < AT_RISK:
        return "likely_miss" if current == "likely_miss" and p < LIKELY_MISS + 0.1 else "at_risk"
    if current != "ok" and p < RECOVERED:
        return "at_risk"
    return "ok"


def decide(state: dict | None, p: float, conf: str, minutes_left: float) -> tuple[dict, str | None]:
    """One reading for one change -> the new state, and the alert to send, if any:
    "at_risk", "likely_miss" or "recovered".

    state: {"level": what we last told them ("ok" before any alert), "pending": a worse level seen
    but not yet confirmed, "seen": how many readings in a row have shown it}."""
    state = dict(state or {"level": "ok", "pending": None, "seen": 0})
    told = state["level"]
    now = level_for(p, told)
    rank = LEVELS.index

    if rank(now) > rank(told):
        sure = (conf == "observed" and minutes_left <= NEAR_MIN) or minutes_left <= URGENT_MIN or p < 0.1
        seen = state["seen"] + 1 if state.get("pending") and rank(state["pending"]) <= rank(now) else 1
        if sure or seen >= CONFIRM:
            return {"level": now, "pending": None, "seen": 0}, now
        return {"level": told, "pending": now, "seen": seen}, None

    state.update(pending=None, seen=0)
    if now == "ok" and told != "ok":
        return {"level": "ok", "pending": None, "seen": 0}, "recovered"
    if rank(now) < rank(told):
        state["level"] = now  # eased from "likely miss" to "at risk": not worth a message
    return state, None
