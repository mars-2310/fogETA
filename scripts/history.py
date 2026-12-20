"""Forecast history: what we predicted for each run, and when the train really arrived.

One SQLite file, data/history.db (git-ignored: it holds arrivals from RailRadar, which its terms
don't let us redistribute). Built to stay small as nights add up:
- an arrival is stored once per run and station, however many forecasts were made for it
- the full forecast is stored as compressed JSON, and only read when asked for
"""
from __future__ import annotations

import json
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "data" / "history.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS forecast (
    train TEXT NOT NULL,
    origin_date TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    name TEXT NOT NULL,
    destination TEXT NOT NULL,
    scheduled_arrival TEXT NOT NULL,
    likely_arrival TEXT NOT NULL,
    delay_likely_min INTEGER NOT NULL,
    delay_low_min INTEGER NOT NULL,
    delay_high_min INTEGER NOT NULL,
    worst_fog_section TEXT NOT NULL DEFAULT '',
    airports_used INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    detail BLOB,
    UNIQUE (origin_date, train, recorded_at)
);
CREATE TABLE IF NOT EXISTS arrival (
    train TEXT NOT NULL,
    origin_date TEXT NOT NULL,
    station TEXT NOT NULL,
    arrived TEXT NOT NULL,
    PRIMARY KEY (origin_date, train, station)
) WITHOUT ROWID;
"""
FIELDS = ("train", "origin_date", "recorded_at", "name", "destination", "scheduled_arrival", "likely_arrival",
          "delay_likely_min", "delay_low_min", "delay_high_min", "worst_fog_section", "airports_used", "notes")


class History:
    def __init__(self, path: Path = DB):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.db.close()

    def add_forecast(self, row: dict, detail: dict | None = None) -> None:
        """Save one forecast. The same run forecast again in the same minute replaces it."""
        blob = zlib.compress(json.dumps(detail, separators=(",", ":")).encode(), 9) if detail else None
        with self.db:
            self.db.execute(f"INSERT OR REPLACE INTO forecast ({', '.join(FIELDS)}, detail) "
                            f"VALUES ({', '.join('?' * (len(FIELDS) + 1))})", [row[f] for f in FIELDS] + [blob])

    def add_arrival(self, train: str, origin_date: str, station: str, arrived: str) -> bool:
        """Save when a train really arrived. One already recorded is never changed."""
        with self.db:
            return self.db.execute("INSERT OR IGNORE INTO arrival VALUES (?, ?, ?, ?)",
                                   (train, origin_date, station, arrived)).rowcount == 1

    def forecasts(self) -> list[dict]:
        """Every forecast, oldest first, with actual_arrival (None if not known)."""
        return [dict(r) for r in self.db.execute(
            f"SELECT {', '.join('f.' + f for f in FIELDS)}, a.arrived AS actual_arrival FROM forecast f "
            "LEFT JOIN arrival a ON a.origin_date = f.origin_date AND a.train = f.train AND a.station = f.destination "
            "ORDER BY f.recorded_at, f.train")]

    def detail(self, train: str, origin_date: str, recorded_at: str) -> dict | None:
        """The full forecast, as the app showed it."""
        with closing(self.db.execute("SELECT detail FROM forecast WHERE origin_date = ? AND train = ? AND recorded_at = ?",
                                     (origin_date, train, recorded_at))) as c:
            r = c.fetchone()
        return json.loads(zlib.decompress(r["detail"])) if r and r["detail"] else None
