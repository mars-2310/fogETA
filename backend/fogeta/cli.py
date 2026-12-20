"""Command line: predict fog delays for a train.

  python -m fogeta.cli 12301 --date 2026-12-18
  python -m fogeta.cli 12301 --date 2026-12-18 --at CNB --late 95     # live update
  python -m fogeta.cli 12301 --date 2026-12-18 --scenario-fog          # offline test night
  python -m fogeta.cli 12301 --date 2026-12-18 --json                  # for the API/frontend
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta

from .engine import predict, service_start
from .forecast import FogNightScenario, OpenMeteoProvider
from .observed import ObservedCorrection, shared_stations
from .timetable import load_train


def fmt_delay(m: float) -> str:
    m = round(m)
    if abs(m) < 5:
        return "on time"
    sign = "-" if m < 0 else ""
    h, mm = divmod(abs(m), 60)
    return f"{sign}{h}h{mm:02d}m late" if h else f"{sign}{mm}m late"


def fmt_t(t: datetime, ref: datetime) -> str:
    days = (t.date() - ref.date()).days
    return t.strftime("%H:%M") + (f" +{days}d" if days else "")


def iso(t: datetime | None) -> str | None:
    if t is None:
        return None
    return (t + timedelta(seconds=30)).replace(second=0, microsecond=0).isoformat(timespec="minutes")


def to_json(pred, start):
    lk = pred.runs["likely"]
    pts = pred.train.points
    at = {p.code: p for p in pts}
    i0 = next(i for i, p in enumerate(pts) if p.code == lk.stops[0].code)
    return {
        "train": {"number": pred.train.number, "name": pred.train.name},
        "service_start": iso(start),
        # The track from the first stop shown, for drawing the route: [lat, lon, km from that stop]
        "path": [[round(p.lat, 3), round(p.lon, 3), round(p.km - pts[i0].km, 1)] for p in pts[i0:]],
        "stops": [{
            "code": s.code, "name": s.name,
            "lat": round(at[s.code].lat, 3), "lon": round(at[s.code].lon, 3), "km": round(at[s.code].km - pts[i0].km, 1),
            "scheduled": iso(s.scheduled),
            "likely": iso(s.predicted),
            "earliest": iso(o.predicted),
            "latest": iso(p.predicted),
            "delay_min": {"likely": round(s.delay_min), "low": round(o.delay_min), "high": round(p.delay_min)},
        } for s, _, o, p in pred.stop_table()],
        "sections": [{
            "from": x.from_code, "to": x.to_code, "added_min": round(x.added_min), "ahead_min": round(x.ahead_min),
            "fog_km": round(x.fog_km), "worst_visibility_m": None if x.worst_vis_m == float("inf") else round(x.worst_vis_m),
            "fog_start": iso(x.fog_start),
            "fog_end": iso(x.fog_end),
        } for x in lk.sections],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fog delay forecast for an Indian Railways train")
    ap.add_argument("train")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="date the train leaves its origin (IST)")
    ap.add_argument("--dep", help="override origin departure HH:MM if the timetable has changed")
    ap.add_argument("--at", help="live mode: station code the train is at now")
    ap.add_argument("--late", type=float, default=0, help="minutes late at --at (or late start from origin)")
    ap.add_argument("--scenario-fog", action="store_true", help="use the built-in test fog night instead of the live forecast")
    ap.add_argument("--no-obs", action="store_true", help="plain forecast, without correcting it with live airport reports")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    train = load_train(a.train)
    start = service_start(train, a.date, a.dep)
    if not train.runs_on(start):
        print(f"Warning: {train.number} doesn't leave its origin on {start:%A}s (runs {', '.join(train.run_days)}).")
    if a.scenario_fog:
        provider = FogNightScenario()
    elif a.no_obs:
        provider = OpenMeteoProvider()
    else:
        provider = ObservedCorrection(OpenMeteoProvider(), shared_stations())
    pred = predict(train, start, provider, a.at, a.late)

    if a.json:
        print(json.dumps(to_json(pred, start), indent=2))
        return

    src = ("TEST FOG NIGHT (not a forecast)" if a.scenario_fog else
           "Open-Meteo forecast" if a.no_obs else "Open-Meteo forecast + live airport reports")
    print(f"\n{train.number} {train.name}  |  leaves {start:%d %b %H:%M}  |  {src}")
    if a.at:
        print(f"Live update: at {a.at.upper()}, {fmt_delay(a.late)}")
    print(f"\n{'Station':<22}{'Sched':>10}{'Likely':>10}   {'Range':<17}{'Delay (likely)':>16}")
    for s, _, o, p in pred.stop_table():
        rng = f"{fmt_t(o.predicted, start)}-{fmt_t(p.predicted, start)}"
        print(f"{s.name[:21]:<22}{fmt_t(s.scheduled, start):>10}{fmt_t(s.predicted, start):>10}   "
              f"{rng:<17}{fmt_delay(s.delay_min):>16}")

    fogged = sorted((x for x in pred.runs["likely"].sections if x.added_min >= 5), key=lambda x: -x.added_min)
    if fogged:
        print("\nWhere the delay builds (likely case):")
        for x in fogged:
            print(f"  {x.from_code:>5} -> {x.to_code:<5} +{round(x.added_min):>3} min   "
                  f"{round(x.fog_km):>4} km in fog, {x.fog_start:%H:%M}-{x.fog_end:%H:%M}, "
                  f"visibility down to {round(x.worst_vis_m)} m")
    else:
        print("\nNo fog slowdowns expected on this run.")
    if hasattr(provider, "used"):
        seen = provider.used(since=datetime.now() - timedelta(hours=3))
        if seen:
            print("\nLive airport reports used (lowest visibility first):")
            for o in seen[:6]:
                print(f"  {o['name'][:24]:<24} {o['visibility_m']:>6} m at {o['time'][11:]}   (forecast said {o['forecast_m']} m)")
    print()


if __name__ == "__main__":
    main()
