"""Fetch current timetables from the RailRadar API into backend/data/trains/.

    python scripts/fetch_timetables.py                # every covered train, cached responses reused
    python scripts/fetch_timetables.py --refresh      # fetch again (1 request per train)
    python scripts/fetch_timetables.py 12301 12302    # just these

Needs RAILRADAR_API_KEY in the environment or in .env at the project root (never commit it).
The free plan allows 500 requests a month and 30 a minute; a full refresh of 20 trains costs 20.
Raw responses are kept in .cache/railradar/ (git-ignored) so converting again is free.

Each route file lists every station the train passes (not only its stops) with coordinates,
scheduled minutes after the origin departure, real track distance (km) and whether it halts.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend" / "data" / "trains"
CACHE = ROOT / ".cache" / "railradar"
API = "https://api.railradar.in/v1/trains/{}"


def api_key() -> str:
    key = os.environ.get("RAILRADAR_API_KEY")
    env = ROOT / ".env"
    if not key and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("RAILRADAR_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        sys.exit("Set RAILRADAR_API_KEY (environment or .env)")
    return key


def fetch(number: str, key: str) -> dict:
    req = urllib.request.Request(API.format(number), headers={
        "Authorization": f"Bearer {key}", "User-Agent": "FogETA/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            left = r.headers.get("X-RateLimit-Remaining-Month")
            body = json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"{number}: RailRadar answered {e.code}: {e.read()[:300]!r}")
    print(f"  fetched {number} ({left} requests left this month)")
    return body


def minutes(hhmm: str | None, day: int | None) -> int | None:
    if not hhmm or not day:
        return None
    h, m = map(int, hhmm.split(":")[:2])
    return (day - 1) * 1440 + h * 60 + m


def convert(raw: dict) -> tuple[dict, list[str]]:
    train, route = raw["data"]["train"], raw["data"]["route"]
    warnings = []
    first = route[0]
    t0 = minutes(first["departure"], first["departureDay"])
    points, last_t = [], 0
    for i, r in enumerate(route):
        st = r["station"]
        if st.get("lat") is None or st.get("lng") is None:
            warnings.append(f"{st['code']} has no coordinates; skipped")
            continue
        arr = minutes(r.get("arrival"), r.get("arrivalDay"))
        dep = minutes(r.get("departure"), r.get("departureDay"))
        arr = dep if arr is None else arr
        dep = arr if dep is None else dep
        if arr is None:
            warnings.append(f"{st['code']} has no times; skipped")
            continue
        arr, dep = arr - t0, dep - t0
        if arr < last_t:
            warnings.append(f"{st['code']} time goes backwards ({arr} < {last_t} min); clamped")
            arr = last_t
        dep = max(dep, arr)
        last_t = dep
        points.append({
            "code": st["code"], "name": st["name"], "lat": st["lat"], "lon": st["lng"],
            "arr": arr, "dep": dep, "km": r.get("distance"),
            "halt": bool(r.get("isHalt")) or i == 0 or i == len(route) - 1,
        })
    return {
        "number": train["number"], "name": train["name"], "origin_dep": first["departure"],
        "run_days": train.get("runDays") or [],
        "source": f"RailRadar API, fetched {date.today().isoformat()}",
        "points": points,
    }, warnings


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("trains", nargs="*")
    ap.add_argument("--refresh", action="store_true", help="fetch again even if a cached response exists")
    a = ap.parse_args()
    numbers = a.trains or sorted(p.stem for p in OUT.glob("*.json"))
    CACHE.mkdir(parents=True, exist_ok=True)
    key = None
    for n in numbers:
        cached = CACHE / f"{n}.json"
        if a.refresh or not cached.exists():
            key = key or api_key()
            cached.write_text(json.dumps(fetch(n, key)))
            time.sleep(2.1)  # stay under 30 requests a minute
        data, warnings = convert(json.loads(cached.read_text()))
        (OUT / f"{n}.json").write_text(json.dumps(data, indent=1))
        halts = [p for p in data["points"] if p["halt"]]
        print(f"{n} {data['name']}: leaves {data['origin_dep']}, {len(halts)} stops, {len(data['points'])} points, "
              f"{data['points'][-1]['km']} km, runs {','.join(data['run_days']) or '?'}")
        for w in warnings:
            print(f"    warning: {w}")


if __name__ == "__main__":
    main()
