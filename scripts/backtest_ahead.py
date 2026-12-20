"""Does looking at trains ahead improve the forecast? Replays finished runs.

    python scripts/backtest_ahead.py

Uses the runs saved by record_actuals.py, so it makes no RailRadar requests. Each time a train
was seen leaving a station, forecast the rest of its run with and without the trains that had
already passed, and compare with when it really got there. The weather is today's copy of the
past forecast, without airport corrections, and is the same for both sides.
"""
import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fogeta.ahead import TrainsAhead, stretches  # noqa: E402
from fogeta.engine import predict, service_start  # noqa: E402
from fogeta.forecast import OpenMeteoProvider  # noqa: E402
from fogeta.timetable import load_train  # noqa: E402

RAW = ROOT / ".cache" / "railradar" / "raw_live"


def load():
    runs = []
    for f in sorted(RAW.glob("*.json")):
        d = json.loads(f.read_text())["data"]
        cut = lambda v: v[:16] if v else None
        seen = [{"code": r["stationCode"], "arr": cut(r.get("actualArrival")), "dep": cut(r.get("actualDeparture")),
                 "observed": True} for r in d["route"] if r.get("provenance") == "observed"]
        runs.append((load_train(d["trainNumber"]), d["startDate"], seen))
    return runs


def main():
    runs, provider = load(), OpenMeteoProvider()
    found = [s for t, _, seen in runs for s in stretches(t, seen)]
    rows = []
    for train, day, seen in runs:
        start = service_start(train, day)
        actual = {s["code"]: datetime.fromisoformat(s["arr"]) for s in seen if s["arr"]}
        at = {p.code: p for p in train.points}
        for s in seen:
            if not s["dep"] or s["code"] not in at:
                continue
            now = datetime.fromisoformat(s["dep"])
            late = (now - start).total_seconds() / 60 - at[s["code"]].sched_dep
            ahead = TrainsAhead(train, found, now)
            alone = predict(train, start, provider, s["code"], late).runs["likely"].stops
            both = predict(train, start, provider, s["code"], late, ahead=ahead).runs["likely"].stops
            for i, (x, y) in enumerate(zip(alone[1:], both[1:])):
                if x.code in actual and actual[x.code] > now:
                    err = [(actual[x.code] - z.predicted).total_seconds() / 60 for z in (x, y)]
                    hours = (actual[x.code] - now).total_seconds() / 3600
                    rows.append((train.number, day, s["code"], x.code, hours, *err, bool(ahead.used)))
    used = [r for r in rows if r[7]]
    print(f"{len(runs)} runs, {len({r[1] for r in rows})} night(s), {len(rows)} forecasts; "
          f"trains ahead had something to say in {len(used)}.")
    if not used:
        return
    print(f"\nAverage error in minutes, where they did:\n{'':16}{'n':>5}{'engine alone':>14}{'with trains ahead':>19}")
    for name, lo, hi in (("under 2 h out", 0, 2), ("2 to 5 h out", 2, 5), ("over 5 h out", 5, 99), ("all", 0, 99)):
        g = [r for r in used if lo <= r[4] < hi]
        if g:
            print(f"{name:16}{len(g):5}{mean(abs(r[5]) for r in g):14.1f}{mean(abs(r[6]) for r in g):19.1f}")
    print("\nBy train:")
    for n in sorted({r[0] for r in used}):
        g = [r for r in used if r[0] == n]
        print(f"  {n}  n={len(g):3}  {mean(abs(r[5]) for r in g):6.1f} -> {mean(abs(r[6]) for r in g):6.1f}")


if __name__ == "__main__":
    main()
