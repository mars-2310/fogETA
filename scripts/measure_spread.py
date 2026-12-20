"""Measure how far off forecasts are, by hours since the train was last seen.

    python scripts/measure_spread.py

Replays the finished runs saved by record_actuals.py (no RailRadar requests), restarting the
forecast at every station a train was seen leaving. Copy the table it prints into MEASURED in
backend/fogeta/spread.py. It also checks the method on trains left out of the table.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fogeta.engine import predict, service_start  # noqa: E402
from fogeta.forecast import OpenMeteoProvider  # noqa: E402
from fogeta.spread import usual_error  # noqa: E402
from fogeta.timetable import load_train  # noqa: E402

RAW = ROOT / ".cache" / "railradar" / "raw_live"
BUCKETS = ((0, .5, .25), (.5, 1, .75), (1, 2, 1.5), (2, 3, 2.5), (3, 5, 4.0), (5, 8, 6.5), (8, 12, 10.0), (12, 99, 20.0))


def load():
    runs = []
    for f in sorted(RAW.glob("*.json")):
        d = json.loads(f.read_text())["data"]
        cut = lambda v: v[:16] if v else None
        seen = [{"code": r["stationCode"], "arr": cut(r.get("actualArrival")), "dep": cut(r.get("actualDeparture")),
                 "observed": True} for r in d["route"] if r.get("provenance") == "observed"]
        runs.append((load_train(d["trainNumber"]), d["startDate"], seen))
    return runs


def replay() -> list[tuple[str, str, float, float]]:
    """(train, date, hours ahead, actual minus forecast arrival in minutes)"""
    provider, rows = OpenMeteoProvider(), []
    for train, day, seen in load():
        start = service_start(train, day)
        at = {p.code: p for p in train.points}
        actual = {s["code"]: datetime.fromisoformat(s["arr"]) for s in seen if s["arr"]}
        for s in seen:
            if not s["dep"] or s["code"] not in at:
                continue
            left = datetime.fromisoformat(s["dep"])
            late = (left - start).total_seconds() / 60 - at[s["code"]].sched_dep
            for x in predict(train, start, provider, s["code"], late).runs["likely"].stops[1:]:
                if x.code in actual and actual[x.code] > left:
                    rows.append((train.number, day, (x.predicted - left).total_seconds() / 3600,
                                 (actual[x.code] - x.predicted).total_seconds() / 60))
    return rows


def quantile(values, f):
    v = sorted(values)
    i = f * (len(v) - 1)
    a = int(i)
    return v[a] + (v[min(a + 1, len(v) - 1)] - v[a]) * (i - a)


def table(rows) -> tuple:
    """10th/90th percentile per bucket, never narrower further ahead."""
    out, lo, hi = [(0.0, 0, 0)], 0, 0
    for a, b, mid in BUCKETS:
        e = [r[3] for r in rows if a <= r[2] < b]
        if len(e) >= 10:
            lo, hi = min(lo, round(quantile(e, .1))), max(hi, round(quantile(e, .9)))
            out.append((mid, lo, hi))
    return tuple(out)


def report(rows) -> None:
    print(f"{len(rows)} forecasts, {len({r[:2] for r in rows})} runs, {len({r[1] for r in rows})} night(s)\n")
    print("MEASURED =", table(rows))
    print("\nEach train tested on a table made without it (aim: 80% inside):")
    held = {n: table([r for r in rows if r[0] != n]) for n in {r[0] for r in rows}}
    for a, b, _ in BUCKETS:
        g = [r for r in rows if a <= r[2] < b]
        ok = sum((e := usual_error(r[2], held[r[0]]))[0] <= r[3] <= e[1] for r in g)
        if g:
            print(f"  {a:>4} to {b:<3} h: {ok / len(g):4.0%} of {len(g)}")


if __name__ == "__main__":
    report(replay())
