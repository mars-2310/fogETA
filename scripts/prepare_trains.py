"""LEGACY: the route files now come from scripts/fetch_timetables.py (RailRadar, current).
Kept for adding a train without an API key, from 2016 data.

Extract trains from the DataMeet Indian Railways dataset into compact route files.

Usage:
    git clone --depth 1 https://github.com/datameet/railways.git /tmp/datameet
    python scripts/prepare_trains.py /tmp/datameet 12301 12302 12397 ...

Writes data/trains/<number>.json: every station the train passes (not only its
stops) with coordinates and scheduled minutes after the origin departure.
Note: the DataMeet timetable dates from 2016. Check current timings for any train
you demo and pass --dep to the CLI if the origin departure time has moved.
"""
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "backend" / "data" / "trains"


def hhmm_to_min(s):
    if not s or s == "None":
        return None
    h, m, *_ = s.split(":")
    return int(h) * 60 + int(m)


def main(datameet_dir, numbers):
    d = Path(datameet_dir)
    schedules = json.loads((d / "schedules.json").read_text())
    stations = {f["properties"]["code"]: f for f in json.loads((d / "stations.json").read_text())["features"]}
    trains = {f["properties"]["number"]: f["properties"] for f in json.loads((d / "trains.json").read_text())["features"]}
    OUT.mkdir(parents=True, exist_ok=True)

    for num in numbers:
        rows = sorted((r for r in schedules if r["train_number"] == num), key=lambda r: r["id"])
        if not rows:
            print(f"{num}: not in dataset, skipped")
            continue
        pts, last_abs = [], None
        for r in rows:
            arr, dep = hhmm_to_min(r["arrival"]), hhmm_to_min(r["departure"])
            arr = dep if arr is None else arr
            dep = arr if dep is None else dep
            if arr is None:  # no times at all for this row
                continue
            # The dataset's day field is unreliable, so work from clock times alone:
            # each time is the first occurrence at or after the previous one.
            prev = last_abs if last_abs is not None else arr
            a = (prev // 1440) * 1440 + arr
            if a < prev:
                # A small step backwards is a typo in the source, not a new day.
                a = prev if prev - a < 360 else a + 1440
            b = (a // 1440) * 1440 + dep
            if b < a:
                b = a if a - b < 360 else b + 1440
            last_abs = b
            g = stations.get(r["station_code"], {}).get("geometry")
            lon, lat = (g["coordinates"] if g else (None, None))
            pts.append({"code": r["station_code"], "name": r["station_name"].title(),
                        "lat": lat, "lon": lon, "arr": a, "dep": b})

        # Fill missing coordinates by interpolating in time between known neighbours.
        known = [i for i, p in enumerate(pts) if p["lat"] is not None]
        if not known:
            print(f"{num}: no station coordinates, skipped")
            continue
        for i, p in enumerate(pts):
            if p["lat"] is not None:
                continue
            lo = max((k for k in known if k < i), default=None)
            hi = min((k for k in known if k > i), default=None)
            if lo is None or hi is None:
                src = pts[hi if lo is None else lo]
                p["lat"], p["lon"] = src["lat"], src["lon"]
            else:
                span = pts[hi]["arr"] - pts[lo]["dep"] or 1
                f = (p["arr"] - pts[lo]["dep"]) / span
                p["lat"] = pts[lo]["lat"] + f * (pts[hi]["lat"] - pts[lo]["lat"])
                p["lon"] = pts[lo]["lon"] + f * (pts[hi]["lon"] - pts[lo]["lon"])
                p["interpolated"] = True

        t0 = pts[0]["dep"]
        for p in pts:
            p["arr"] -= t0
            p["dep"] -= t0
        h, m = divmod(t0 % 1440, 60)
        name = trains.get(num, {}).get("name", rows[0]["train_name"])
        (OUT / f"{num}.json").write_text(json.dumps(
            {"number": num, "name": name, "origin_dep": f"{h:02d}:{m:02d}", "points": pts}))
        print(f"{num}: {name}, {len(pts)} points, "
              f"{sum(1 for p in pts if p.get('interpolated'))} with interpolated coordinates")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
