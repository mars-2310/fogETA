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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fogeta.railradar import convert  # noqa: E402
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
