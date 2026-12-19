"""Shared logic for the HTTP API and the agent tools."""
from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fogeta.cli import fmt_delay, iso, to_json
from fogeta.engine import predict, service_start
from fogeta.observed import ObservedCorrection, shared_stations
from fogeta import railradar as rr_mod
from fogeta.timetable import DATA_DIR, load_train, train_from_data

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))


class BadRequest(ValueError):
    pass


class Unavailable(RuntimeError):
    """A data source we need (RailRadar) can't be reached right now: HTTP 503."""


# Every train in India via RailRadar, when a key is configured (see set_railradar).
# Without it, FogETA covers only the trains bundled in backend/data/trains.
_rr: rr_mod.RailRadar | None = None


def set_railradar(client: rr_mod.RailRadar | None) -> None:
    global _rr
    _rr = client


def corrected(provider, store=None, wait: bool = True) -> ObservedCorrection:
    """The forecast, corrected with live airport visibility reports."""
    return ObservedCorrection(provider, shared_stations(store, wait))


def today_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def _bundled() -> set[str]:
    return {p.stem for p in DATA_DIR.glob("*.json")}


@lru_cache(maxsize=2048)
def _train(number: str):
    """A train's route: bundled file, else RailRadar (fetched once, then from the store).
    Failures aren't cached (lru_cache only keeps return values), so they're retried."""
    if number in _bundled():
        return load_train(number)
    if _rr is None:
        raise BadRequest(f"Train {number} isn't covered yet. Covered: {', '.join(sorted(_bundled()))}")
    try:
        return train_from_data(_rr.train(number))
    except rr_mod.NotFound:
        raise BadRequest(f"There's no train {number} in Indian Railways' current list")
    except rr_mod.Unavailable:
        raise Unavailable(f"Can't load train {number}'s timetable right now. Try again in a few minutes.")
    except ValueError:
        raise BadRequest(f"Train {number}'s timetable has no usable route")


def train_numbers() -> list[str]:
    """Trains we have full timetables for: bundled, plus any fetched from RailRadar so far."""
    return sorted(_bundled() | set(_rr.saved_trains() if _rr else []))


def _summary(t) -> dict:
    stops = t.stops()
    return {
        "number": t.number, "name": t.name,
        "from": {"code": stops[0].code, "name": stops[0].name},
        "to": {"code": stops[-1].code, "name": stops[-1].name},
        "departs": t.origin_dep_hhmm,
        "duration_min": round(stops[-1].sched_arr),
        "stops": [{"code": s.code, "name": s.name} for s in stops],
        "run_days": list(t.run_days),
    }


def list_trains(query: str = "", number: str | None = None) -> list[dict]:
    """Trains with full timetables, optionally filtered. `number` returns just that train,
    fetching its timetable from RailRadar if we don't have it yet."""
    if number:
        return [_summary(get_train(number))]
    q = query.strip().lower()
    out = []
    for n in train_numbers():
        t = _train(n)
        hay = " ".join([t.number, t.name] + [f"{s.code} {s.name}" for s in t.stops()]).lower()
        if not q or q in hay:
            out.append(_summary(t))
    return out


def search_trains(query: str, limit: int = 40) -> list[dict]:
    """Search every train in India by number, name or end station code.
    `saved` says whether we already have its full timetable (no RailRadar request to open it)."""
    q = query.strip().lower()
    if not q:
        return []
    saved = set(train_numbers())
    rows: list[list[str]] = []
    if _rr is not None:
        try:
            rows = _rr.directory()
        except (rr_mod.Unavailable, rr_mod.NotFound):
            rows = []
    if not rows:  # no directory: search what we have
        rows = [[t["number"], t["name"], t["from"]["code"], t["to"]["code"]] for t in list_trains()]
    words = q.split()
    hits = []
    for number, name, src, dst in rows:
        n, nm = number.lower(), name.lower()
        hay = f"{n} {nm} {src.lower()} {dst.lower()}"
        if n == q:
            rank = 0
        elif n.startswith(q):
            rank = 1
        elif all(w in hay for w in words):  # every word somewhere: "delhi varanasi vande"
            rank = 2 if nm.startswith(words[0]) else 3
        else:
            continue
        hits.append((rank, number not in saved, number, name, src, dst))
    hits.sort()
    return [{"number": n, "name": nm, "from": src, "to": dst, "saved": not unsaved}
            for _, unsaved, n, nm, src, dst in hits[:limit]]


def get_train(number: str):
    number = str(number).strip()
    if not re.fullmatch(r"\d{5}", number):
        raise BadRequest("A train number has five digits, e.g. 12301")
    return _train(number)


def check_date(date: str | None) -> str:
    date = (date or today_ist()).strip()
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise BadRequest("date must be YYYY-MM-DD")
    today = datetime.now(IST).date()
    if not (today - timedelta(days=2) <= d <= today + timedelta(days=2)):
        raise BadRequest("Forecasts cover trains leaving between two days ago and two days from now")
    return date


def live_position(train, date: str) -> dict | None:
    """Where the train is right now, if it's running and RailRadar has a GPS position for it."""
    if _rr is None:
        return None
    start = service_start(train, date, None)
    now = datetime.now(IST).replace(tzinfo=None)
    if not (start - timedelta(minutes=30) <= now <= start + timedelta(days=3)):
        return None  # not left yet, or long finished: don't spend a request
    try:
        pos = _rr.live(train.number, date)
    except (rr_mod.NotFound, rr_mod.Unavailable):
        log.warning("no live position for %s", train.number, exc_info=True)
        return None
    if not pos or pos.get("status") not in ("running", None):
        return None
    try:
        train.index_of(pos["station"])
    except KeyError:
        return None
    return pos


def _with_covered(out: dict, train, start: datetime, seen: list[dict] | None) -> None:
    """A forecast from mid-route still shows the whole journey: the stops already passed go in
    front, with the times the train really passed them where known (`passed: true`)."""
    pts = train.points
    i0 = train.index_of(out["stops"][0]["code"])
    base = pts[i0].km
    out["path"] = [[round(p.lat, 3), round(p.lon, 3), round(p.km, 1)] for p in pts]
    for st in out["stops"]:
        st["km"] = round(st["km"] + base, 1)
    real = {x["code"]: x for x in seen or []}
    covered = []
    for j, p in enumerate(pts[:i0]):
        if not (p.is_stop or j == 0):
            continue
        sched = start + timedelta(minutes=p.sched_dep if j == 0 else p.sched_arr)
        r = real.get(p.code) or {}
        actual = (r.get("dep") or r.get("arr")) if j == 0 else (r.get("arr") or r.get("dep"))
        delay = round((datetime.fromisoformat(actual) - sched).total_seconds() / 60) if actual else None
        t = actual or iso(sched)
        covered.append({
            "code": p.code, "name": p.name, "lat": round(p.lat, 3), "lon": round(p.lon, 3), "km": round(p.km, 1),
            "scheduled": iso(sched), "likely": t, "earliest": t, "latest": t,
            "delay_min": {"likely": delay or 0, "low": delay or 0, "high": delay or 0},
            "passed": True, "actual": actual, "observed": bool(r.get("observed")) if actual else False,
        })
    out["stops"] = covered + out["stops"]


def _conditions(out: dict, provider) -> dict | None:
    """Time and visibility where the train is right now (or at departure if it hasn't left,
    or on arrival if it's in), for the page's train scene."""
    stops, path = out["stops"], out["path"]
    times = [datetime.fromisoformat(st["likely"]) for st in stops]
    now = datetime.now(IST).replace(tzinfo=None)
    if now < times[0]:
        phase, t, km = "before", times[0], stops[0]["km"]
    elif now >= times[-1]:
        phase, t, km = "arrived", times[-1], stops[-1]["km"]
    else:
        i = max(j for j in range(len(times)) if times[j] <= now)
        span = max((times[i + 1] - times[i]).total_seconds(), 1)
        f = (now - times[i]).total_seconds() / span
        phase, t, km = "running", now, stops[i]["km"] + f * (stops[i + 1]["km"] - stops[i]["km"])
    j = 0
    while j < len(path) - 2 and path[j + 1][2] < km:
        j += 1
    a, b = path[j], path[min(j + 1, len(path) - 1)]
    f = max(0.0, min(1.0, (km - a[2]) / (b[2] - a[2]))) if b[2] > a[2] else 0.0
    lat, lon = a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])
    try:
        vis = provider.visibility(lat, lon, t)
    except Exception:  # noqa: BLE001
        log.warning("no visibility for the scene", exc_info=True)
        return None
    near = min(stops, key=lambda st: abs(st["km"] - km))
    return {"phase": phase, "time": iso(t), "lat": round(lat, 3), "lon": round(lon, 3),
            "visibility_m": round(vis), "near": near["name"]}


def run_prediction(provider, train_number, date=None, at=None, late=0.0, dep=None, live=False) -> dict:
    train = get_train(train_number)
    date = check_date(date)
    if at:
        at = at.strip().upper()
        try:
            train.index_of(at)
        except KeyError:
            raise BadRequest(f"{at} is not on the route of {train.number}")
    try:
        late = float(late or 0)
    except (TypeError, ValueError):
        raise BadRequest("late must be a number of minutes")
    if not -60 <= late <= 24 * 60:
        raise BadRequest("late must be between -60 and 1440 minutes")
    if dep and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", dep):
        raise BadRequest("dep must be HH:MM")

    day = datetime.strptime(date, "%Y-%m-%d")
    if not train.runs_on(day):
        days = ", ".join(d.capitalize() for d in train.run_days)
        raise BadRequest(f"{train.number} doesn't leave {train.points[0].name} on {day:%A}s (it runs {days})")
    position = None
    if live and not at and not dep:
        position = live_position(train, date)
        if position:
            at, late = position["station"], float(position["delay_min"])
    start = service_start(train, date, dep)
    pred = predict(train, start, provider, at, late)
    out = to_json(pred, start)
    final = out["stops"][-1]
    d = final["delay_min"]
    out["summary"] = {
        "destination": final["name"],
        "delay_likely": fmt_delay(d["likely"]),
        "delay_range_min": [d["low"], d["high"]],
        "headline": (f"{train.number} into {final['name']}: {fmt_delay(d['likely'])} "
                     f"(range {fmt_delay(d['low'])} to {fmt_delay(d['high'])})"),
    }
    out["mode"] = "live" if at else "pre-departure"
    if hasattr(provider, "used"):
        recent = datetime.now(IST).replace(tzinfo=None) - timedelta(hours=3)
        out["observations"] = provider.used(since=recent)
    if at:
        _with_covered(out, train, start, (position or {}).get("seen"))
    out["inputs"] = {"date": date, "at": at, "late": late, "dep": dep or train.origin_dep_hhmm}
    if position:
        out["live"] = position
    out["conditions"] = _conditions(out, provider)
    out["timetable_source"] = train.source
    return out


def _served_stations() -> dict[str, dict]:
    seen: dict[str, dict] = {}
    for n in train_numbers():
        for s in _train(n).stops():
            st = seen.setdefault(s.code, {"code": s.code, "name": s.name, "trains": 0})
            st["trains"] += 1
    return seen


def _all_station_names() -> dict[str, str]:
    if _rr is None:
        return {}
    try:
        return _rr.stations()
    except (rr_mod.Unavailable, rr_mod.NotFound):
        return {}


def list_stations(query: str = "", limit: int = 40) -> list[dict]:
    """Stations, most-served first. Without a query: stations our saved trains stop at.
    With a query: every station in India that matches (code or name), when RailRadar is set up.
    `trains` counts saved trains that stop there."""
    q = query.strip().lower()
    seen = _served_stations()
    if q:
        for code, name in _all_station_names().items():
            if code.startswith("XX-") or name.lower().endswith((" cabin", " yard", " goods", " siding")):
                continue  # not passenger stations
            if code not in seen and (q in code.lower() or q in name.lower()):
                seen[code] = {"code": code, "name": name, "trains": 0}
    out = [s for s in seen.values() if not q or q in s["code"].lower() or q in s["name"].lower()]
    out.sort(key=lambda s: (s["code"].lower() != q, -s["trains"], not s["name"].lower().startswith(q), s["name"]))
    return out[:limit] if q else out


def _stop_view(s: dict) -> dict:
    return {k: s[k] for k in ("scheduled", "likely", "earliest", "latest", "delay_min")}


def _at(day, hhmm: str | None, day_no: int | None, base_day_no: int) -> str | None:
    """ISO time on `day` + (day_no - base_day_no) days."""
    if not hhmm or not day_no:
        return None
    h, m = map(int, hhmm.split(":")[:2])
    t = datetime(day.year, day.month, day.day, h, m) + timedelta(days=day_no - base_day_no)
    return t.isoformat(timespec="minutes")


def journey(provider, from_code: str, to_code: str, travel_date: str | None = None) -> dict:
    """Trains from from_code to to_code leaving from_code on travel_date (IST).

    `trains`: those we have full timetables for, with fog-adjusted departure and arrival.
    `others`: further direct trains on the route from RailRadar (1 request per search, cached
    for a day), with timetable times only; opening one fetches its timetable and forecasts it."""
    from_code, to_code = (from_code or "").strip().upper(), (to_code or "").strip().upper()
    if not from_code or not to_code:
        raise BadRequest("Give both a from and a to station")
    if from_code == to_code:
        raise BadRequest("From and to stations are the same")
    travel_date = check_date(travel_date)
    day = datetime.strptime(travel_date, "%Y-%m-%d").date()

    results = []
    for n in train_numbers():
        t = _train(n)
        codes = [s.code for s in t.stops()]
        if from_code not in codes or to_code not in codes or codes.index(from_code) > codes.index(to_code):
            continue
        h, m = map(int, t.origin_dep_hhmm.split(":"))
        dep_offset = t.stops()[codes.index(from_code)].sched_dep
        origin_date = day - timedelta(days=int((h * 60 + m + dep_offset) // 1440))
        try:
            out = run_prediction(provider, n, origin_date.isoformat())
        except BadRequest:
            continue  # not running that day, or outside the forecast window
        by_code = {s["code"]: s for s in out["stops"]}
        a, b = by_code[from_code], by_code[to_code]
        results.append({
            "number": t.number, "name": t.name, "date": origin_date.isoformat(),
            "from": {"code": from_code, "name": a["name"], **_stop_view(a)},
            "to": {"code": to_code, "name": b["name"], **_stop_view(b)},
        })
    results.sort(key=lambda r: r["from"]["likely"])

    others, others_note = [], None
    if _rr is not None:
        try:
            have = {r["number"] for r in results}
            for t in _rr.between(from_code, to_code, travel_date):
                if t["number"] in have or not t.get("dep") or not t.get("dep_day"):
                    continue
                dep = _at(day, t["dep"], t["dep_day"], t["dep_day"])
                arr = _at(day, t["arr"], t["arr_day"], t["dep_day"])
                others.append({
                    "number": t["number"], "name": t["name"],
                    "date": (day - timedelta(days=t["dep_day"] - 1)).isoformat(),  # when it leaves its origin
                    "from": {"code": from_code, "name": t.get("from_name") or from_code, "scheduled": dep},
                    "to": {"code": to_code, "name": t.get("to_name") or to_code, "scheduled": arr},
                })
            others.sort(key=lambda r: r["from"]["scheduled"])
        except rr_mod.NotFound:
            pass
        except rr_mod.Unavailable:
            others_note = "Couldn't load the full list of trains on this route right now."

    names = {code: st["name"] for code, st in _served_stations().items()}
    for code, name in _all_station_names().items():
        names.setdefault(code, name)
    for o in others:
        names.setdefault(o["from"]["code"], o["from"]["name"])
        names.setdefault(o["to"]["code"], o["to"]["name"])
    if from_code not in names or to_code not in names:
        missing = from_code if from_code not in names else to_code
        raise BadRequest(f"No station with code {missing}" if _rr else f"No covered train stops at {missing}")
    return {"from": {"code": from_code, "name": names[from_code]},
            "to": {"code": to_code, "name": names[to_code]},
            "date": travel_date, "trains": results, "others": others, "others_note": others_note}


MAX_MAP_CELLS = 450
MAP_STEPS = (0.25, 0.5, 1.0, 2.0, 4.0)  # each divides the next, so cells are shared across zoom levels


def _map_step(south, west, north, east) -> float:
    for step in MAP_STEPS:
        if ((north - south) / step + 2) * ((east - west) / step + 2) <= MAX_MAP_CELLS:
            return step
    return MAP_STEPS[-1]


def fog_map(provider, train_number: str | None, start: str, hours, bbox: str | None = None) -> dict:
    """Hourly visibility over a grid, for the fog heatmap: around a train's route, or over
    `bbox` ("south,west,north,east", the part of the map being looked at).

    Uses the same (corrected) forecast as the delay prediction, so the map and the numbers
    agree. The grid step is the finest of MAP_STEPS that keeps it under MAX_MAP_CELLS points
    (0.25 degrees is the forecast model's own resolution), and the grid snaps to multiples
    of the step, so panning and zooming reuse forecasts already fetched."""
    try:
        t0 = datetime.fromisoformat(start).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    except (TypeError, ValueError):
        raise BadRequest("start must be YYYY-MM-DDTHH:MM")
    now = datetime.now(IST).replace(tzinfo=None)
    if not now - timedelta(days=2) <= t0 <= now + timedelta(days=3):
        raise BadRequest("The fog map covers two days ago to three days ahead")
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        raise BadRequest("hours must be a whole number")
    if not 1 <= hours <= 48:
        raise BadRequest("hours must be between 1 and 48")

    if bbox:
        try:
            south, west, north, east = (float(x) for x in bbox.split(","))
        except ValueError:
            raise BadRequest("bbox must be south,west,north,east in degrees")
        south, north = max(-60.0, south), min(70.0, north)
        if not (south < north and west < east and north - south <= 60 and east - west <= 90):
            raise BadRequest("bbox is empty or too large")
    elif train_number:
        train = get_train(train_number)
        south = min(p.lat for p in train.points) - 1.0
        north = max(p.lat for p in train.points) + 1.0
        west = min(p.lon for p in train.points) - 1.0
        east = max(p.lon for p in train.points) + 1.0
    else:
        raise BadRequest("Give a train or a bbox")

    step = _map_step(south, west, north, east)
    lat0, lon0 = math.floor(south / step) * step, math.floor(west / step) * step
    ny = int(math.ceil((north - lat0) / step)) + 1
    nx = int(math.ceil((east - lon0) / step)) + 1
    cells = [(round(lat0 + j * step, 4), round(lon0 + i * step, 4)) for j in range(ny) for i in range(nx)]

    if hasattr(provider, "prepare_area"):
        provider.prepare_area(lat0, lon0, lat0 + (ny - 1) * step, lon0 + (nx - 1) * step)
    base = getattr(provider, "base", provider)
    if hasattr(base, "prefetch"):
        base.prefetch(cells)
    frames = []
    for h in range(hours):
        t = t0 + timedelta(hours=h)
        frames.append([round(min(max(provider.visibility(la, lo, t), 20.0), 20000.0)) for la, lo in cells])
    return {
        "lat0": lat0, "lon0": lon0, "step": step, "nx": nx, "ny": ny,
        "start": t0.isoformat(timespec="minutes"), "hours": hours,
        "vis": frames,  # [hour][row * nx + col], metres; row 0 is the southern edge
        "airports": provider.used(since=now - timedelta(hours=3)) if hasattr(provider, "used") else [],
    }
