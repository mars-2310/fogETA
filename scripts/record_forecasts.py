"""Save tonight's predictions so they can be checked against what actually happened.

    python scripts/record_forecasts.py                    # every covered train leaving today (IST)
    python scripts/record_forecasts.py --date 2026-12-19 12301 12309

Writes validation/<date>/<train>.json (the full forecast, as the app shows it) and adds one
row per train to validation/log.csv. Next day, look up each train's actual arrival at its
destination on NTES (by hand) and fill in the `actual_arrival` column; `actual_delay_min`
and `error_min` (actual minus likely) can then be worked out in any spreadsheet.
"""
import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from api.service import BadRequest, corrected, run_prediction, today_ist, train_numbers  # noqa: E402
from fogeta.forecast import OpenMeteoProvider  # noqa: E402

COLUMNS = ["recorded_at", "train", "name", "origin_date", "destination", "scheduled_arrival",
           "likely_arrival", "delay_likely_min", "delay_low_min", "delay_high_min",
           "worst_fog_section", "airports_used", "actual_arrival", "notes"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("trains", nargs="*", help="train numbers (default: all covered)")
    ap.add_argument("--date", default=today_ist(), help="date the trains leave their origin (IST)")
    a = ap.parse_args()

    provider = corrected(OpenMeteoProvider())  # waits for airport reports, like the Lambda
    out_dir = ROOT / "validation" / a.date
    out_dir.mkdir(parents=True, exist_ok=True)
    log = ROOT / "validation" / "log.csv"
    new = not log.exists()
    now = datetime.now().isoformat(timespec="minutes")
    with log.open("a", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        if new:
            w.writeheader()
        for n in a.trains or train_numbers():
            try:
                pred = run_prediction(provider, n, a.date)
            except BadRequest as e:  # e.g. the train doesn't run that day
                print(f"{n}  skipped: {e}")
                continue
            (out_dir / f"{n}.json").write_text(json.dumps(pred, indent=1))
            last = pred["stops"][-1]
            worst = max(pred["sections"], key=lambda s: s["added_min"])
            w.writerow({
                "recorded_at": now, "train": n, "name": pred["train"]["name"], "origin_date": a.date,
                "destination": last["code"], "scheduled_arrival": last["scheduled"], "likely_arrival": last["likely"],
                "delay_likely_min": last["delay_min"]["likely"], "delay_low_min": last["delay_min"]["low"],
                "delay_high_min": last["delay_min"]["high"],
                "worst_fog_section": f"{worst['from']}-{worst['to']} +{worst['added_min']} min" if worst["added_min"] >= 5 else "",
                "airports_used": len(pred.get("observations", [])), "actual_arrival": "", "notes": "",
            })
            print(f"{n}  {pred['summary']['headline']}")
    print(f"\nSaved to {out_dir.relative_to(ROOT)}/ and {log.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
