"""Shared logic for the HTTP API and the agent tools."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fogeta.cli import fmt_delay, to_json
from fogeta.engine import predict, service_start
from fogeta.observed import ObservedCorrection, shared_stations
from fogeta.timetable import DATA_DIR, load_train

IST = timezone(timedelta(hours=5, minutes=30))


class BadRequest(ValueError):
    pass


def corrected(provider, store=None, wait: bool = True) -> ObservedCorrection:
    """The forecast, corrected with live airport visibility reports."""
    return ObservedCorrection(provider, shared_stations(store, wait))


def today_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


@lru_cache(maxsize=None)
def _train(number: str):
    return load_train(number)


def train_numbers() -> list[str]:
    return sorted(p.stem for p in DATA_DIR.glob("*.json"))


def list_trains(query: str = "") -> list[dict]:
    q = query.strip().lower()
    out = []
    for n in train_numbers():
        t = _train(n)
        stops = t.stops()
        hay = " ".join([t.number, t.name] + [f"{s.code} {s.name}" for s in stops]).lower()
        if q and q not in hay:
            continue
        out.append({
            "number": t.number, "name": t.name,
            "from": {"code": stops[0].code, "name": stops[0].name},
            "to": {"code": stops[-1].code, "name": stops[-1].name},
            "departs": t.origin_dep_hhmm,
            "duration_min": round(stops[-1].sched_arr),
            "stops": [{"code": s.code, "name": s.name} for s in stops],
            "run_days": list(t.run_days),
        })
    return out


def get_train(number: str):
    number = str(number).strip()
    if not re.fullmatch(r"\d{5}", number) or number not in train_numbers():
        raise BadRequest(f"Train {number} isn't covered yet. Covered: {', '.join(train_numbers())}")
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


def run_prediction(provider, train_number, date=None, at=None, late=0.0, dep=None) -> dict:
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
    out["inputs"] = {"date": date, "at": at, "late": late, "dep": dep or train.origin_dep_hhmm}
    out["timetable_source"] = train.source
    return out


def list_stations(query: str = "") -> list[dict]:
    """Stations where at least one covered train stops, most-served first."""
    q = query.strip().lower()
    seen: dict[str, dict] = {}
    for n in train_numbers():
        for s in _train(n).stops():
            st = seen.setdefault(s.code, {"code": s.code, "name": s.name, "trains": 0})
            st["trains"] += 1
    out = [s for s in seen.values() if not q or q in s["code"].lower() or q in s["name"].lower()]
    return sorted(out, key=lambda s: (-s["trains"], s["name"]))


def _stop_view(s: dict) -> dict:
    return {k: s[k] for k in ("scheduled", "likely", "earliest", "latest", "delay_min")}


def journey(provider, from_code: str, to_code: str, travel_date: str | None = None) -> dict:
    """Every covered train that stops at from_code and later at to_code, departing
    from_code on travel_date (IST), with fog-adjusted departure and arrival."""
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
            continue  # run outside the forecast window
        by_code = {s["code"]: s for s in out["stops"]}
        a, b = by_code[from_code], by_code[to_code]
        results.append({
            "number": t.number, "name": t.name, "date": origin_date.isoformat(),
            "from": {"code": from_code, "name": a["name"], **_stop_view(a)},
            "to": {"code": to_code, "name": b["name"], **_stop_view(b)},
        })
    results.sort(key=lambda r: r["from"]["likely"])
    names = {s["code"]: s["name"] for s in list_stations()}
    if from_code not in names or to_code not in names:
        missing = from_code if from_code not in names else to_code
        raise BadRequest(f"No covered train stops at {missing}")
    return {"from": {"code": from_code, "name": names[from_code]},
            "to": {"code": to_code, "name": names[to_code]},
            "date": travel_date, "trains": results}
