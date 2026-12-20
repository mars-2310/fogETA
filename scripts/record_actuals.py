"""Add actual arrivals to data/history.db from RailRadar, then score the forecasts.

    python scripts/record_actuals.py                    # trains due in over 45 minutes ago
    python scripts/record_actuals.py --max-requests 10  # spend at most 10 requests
    python scripts/record_actuals.py --score-only       # no requests
    python scripts/record_actuals.py --set 12394 2026-12-18 RJPB 2026-12-19T10:40  # by hand, e.g. from NTES

One request per finished run, kept in .cache/railradar/raw_live/ so it's never paid for twice.
Only arrivals RailRadar marks as observed are used; its own estimates would just echo the
timetable. An arrival already recorded is never changed.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from api.service import IST  # noqa: E402
from fogeta.engine import service_start  # noqa: E402
from fogeta.timetable import load_train  # noqa: E402
from fogeta.railradar import NotFound, RailRadar, Unavailable, key_from_env  # noqa: E402
from history import History  # noqa: E402

RAW = ROOT / ".cache" / "railradar" / "raw_live"
GRACE = timedelta(minutes=45)


def observed_arrival(body: dict, destination: str) -> str | None:
    """When the train reached `destination` (IST, to the minute), if someone on board saw it."""
    data = body["data"]
    if data.get("status") != "completed":
        return None
    for r in data.get("route") or []:
        if r["stationCode"] == destination and r.get("provenance") == "observed" and r.get("actualArrival"):
            return r["actualArrival"][:16]
    return None


def fetch(client, number: str, day: str) -> dict:
    """A run's live record; saved once the run has finished."""
    body = client._request(f"/v1/trains/{number}/live", {"date": day})
    if body["data"].get("status") == "completed":
        RAW.mkdir(parents=True, exist_ok=True)
        (RAW / f"{number}_{day}.json").write_text(json.dumps(body))
    return body


def fill(rows: list[dict], client, max_requests: int, now: datetime) -> int:
    """Fill in missing actual_arrival values. Returns the number of requests made."""
    used, bodies = 0, {}
    for r in rows:
        if r["actual_arrival"] or datetime.fromisoformat(r["scheduled_arrival"]) + GRACE > now:
            continue
        run = (r["train"], r["origin_date"])
        if run not in bodies:
            saved = RAW / f"{run[0]}_{run[1]}.json"
            if saved.exists():
                bodies[run] = json.loads(saved.read_text())
            elif used >= max_requests or client is None:
                continue
            else:
                used += 1
                try:
                    bodies[run] = fetch(client, *run)
                except NotFound:
                    bodies[run] = None
                except Unavailable as e:
                    print(f"Stopped: {e}")
                    break
        body = bodies[run]
        arrived = observed_arrival(body, r["destination"]) if body else None
        if arrived:
            r["actual_arrival"] = arrived
        else:
            why = f"status {body['data'].get('status')}, no observed arrival" if body else "RailRadar has no such run"
            print(f"{run[0]} {run[1]}: {why}")
    return used


def current_schedule(r: dict) -> bool:
    """False for forecasts made from the 2016 timetables: their arrival time and sometimes their
    last station are out of date, so "minutes late" would mean something else."""
    t = load_train(r["train"])
    last = t.points[-1]
    due = service_start(t, r["origin_date"]) + timedelta(minutes=last.sched_arr)
    return r["destination"] == last.code and r["scheduled_arrival"] == due.isoformat(timespec="minutes")


def scored(rows: list[dict]) -> list[dict]:
    """The last forecast for each run made before the train arrived, on the current timetable."""
    last = {}
    for r in rows:
        if r["actual_arrival"] and r["recorded_at"] < r["actual_arrival"] and current_schedule(r):
            last[r["train"], r["origin_date"]] = r
    return list(last.values())


def report(rows: list[dict]) -> None:
    runs = scored(rows)
    if not runs:
        print("No forecasts to score yet.")
        return
    errors, naive, inside = [], [], 0
    print(f"\n{'train':6} {'date':11} {'forecast':>8} {'actual':>7} {'error':>6}  (minutes late)")
    for r in sorted(runs, key=lambda r: (r["origin_date"], r["train"])):
        actual = round((datetime.fromisoformat(r["actual_arrival"])
                        - datetime.fromisoformat(r["scheduled_arrival"])).total_seconds() / 60)
        likely, low, high = (int(r[f"delay_{k}_min"]) for k in ("likely", "low", "high"))
        errors.append(abs(actual - likely))
        naive.append(abs(actual))
        inside += low <= actual <= high
        print(f"{r['train']:6} {r['origin_date']:11} {likely:8} {actual:7} {actual - likely:+6}")
    print(f"\n{len(runs)} runs on {len({r['origin_date'] for r in runs})} night(s). Average error: FogETA "
          f"{mean(errors):.1f} min, always-on-time {mean(naive):.1f} min. Inside our range: {inside}/{len(runs)}.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-requests", type=int, default=20)
    ap.add_argument("--score-only", action="store_true")
    ap.add_argument("--set", nargs=4, metavar=("TRAIN", "DATE", "STATION", "ARRIVED"),
                    help="record an arrival by hand; DATE is when it left its origin")
    a = ap.parse_args()
    with History() as history:
        if a.set:
            train, day, station, arrived = a.set
            try:
                datetime.strptime(day, "%Y-%m-%d")
                arrived = datetime.strptime(arrived, "%Y-%m-%dT%H:%M").strftime("%Y-%m-%dT%H:%M")
            except ValueError:
                sys.exit("DATE must be YYYY-MM-DD and ARRIVED must be YYYY-MM-DDTHH:MM")
            new = history.add_arrival(train, day, station.upper(), arrived)
            print("Saved." if new else "Already recorded; left as it was.")
            return
        rows = history.forecasts()
        if not a.score_only:
            key = key_from_env(ROOT)
            if not key:
                sys.exit("No RAILRADAR_API_KEY in .env")
            used = fill(rows, RailRadar(key, None), a.max_requests, datetime.now(IST).replace(tzinfo=None))
            for r in rows:
                if r["actual_arrival"]:
                    history.add_arrival(r["train"], r["origin_date"], r["destination"], r["actual_arrival"])
            print(f"{used} RailRadar requests used.")
        report(rows)


if __name__ == "__main__":
    main()
