"""Shared logic for the HTTP API and the scheduled watch checks."""
from __future__ import annotations

import logging
import math
import re
import urllib.error
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fogeta.cli import fmt_delay, iso, to_json
from fogeta.engine import predict, service_start
from fogeta.observed import ObservedCorrection, shared_stations
from fogeta import alerts, railradar as rr_mod
from fogeta.progress import last_observed
from fogeta.spread import widen as widen_range
from fogeta.timetable import DATA_DIR, load_train, train_from_data

log = logging.getLogger(__name__)

WEATHER_DOWN = (urllib.error.URLError, TimeoutError)  # the weather service failed or refused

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
    if not pos or pos.get("status") not in ("running", "completed", None):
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
    # The station the live position is at (or last left): its real time too, when reported.
    here, r = out["stops"][0], real.get(out["stops"][0]["code"]) or {}
    if r.get("arr") or r.get("dep"):
        here["actual"], here["observed"] = r.get("arr") or r.get("dep"), bool(r.get("observed"))
    out["stops"] = covered + out["stops"]


def _mark_passed(out: dict, train, at: str, position: dict) -> None:
    """Stops after `at` that RailRadar says the train is beyond, though nobody saw it there: passed,
    at our estimated time, and no later than RailRadar's report."""
    a, b = train.index_of(at), train.index_of(position["station"])
    by = position.get("updated")
    for st in out["stops"]:
        if a < train.index_of(st["code"]) < b:
            if by:
                due = datetime.fromisoformat(st["scheduled"])
                for k, d in (("likely", "likely"), ("earliest", "low"), ("latest", "high")):
                    st[k] = min(st[k], by)
                    st["delay_min"][d] = round((datetime.fromisoformat(st[k]) - due).total_seconds() / 60)
            st.update(passed=True, actual=None, observed=False)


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
            # Between stations that delay is often just the last one carried forward: restart from
            # the last station the train was really seen leaving, at the time it left.
            seen = last_observed(train, service_start(train, date), position) if position.get("status") != "completed" else None
            if seen:
                at, late = seen.code, seen.late_min
                position = {**position, "observed_station": seen.code, "observed_at": iso(seen.left)}
    start = service_start(train, date, dep)
    pred = predict(train, start, provider, at, late)
    out = to_json(pred, start)
    widen_range(out["stops"])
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
        if position:
            _mark_passed(out, train, at, position)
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


# ---------- stations in the same city, for a change that means going to another station ----------

# Cities whose stations don't share a first word. Codes that don't exist are ignored.
CITY_GROUPS = [
    {"NDLS", "DLI", "NZM", "ANVT", "DEE", "DSA", "DEC", "DSJ", "GZB"},
    {"CSMT", "LTT", "BCT", "MMCT", "DR", "BDTS", "TNA", "KYN", "PNVL"},
    {"HWH", "SDAH", "KOAA", "SRC", "SHM"},
    {"MAS", "MS", "MSB", "TBM", "PER"},
    {"PRYJ", "PCOI", "PRRB", "PRG", "PYGS", "PFM", "SFG", "NYN"},
    {"BSB", "BSBS", "BNRS", "BCY", "DDU"},
    {"PNBE", "RJPB", "PPTA", "DNR", "PNC"},
    {"SC", "HYB", "KCG", "LPI"},
    {"SBC", "YPR", "SMVB", "BNC", "KJM"},
    {"ADI", "SBT", "SBIB", "MAN"},
    {"JP", "GADJ", "DPA"},
    {"BPL", "RKMP"},
    {"LKO", "LJN", "LC", "AMV", "ASH", "BNZ", "GTNR"},
]
NEARBY_KM = 8       # a station this close counts as nearby even with another name
SAME_CITY_KM = 40   # a same-name station further than this isn't in the same city
_NOT_PASSENGER = re.compile(r"\b(cabin|yard|goods|siding|panel|pan|depot|shed|block|lobby|works|limited|marshal|container|crew|blockhut)\b", re.I)
_SKIP_WORDS = {"new", "old", "north", "south", "east", "west", "upper", "lower", "m/s"}


def _city_word(name: str) -> str:
    words = [w for w in re.split(r"[\s,./()-]+", name.lower()) if w]
    for w in words:
        if w not in _SKIP_WORDS:
            return w
    return words[0] if words else ""


@lru_cache(maxsize=1)
def _station_coords() -> dict[str, tuple[float, float]]:
    """Where stations are, from the timetables we have (bundled and fetched)."""
    out = {}
    for n in train_numbers():
        try:
            for p in _train(n).points:
                out.setdefault(p.code, (p.lat, p.lon))
        except (BadRequest, Unavailable):
            continue
    return out


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def nearby_stations(code: str, limit: int = 8) -> list[dict]:
    """Other stations in the same city: where a connecting train might leave from instead.
    km is straight-line distance when we know where both are (else None)."""
    code = (code or "").strip().upper()
    names = {**{c: s["name"] for c, s in _served_stations().items()}, **_all_station_names()}
    if code not in names:
        raise BadRequest(f"Unknown station {code}")
    city, coords = _city_word(names[code]), _station_coords()
    here = coords.get(code)
    group = next((g for g in CITY_GROUPS if code in g), set())
    found = {}
    for c, name in names.items():
        if c == code or c.startswith("XX-") or any(ch.isdigit() for ch in c) or _NOT_PASSENGER.search(name):
            continue
        km = round(_km(here, coords[c]), 1) if here and c in coords else None
        same = c in group or _city_word(name) == city
        if (same and (km is None or km <= SAME_CITY_KM)) or (km is not None and km <= NEARBY_KM):
            found[c] = {"code": c, "name": name, "km": km, "same": same}
    served = _served_stations()
    # Same-city stations first (that's usually what people mean), the busier ones first, then the closest.
    out = sorted(found.values(), key=lambda s: (not s["same"], -served.get(s["code"], {}).get("trains", 0),
                                                s["km"] if s["km"] is not None else 99))
    return [{k: v for k, v in s.items() if k != "same"} for s in out[:limit]]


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

    results, weather_down = [], False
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
        except WEATHER_DOWN:
            # Without the weather there's no fog forecast, but the trains still run: list them
            # with timetable times (from the route planner) rather than failing the search.
            log.warning("weather unavailable for the journey search", exc_info=True)
            results, weather_down = [], True
            break
        by_code = {s["code"]: s for s in out["stops"]}
        a, b = by_code[from_code], by_code[to_code]
        results.append({
            "number": t.number, "name": t.name, "date": origin_date.isoformat(),
            "from": {"code": from_code, "name": a["name"], **_stop_view(a)},
            "to": {"code": to_code, "name": b["name"], **_stop_view(b)},
        })
    results.sort(key=lambda r: r["from"]["likely"])

    others, others_note, connections, hidden = [], None, [], 0
    if _rr is not None:
        try:
            options = _rr.plan(from_code, to_code, travel_date)
        except rr_mod.NotFound:
            options = []
        except rr_mod.Unavailable:
            options, others_note = [], "Couldn't load the full list of trains on this route right now."
        have = {r["number"] for r in results}
        for o in options:
            if o["transfers"] or len(o["legs"]) != 1:
                continue
            leg = o["legs"][0]
            if leg["number"] in have or not leg["from"]["time"] or not leg["to"]["time"]:
                continue
            have.add(leg["number"])
            others.append({
                "number": leg["number"], "name": leg["name"], "date": _origin_date(leg),
                "from": {"code": leg["from"]["code"], "name": leg["from"]["name"], "scheduled": leg["from"]["time"]},
                "to": {"code": leg["to"]["code"], "name": leg["to"]["name"], "scheduled": leg["to"]["time"]},
            })
        others.sort(key=lambda r: r["from"]["scheduled"])
        direct_min = [_minutes(r["from"]["scheduled"], r["to"]["scheduled"]) for r in results + others]
        connections, hidden = _worth_changing(None if weather_down else provider,
                                              [o for o in options if o["transfers"]], min(direct_min, default=None))
    if weather_down:
        others_note = "The fog forecast isn't available right now, so these are timetable times. Try again in a few minutes."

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
            "date": travel_date, "trains": results, "others": others, "others_note": others_note,
            "connections": connections, "connections_hidden": hidden}


def _minutes(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60


def _origin_date(leg: dict) -> str | None:
    """When a leg's train left its origin, if we have its timetable (no request); else None."""
    if leg["number"] not in set(train_numbers()) or not leg["from"]["time"]:
        return None
    t = _train(leg["number"])
    try:
        pt = t.points[t.index_of(leg["from"]["code"])]
    except KeyError:
        return None
    # Timetable minutes count from the origin departure, so stepping back lands on it.
    start = datetime.fromisoformat(leg["from"]["time"]) - timedelta(minutes=pt.sched_dep)
    return start.date().isoformat()


# Changing trains is a hassle and can go wrong, so a connection has to earn its place: it must
# save at least this much time over the fastest way with fewer changes.
CHANGE_SAVES_MIN, CHANGE_SAVES_SHARE, MAX_CONNECTIONS = 120, 0.2, 5


def _worth_changing(provider, options: list[dict], direct_min: float | None) -> tuple[list[dict], int]:
    """Itineraries with changes that are worth it (much faster than going direct, or there's no
    direct train), fewest changes first, each checked for fog at every change."""
    def saves_enough(minutes, than):
        return than is None or than - minutes >= max(CHANGE_SAVES_MIN, CHANGE_SAVES_SHARE * than)

    kept, best = [], {0: direct_min}
    for o in sorted(options, key=lambda o: (len(o["transfers"]), o["minutes"] or 1e9)):
        n = len(o["transfers"])
        fewer = [v for k, v in best.items() if k < n and v is not None]
        if o["minutes"] is None or not saves_enough(o["minutes"], min(fewer, default=None)):
            continue
        if any(o["legs"][0]["from"]["time"] == k["legs"][0]["from"]["time"] and o["legs"][-1]["to"]["time"] == k["legs"][-1]["to"]["time"] for k in kept):
            continue  # same departure and arrival as one we have
        kept.append(o)
        best[n] = min(best.get(n) or 1e9, o["minutes"])
    # ...and stay within reach of the quickest one, so the list stays short.
    quickest = min((o["minutes"] for o in kept), default=0)
    kept = [o for o in kept if o["minutes"] - quickest <= max(CHANGE_SAVES_MIN * 2, 0.3 * quickest)]
    kept = sorted(kept, key=lambda o: (len(o["transfers"]), o["minutes"]))[:MAX_CONNECTIONS]
    hidden = len(options) - len(kept)
    for o in kept:
        for x in o["transfers"]:  # plans cached before walk_to was a plain name
            if isinstance(x.get("walk_to"), dict):
                x["walk_to"] = x["walk_to"].get("name") or x["walk_to"].get("code")
        _fog_check(provider, o)
    kept.sort(key=lambda o: o["legs"][-1]["to"]["time"] or "")
    return kept, hidden


def _fog_check(provider, option: dict) -> None:
    """Fog delay for each leg whose train we have a timetable for (no extra request), and whether
    that delay could make you miss the next train."""
    for leg in option["legs"]:
        leg["fog"] = None
        leg["date"] = origin = _origin_date(leg)
        if not origin or provider is None:
            continue
        try:
            out = run_prediction(provider, leg["number"], origin)
        except (BadRequest, Unavailable, *WEATHER_DOWN):
            continue
        by = {st["code"]: st for st in out["stops"]}
        a, b = by.get(leg["from"]["code"]), by.get(leg["to"]["code"])
        if a and b:
            leg["fog"] = {"from": _stop_view(a), "to": _stop_view(b)}
    for i, x in enumerate(option["transfers"]):
        fog = option["legs"][i].get("fog")
        x["fog"] = None
        if fog and x.get("wait_min") is not None:
            late, worst = fog["to"]["delay_min"]["likely"], fog["to"]["delay_min"]["high"]
            margin = x["wait_min"] - 15  # time to get off, find the platform and board
            x["fog"] = {"incoming_late_min": late, "incoming_worst_min": worst,
                        "status": "missed" if late > margin else "tight" if worst > margin else "ok"}


# ---------- a trip on several trains: will I make the change? ----------

CHANGE_MIN = 15  # to get off, cross to another platform and board
MAX_LEGS = 5


def _parse_legs(text: str) -> list[dict]:
    """"12301.PRYJ.CNB.2026-12-20T02:40~15xxx.CNB.KSJ.2026-12-20T09:10": train, from, to, and when
    it leaves `from` (IST, as in its timetable)."""
    legs = []
    for part in [p for p in (text or "").split("~") if p.strip()]:
        bits = part.strip().split(".")
        if len(bits) != 4:
            raise BadRequest("Each leg is train.FROM.TO.YYYY-MM-DDTHH:MM")
        number, a, b, dep = bits[0], bits[1].upper(), bits[2].upper(), bits[3]
        try:
            dep_t = datetime.fromisoformat(dep)
        except ValueError:
            raise BadRequest(f"Bad departure time {dep!r}")
        legs.append({"number": number, "from": a, "to": b, "dep": dep_t})
    if not legs:
        raise BadRequest("Choose at least one train")
    if len(legs) > MAX_LEGS:
        raise BadRequest(f"At most {MAX_LEGS} trains in one trip")
    return legs  # a next train from another station is checked in trip(), once we know where both are


def _chance(arrive: dict, depart: dict, change: float = CHANGE_MIN, n: int = 4000) -> float:
    """Chance of making a change with a fixed time to change trains. Fog only."""
    return alerts.chance(arrive, depart, (change, change, change), n)


def _next_trains(at: str, to: str, after: datetime, worst: datetime, skip: str, slowest: float = CHANGE_MIN,
                 quickest: float = CHANGE_MIN) -> list[dict]:
    """Direct trains from `at` to `to` you could still catch after arriving at `after` (likely)
    or `worst` (worst case). Uses the route planner (1 request per station pair a day, cached)."""
    if _rr is None:
        return []
    found = []
    for day in sorted({after.date(), (after + timedelta(days=1)).date()}):
        try:
            options = _rr.plan(at, to, day.isoformat())
        except (rr_mod.NotFound, rr_mod.Unavailable):
            continue
        for o in options:
            if o["transfers"] or len(o["legs"]) != 1:
                continue
            leg = o["legs"][0]
            if leg["number"] == skip or not leg["from"]["time"] or not leg["to"]["time"]:
                continue
            dep = datetime.fromisoformat(leg["from"]["time"])
            if dep < after + timedelta(minutes=quickest) or any(f["number"] == leg["number"] for f in found):
                continue
            found.append({"number": leg["number"], "name": leg["name"],
                          "from": {"code": at, "name": leg["from"]["name"], "scheduled": leg["from"]["time"]},
                          "to": {"code": leg["to"]["code"], "name": leg["to"]["name"], "scheduled": leg["to"]["time"]},
                          "safe": dep >= worst + timedelta(minutes=slowest),
                          "leg": f"{leg['number']}.{at}.{leg['to']['code']}.{leg['from']['time']}"})
        if len(found) >= 3:
            break
    found.sort(key=lambda f: f["from"]["scheduled"])
    return found[:3]


def _departure(t, pt, stop: dict) -> dict:
    """Forecast times at a stop are arrivals; you board at departure. A late train leaves after a
    short stop; an on-time one waits for its timetabled departure."""
    view = _stop_view(stop)
    if pt is t.points[0]:
        return view  # the origin's times already are departures
    dwell = pt.sched_dep - pt.sched_arr
    sched_dep = datetime.fromisoformat(view["scheduled"]) + timedelta(minutes=dwell)
    shift = lambda iso: max(sched_dep, datetime.fromisoformat(iso) + timedelta(minutes=min(dwell, 2))).isoformat(timespec="minutes")
    out = {"scheduled": sched_dep.isoformat(timespec="minutes"),
           "likely": shift(view["likely"]), "earliest": shift(view["earliest"]), "latest": shift(view["latest"])}
    late = lambda iso: round((datetime.fromisoformat(iso) - sched_dep).total_seconds() / 60)
    out["delay_min"] = {"likely": late(out["likely"]), "low": late(out["earliest"]), "high": late(out["latest"])}
    return out


def trip(provider, legs_text: str, pace: str = "normal", now: datetime | None = None) -> dict:
    """Forecast every train of a trip (from its live position when it's running) and, at each
    change, the chance of making the next train, with the next ones you could catch instead.
    pace: how quickly you change trains (quick, normal, luggage; see fogeta.alerts)."""
    legs = _parse_legs(legs_text)
    if pace not in alerts.PACE:
        raise BadRequest(f"pace must be one of {', '.join(alerts.PACE)}")
    now = now or datetime.now(IST).replace(tzinfo=None)
    out, points = [], []
    for leg in legs:
        t = get_train(leg["number"])  # may fetch the timetable (1 request, then saved)
        codes = [p.code for p in t.points]
        if leg["from"] not in codes or leg["to"] not in codes or codes.index(leg["from"]) >= codes.index(leg["to"]):
            raise BadRequest(f"{t.number} doesn't run from {leg['from']} to {leg['to']}")
        pt = t.points[t.index_of(leg["from"])]
        points.append((pt, t.points[t.index_of(leg["to"])]))
        origin = (leg["dep"] - timedelta(minutes=pt.sched_dep)).date().isoformat()
        pred = run_prediction(provider, t.number, origin, live=True)
        by = {st["code"]: st for st in pred["stops"]}
        a, b = by.get(leg["from"]), by.get(leg["to"])
        if not a or not b:
            raise BadRequest(f"{t.number} doesn't stop at {leg['from'] if not a else leg['to']}")
        out.append({"number": t.number, "name": t.name, "date": origin,
                    "from": {"code": a["code"], "name": a["name"], "passed": bool(a.get("passed")), **_departure(t, pt, a)},
                    "to": {"code": b["code"], "name": b["name"], "passed": bool(b.get("passed")), **_stop_view(b)},
                    "live": pred.get("live")})
    gaps = []  # km between where one train arrives and the next leaves (0: same station)
    for i, (x, y) in enumerate(zip(legs, legs[1:])):
        a, b = points[i][1], points[i + 1][0]
        km = 0.0 if x["to"] == y["from"] else round(_km((a.lat, a.lon), (b.lat, b.lon)), 1)
        if km > SAME_CITY_KM:
            raise BadRequest(f"Train {y['number']} leaves from {b.name}, {round(km)} km from {a.name} where the "
                             "train before arrives. Pick a station in the same town.")
        gaps.append(km)
    changes = []
    for i, (x, y) in enumerate(zip(out, out[1:])):
        # The arriving train's last GPS report: the older it is, the later it could really be.
        silent = None if x["to"]["passed"] else alerts.silence((x.get("live") or {}).get("updated"), now)
        conf = "arrived" if x["to"]["passed"] else alerts.confidence(silent)
        arrive, depart = alerts.widen(x["to"], silent), y["from"]
        change = alerts.transfer_time(arrive["code"], depart["code"], gaps[i], pace)
        p = alerts.chance(arrive, depart, change)
        late_arrival = datetime.fromisoformat(arrive["likely"])
        changes.append({
            "at": {"code": arrive["code"], "name": arrive["name"]},
            # the next train leaves from another station in town: get there by road
            "leave_from": {"code": depart["code"], "name": depart["name"], "km": gaps[i]} if gaps[i] else None,
            "arrive": _stop_view(arrive), "depart": _stop_view(depart),
            "planned_min": round(_minutes(arrive["scheduled"], depart["scheduled"])),
            "likely_min": round(_minutes(arrive["likely"], depart["likely"])),
            "worst_min": round(_minutes(arrive["latest"], depart["earliest"])),
            "change_min": list(change),
            "chance": round(p, 3),
            "status": "safe" if p >= 0.9 else "tight" if p >= 0.5 else "miss",
            "confidence": conf,
            "silent_min": round(silent) if silent is not None else None,
            "minutes_left": round(_minutes(now.isoformat(timespec="minutes"), depart["likely"])),
            "alternatives": [] if p >= 0.9 else _next_trains(
                depart["code"], legs[i + 1]["to"],
                # you only need another train if you missed this one, so not one that leaves before it
                max(late_arrival, datetime.fromisoformat(depart["scheduled"]) - timedelta(minutes=change[0])),
                datetime.fromisoformat(arrive["latest"]), y["number"], change[2], change[0]),
        })
    return {"legs": out, "changes": changes, "change_min": CHANGE_MIN, "pace": pace, "checked": now.isoformat(timespec="minutes")}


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
