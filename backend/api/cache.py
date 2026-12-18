"""Open-Meteo forecasts cached in DynamoDB.

Each grid cell's 4-day hourly visibility series is stored as one item, so a
popular route costs one batch read instead of several HTTP calls. Items are
treated as fresh for an hour and expire from the table (TTL) after six.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime

import boto3

from fogeta.forecast import OpenMeteoProvider
from fogeta.observed import stations_from_json, stations_to_json

FRESH_S = 3600
TTL_S = 6 * 3600


class DynamoCachedOpenMeteo(OpenMeteoProvider):
    def __init__(self, table_name: str | None = None, **kw):
        super().__init__(**kw)
        name = table_name or os.environ["FORECAST_TABLE"]
        self.table = boto3.resource("dynamodb").Table(name)
        self.ddb = self.table.meta.client
        self.hits = self.misses = 0

    @staticmethod
    def _key(cell):
        return f"{cell[0]:.2f},{cell[1]:.2f}"

    def _fetch(self, cells):
        now = int(time.time())
        missing = list(cells)
        found = {}
        for i in range(0, len(cells), 100):  # BatchGetItem limit
            keys = [{"cell": self._key(c)} for c in cells[i:i + 100]]
            req = {self.table.name: {"Keys": keys}}
            while req:
                resp = self.ddb.batch_get_item(RequestItems=req)
                for item in resp["Responses"].get(self.table.name, []):
                    if now - int(item["fetched_at"]) < FRESH_S:
                        found[item["cell"]] = json.loads(item["series"])
                req = resp.get("UnprocessedKeys") or None
        for c in cells:
            s = found.get(self._key(c))
            if s:
                self.series[c] = (datetime.fromisoformat(s["t0"]), s["vals"])
        missing = [c for c in cells if c not in self.series]
        self.hits += len(cells) - len(missing)
        self.misses += len(missing)
        if not missing:
            return
        super()._fetch(missing)
        with self.table.batch_writer() as w:
            for c in missing:
                t0, vals = self.series[c]
                w.put_item(Item={
                    "cell": self._key(c),
                    "fetched_at": now,
                    "expires_at": now + TTL_S,
                    "series": json.dumps({"t0": t0.isoformat(), "vals": vals}),
                })


class MetarStore:
    """Airport reports kept in the same table (one item), so Lambda cold starts reuse them."""
    KEY = "metar:stations"

    def __init__(self, table_name: str | None = None):
        self.table = boto3.resource("dynamodb").Table(table_name or os.environ["FORECAST_TABLE"])

    def get(self):
        item = self.table.get_item(Key={"cell": self.KEY}).get("Item")
        if not item:
            return None
        return int(item["fetched_at"]), stations_from_json(item["series"])

    def put(self, stations) -> None:
        now = int(time.time())
        self.table.put_item(Item={"cell": self.KEY, "fetched_at": now, "expires_at": now + TTL_S,
                                  "series": stations_to_json(stations)})
