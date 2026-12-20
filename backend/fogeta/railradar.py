"""Every Indian Railways train, on demand, from the RailRadar API (railradar.in/docs).

The free plan allows 500 requests a month, so nothing is fetched twice if it can be helped:
- the list of all trains (number, name, ends): 1 request, kept for a week
- the list of all stations (code, name): 1 request, kept for a week
- a train's full schedule: 1 request the first time anyone opens that train, kept for 30 days
- trains between two stations on a date: 1 request per search, kept for a day
- where a running train is now: 1 request per train, kept for 10 minutes
- ways to get from one station to another on a date (direct and with changes): 1 request, kept a day

Everything goes through a `store` (files locally, DynamoDB on AWS), so every server instance
shares what any of them fetched. RailRadar's terms allow showing its data in our own app but
not redistributing it in bulk, so fetched data stays in that store, never in the repo.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlencode

log = logging.getLogger(__name__)

API = "https://api.railradar.in"
DAY = 86400
TTL = {"directory": 7 * DAY, "stations": 7 * DAY, "train": 30 * DAY, "between": DAY, "plan": DAY, "live": 600}


class NotFound(LookupError):
    """RailRadar doesn't know this train or station."""


class Unavailable(RuntimeError):
    """RailRadar can't be reached, or this month's free requests are used up."""


# ---------- stores ----------

class LocalStore:
    """Gzipped JSON files under .cache/railradar/store (git-ignored)."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / (key.replace(":", "__").replace("/", "_") + ".json.gz")

    def get(self, key: str):
        p = self._path(key)
        if not p.exists():
            return None
        item = json.loads(gzip.decompress(p.read_bytes()))
        return item["fetched_at"], item["data"]

    def put(self, key: str, data) -> None:
        self._path(key).write_bytes(gzip.compress(json.dumps({"fetched_at": time.time(), "data": data}).encode()))

    def saved_trains(self) -> list[str]:
        return sorted(p.name.split("__")[1].split(".")[0] for p in self.root.glob("train__*.json.gz"))


# ---------- converting a schedule into a route file ----------

def _minutes(hhmm: str | None, day: int | None) -> int | None:
    if not hhmm or not day:
        return None
    h, m = map(int, hhmm.split(":")[:2])
    return (day - 1) * 1440 + h * 60 + m


def convert(raw: dict) -> tuple[dict, list[str]]:
    """RailRadar /v1/trains/{number} response -> FogETA route data (see timetable.train_from_data)."""
    train, route = raw["data"]["train"], raw["data"]["route"]
    warnings = []
    first = route[0]
    t0 = _minutes(first["departure"], first["departureDay"])
    points, last_t = [], 0
    for i, r in enumerate(route):
        st = r["station"]
        if st.get("lat") is None or st.get("lng") is None:
            warnings.append(f"{st['code']} has no coordinates; skipped")
            continue
        arr = _minutes(r.get("arrival"), r.get("arrivalDay"))
        dep = _minutes(r.get("departure"), r.get("departureDay"))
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


# ---------- client ----------

class RailRadar:
    def __init__(self, key: str, store, timeout: float = 20.0):
        self.key, self.store, self.timeout = key, store, timeout
        self._mem: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self.requests_left: int | None = None  # this month, as of the last request

    def _request(self, path: str, params: dict | None = None, body: dict | None = None):
        url = f"{API}{path}" + (f"?{urlencode(params)}" if params else "")
        headers = {"Authorization": f"Bearer {self.key}", "User-Agent": "FogETA/1.0"}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                left = r.headers.get("X-RateLimit-Remaining-Month")
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (404, 422):
                raise NotFound(path) from e
            if e.code == 400:
                raise NotFound(path) from e
            raise Unavailable(f"RailRadar answered {e.code}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise Unavailable(f"RailRadar unreachable: {e}") from e
        if left and left.isdigit():
            self.requests_left = int(left)
        log.info(json.dumps({"railradar": path, "requests_left_this_month": left}))
        if not body.get("success", True):
            raise NotFound(path)
        return body

    def _cached(self, key: str, kind: str, fetch, ttl: float | None = None):
        """Memory, then the shared store, then RailRadar. A stale copy beats no copy if RailRadar fails."""
        now, ttl = time.time(), TTL[kind] if ttl is None else ttl
        with self._lock:
            hit = self._mem.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        stored = None
        try:
            stored = self.store.get(key)
        except Exception:  # noqa: BLE001
            log.warning("store read failed for %s", key, exc_info=True)
        if stored and now - stored[0] < ttl:
            with self._lock:
                self._mem[key] = stored
            return stored[1]
        try:
            data = fetch()
        except Unavailable:
            if stored:
                log.warning("RailRadar unavailable; serving stale %s", key)
                return stored[1]
            raise
        try:
            self.store.put(key, data)
        except Exception:  # noqa: BLE001
            log.warning("store write failed for %s", key, exc_info=True)
        with self._lock:
            self._mem[key] = (now, data)
        return data

    def directory(self) -> list[list[str]]:
        """Every active train: [number, name, from_code, to_code]."""
        def fetch():
            text = self._request("/v1/lookup/trains/compressed")["data"]
            rows = [line.split("|") for line in text.splitlines() if line.strip()]
            return [r[:4] + [""] * (4 - len(r[:4])) for r in rows]
        return self._cached("directory", "directory", fetch)

    def stations(self) -> dict[str, str]:
        """Every station: {code: name}."""
        return self._cached("stations", "stations", lambda: self._request("/v1/lookup/stations")["data"])

    def train(self, number: str) -> dict:
        """A train's route data, ready for timetable.train_from_data."""
        def fetch():
            data, warnings = convert(self._request(f"/v1/trains/{quote(number)}"))
            for w in warnings:
                log.info("%s: %s", number, w)
            return data
        return self._cached(f"train:{number}", "train", fetch)

    def between(self, from_code: str, to_code: str, day: str) -> list[dict]:
        """Direct trains from one station to another, leaving `from_code` on `day`."""
        def fetch():
            body = self._request(f"/v1/trains/between/{quote(from_code)}/{quote(to_code)}", {"date": day})
            return [{
                "number": t["train"]["number"], "name": t["train"]["name"],
                "dep": t["from"].get("departure"), "dep_day": t["from"].get("day"),
                "arr": t["to"].get("arrival"), "arr_day": t["to"].get("day"),
                "from_name": t["from"].get("name"), "to_name": t["to"].get("name"),
            } for t in body["data"].get("trains", [])]
        return self._cached(f"between:{from_code}:{to_code}:{day}", "between", fetch)

    def live(self, number: str, day: str, max_age: float | None = None) -> dict | None:
        """Where a train that left its origin on `day` is now, from GPS shared by passengers on board.
        None if RailRadar has no position for that run."""
        def fetch():
            try:
                d = self._request(f"/v1/trains/{quote(number)}/live", {"date": day})["data"]
            except NotFound:
                return {}
            loc = d.get("currentLocation") or {}
            if not loc.get("stationCode"):
                return {}
            return {
                "status": d.get("status"), "is_live": bool(d.get("isLive")),
                "updated": (d.get("lastUpdatedAt") or "")[:16] or None,  # IST, "YYYY-MM-DDTHH:MM"
                "delay_min": d.get("delayMinutes") or 0,
                "station": loc["stationCode"], "station_name": loc.get("stationName"),
                "where": loc.get("status"), "km": loc.get("distanceFromOriginKm"),
                "speed_kmh": loc.get("speedKmh"),
                # Times at stations already passed. "observed" means GPS from someone on board;
                # otherwise RailRadar estimated it from the timetable and the last observed delay.
                "seen": [{
                    "code": r["stationCode"],
                    "arr": (r.get("actualArrival") or "")[:16] or None,
                    "dep": (r.get("actualDeparture") or "")[:16] or None,
                    "observed": r.get("provenance") == "observed",
                } for r in d.get("route", []) if r.get("status") in ("departed", "at-station") and (r.get("actualArrival") or r.get("actualDeparture"))],
            }
        return self._cached(f"live:{number}:{day}", "live", fetch, max_age) or None

    def saved_live(self, number: str, day: str) -> tuple[float, dict] | None:
        """(fetched_at, position) if we already have one, however old. Never makes a request."""
        key = f"live:{number}:{day}"
        with self._lock:
            hit = self._mem.get(key)
        try:
            return hit or self.store.get(key)
        except Exception:  # noqa: BLE001
            log.warning("store read failed for %s", key, exc_info=True)
            return None

    def plan(self, from_code: str, to_code: str, day: str) -> list[dict]:
        """Every sensible way from one station to another leaving on `day`: direct trains and
        itineraries with up to two changes, from RailRadar's route planner. Each option is
        {legs: [...], transfers: [...], minutes, km}; a direct train is one leg, no transfers."""
        def stop(x: dict, key: str) -> dict:
            hhmm = x.get(key)
            return {"code": x["code"], "name": x.get("name") or x["code"],
                    "time": f"{x['date']}T{hhmm[:5]}" if hhmm and x.get("date") else None}

        def station_name(s):
            """The station you go on to when the next train leaves from another one in the city."""
            return (s.get("name") or s.get("code")) if isinstance(s, dict) else s

        def leg(l: dict) -> dict:
            t = l["train"]
            return {"number": t["number"], "name": t["name"], "category": t.get("category"),
                    "classes": t.get("classes") or [], "from": stop(l["from"], "departure"),
                    "to": stop(l["to"], "arrival"), "minutes": l.get("durationMinutes"), "km": l.get("distanceKm"),
                    "usual_delay_min": l.get("expectedDelayMinutes") if l.get("delayKnown") else None}

        def option(legs: list[dict], transfers: list[dict], minutes, km) -> dict:
            return {"legs": [leg(l) for l in legs], "minutes": minutes, "km": km, "transfers": [{
                "code": x["station"]["code"], "name": x["station"].get("name"), "wait_min": x.get("waitMinutes"),
                "risk": x.get("risk"), "probability": x.get("connectionProbability"),
                "overnight": bool(x.get("overnightHalt")),
                "walk_to": station_name((x.get("changeStations") or {}).get("to")),
                "backup": x.get("backup"),
            } for x in transfers]}

        def fetch():
            body = self._request("/v1/journeys/plan", body={
                "stops": [from_code, to_code], "date": day, "maxTransfers": 2, "maxItineraries": 20})
            out = []
            for seg in body["data"].get("segments", [])[:1]:
                p = seg.get("plan") or {}
                for d in p.get("direct", []):
                    legs = d.get("legs") or [d]
                    out.append(option(legs, [], d.get("totalDurationMinutes") or d.get("durationMinutes"),
                                      d.get("totalDistanceKm") or d.get("distanceKm")))
                for it in p.get("itineraries", []):
                    out.append(option(it["legs"], it.get("transfers", []), it.get("totalDurationMinutes"), it.get("totalDistanceKm")))
            return out
        return self._cached(f"plan:{from_code}:{to_code}:{day}", "plan", fetch)

    def saved_trains(self) -> list[str]:
        try:
            return self.store.saved_trains()
        except Exception:  # noqa: BLE001
            log.warning("couldn't list saved trains", exc_info=True)
            return []


def key_from_env(root: Path | None = None) -> str | None:
    """RAILRADAR_API_KEY from the environment, or from a .env file at the project root."""
    key = os.environ.get("RAILRADAR_API_KEY")
    if key or root is None:
        return key or None
    env = root / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("RAILRADAR_API_KEY="):
                return line.split("=", 1)[1].strip() or None
    return None
