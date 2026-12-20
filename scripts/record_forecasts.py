"""Save tonight's predictions so they can be checked against what actually happened.

    python scripts/record_forecasts.py                    # every covered train leaving today (IST)
    python scripts/record_forecasts.py --date 2026-12-19 12301 12309

Saves each forecast to data/history.db (see history.py). Next day, record_actuals.py adds when
the trains really arrived and scores the forecasts.
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from api.service import IST, BadRequest, corrected, run_prediction, today_ist, train_numbers  # noqa: E402
from fogeta.forecast import OpenMeteoProvider  # noqa: E402
from history import DB, History  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("trains", nargs="*", help="train numbers (default: all covered)")
    ap.add_argument("--date", default=today_ist(), help="date the trains leave their origin (IST)")
    a = ap.parse_args()

    provider = corrected(OpenMeteoProvider())  # waits for airport reports, like the Lambda
    now = datetime.now(IST).strftime("%Y-%m-%dT%H:%M")
    saved = 0
    with History() as history:
        for n in a.trains or train_numbers():
            try:
                pred = run_prediction(provider, n, a.date)
            except BadRequest as e:  # e.g. the train doesn't run that day
                print(f"{n}  skipped: {e}")
                continue
            last = pred["stops"][-1]
            worst = max(pred["sections"], key=lambda s: s["added_min"])
            history.add_forecast({
                "recorded_at": now, "train": n, "name": pred["train"]["name"], "origin_date": a.date,
                "destination": last["code"], "scheduled_arrival": last["scheduled"], "likely_arrival": last["likely"],
                "delay_likely_min": last["delay_min"]["likely"], "delay_low_min": last["delay_min"]["low"],
                "delay_high_min": last["delay_min"]["high"],
                "worst_fog_section": f"{worst['from']}-{worst['to']} +{worst['added_min']} min" if worst["added_min"] >= 5 else "",
                "airports_used": len(pred.get("observations", [])), "notes": "",
            }, pred)
            saved += 1
            print(f"{n}  {pred['summary']['headline']}")
    print(f"\nSaved {saved} forecasts to {DB.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
