"""Local FogETA API (and the built web app) on your own computer.

    python dev_server.py                 # real fog forecast from Open-Meteo
    python dev_server.py --scenario-fog  # offline: a made-up dense-fog night

API on http://localhost:8000/api/... While developing the web app, run
`bun run dev` in frontend/ as well; it forwards /api to this server.
After `bun run build`, this server also serves the built app at http://localhost:8000.
No packages to install.
"""
import argparse
import json
import sys
import threading
import time
import urllib.error
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "frontend" / "dist"
sys.path.insert(0, str(ROOT / "backend"))

from api.service import (BadRequest, Unavailable, corrected, fog_map, journey, list_stations,  # noqa: E402
                         list_trains, nearby_stations, run_prediction, search_trains, set_railradar, trip)
from fogeta.railradar import LocalStore, RailRadar, key_from_env  # noqa: E402
from fogeta.forecast import FogNightScenario, OpenMeteoProvider  # noqa: E402
from fogeta.observed import shared_stations  # noqa: E402
from api import watch as watch_mod  # noqa: E402

FORECAST_TTL_S = 3600


class SharedForecast:
    """One forecast cache for all requests, refreshed hourly, so repeat lookups
    don't wait for the weather service."""

    def __init__(self):
        self.lock = threading.Lock()
        self.provider, self.born = OpenMeteoProvider(cache_dir=ROOT / ".cache" / "forecast"), time.time()

    def get(self):
        with self.lock:
            if time.time() - self.born > FORECAST_TTL_S:
                self.provider, self.born = OpenMeteoProvider(cache_dir=ROOT / ".cache" / "forecast"), time.time()
            return self.provider


class Handler(SimpleHTTPRequestHandler):
    scenario = False
    forecast = None
    watches = watch_mod.LocalWatchStore(ROOT / ".cache" / "watches")
    notifier = watch_mod.LogNotifier()

    def provider(self):
        return FogNightScenario() if self.scenario else corrected(self.forecast.get(), wait=False)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path.startswith("/api/"):
            return self.api(url)
        # Single-page app: unknown paths without a file extension get index.html.
        target = DIST / url.path.lstrip("/")
        if not target.exists() and "." not in Path(url.path).name:
            self.path = "/index.html"
        return super().do_GET()

    def api(self, url):
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/api/trains":
                return self._json(200, {"trains": list_trains(q.get("q", ""), q.get("number"))})
            if url.path == "/api/trains/search":
                return self._json(200, {"trains": search_trains(q.get("q", ""))})
            if url.path == "/api/stations" and q.get("near"):
                return self._json(200, {"stations": nearby_stations(q["near"])})
            if url.path == "/api/stations":
                return self._json(200, {"stations": list_stations(q.get("q", ""))})
            if url.path == "/api/predict":
                out = run_prediction(self.provider(), q.get("train", ""), q.get("date"), q.get("at"),
                                     q.get("late", 0), q.get("dep"), live=q.get("live") == "1")
                out["source"] = "scenario" if self.scenario else "forecast"
                return self._json(200, out)
            if url.path == "/api/fogmap":
                out = fog_map(self.provider(), q.get("train"), q.get("start"), q.get("hours", 24), q.get("bbox"))
                out["source"] = "scenario" if self.scenario else "forecast"
                return self._json(200, out)
            if url.path == "/api/trip":
                return self._json(200, trip(self.provider(), q.get("legs", ""), q.get("pace") or "normal"))
            if url.path == "/api/watch":
                w = self.watches.get(q.get("id", ""))
                if not w:
                    return self._json(404, {"error": "This watch has ended or doesn't exist"})
                if q.get("check") == "1":
                    w = watch_mod.check_watch(self.provider(), self.watches, self.notifier, w)
                return self._json(200, watch_mod.public(w))
            if url.path == "/api/journey":
                out = journey(self.provider(), q.get("from", ""), q.get("to", ""), q.get("date"))
                out["source"] = "scenario" if self.scenario else "forecast"
                return self._json(200, out)
            return self._json(404, {"error": "Unknown API path"})
        except BadRequest as e:
            return self._json(400, {"error": str(e)})
        except Unavailable as e:
            return self._json(503, {"error": str(e)})
        except (urllib.error.URLError, TimeoutError) as e:
            return self._json(502, {"error": f"Weather forecast unavailable right now: {e}"})

    def do_POST(self):
        url = urlparse(self.path)
        if url.path != "/api/watch":
            return self._json(404, {"error": "Unknown API path"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
            w = watch_mod.create_watch(self.provider(), self.watches, self.notifier, body.get("legs", ""),
                                       body.get("pace") or "normal", body.get("email"))
            return self._json(201, watch_mod.public(w))
        except ValueError as e:  # BadRequest, or bad JSON
            return self._json(400, {"error": str(e)})
        except Unavailable as e:
            return self._json(503, {"error": str(e)})
        except (urllib.error.URLError, TimeoutError) as e:
            return self._json(502, {"error": f"Weather forecast unavailable right now: {e}"})

    def do_DELETE(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path != "/api/watch":
            return self._json(404, {"error": "Unknown API path"})
        try:
            watch_mod.stop_watch(self.watches, self.notifier, q.get("id", ""))
        except BadRequest as e:
            return self._json(404, {"error": str(e)})
        return self._json(200, {"stopped": True})

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        if "/api/" in (self.path or ""):
            super().log_message(fmt, *args)


WATCH_EVERY_S = 600  # like the EventBridge schedule on AWS


def watch_loop(handler):
    """Recheck watched trips every 10 minutes, as EventBridge does on AWS."""
    while True:
        time.sleep(WATCH_EVERY_S)
        try:
            n = watch_mod.run_watches(handler.provider(handler), handler.watches, handler.notifier)
            if n:
                print(f"rechecked {n} watched trip(s)")
        except Exception as e:  # keep the loop alive
            print(f"watch check failed: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--scenario-fog", action="store_true")
    a = ap.parse_args()
    Handler.scenario = a.scenario_fog
    Handler.forecast = SharedForecast()
    key = key_from_env(ROOT)
    if key:
        set_railradar(RailRadar(key, LocalStore(ROOT / ".cache" / "railradar" / "store")))
    if not a.scenario_fog:
        shared_stations(wait=False)  # start fetching airport reports now, in the background
    threading.Thread(target=watch_loop, args=(Handler,), daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), partial(Handler, directory=str(DIST)))
    mode = "test fog night" if a.scenario_fog else "Open-Meteo forecast + live airport reports"
    app = f"app at http://localhost:{a.port}" if DIST.exists() else "run `bun run dev` in frontend/ for the app"
    trains = "every train via RailRadar" if key else "bundled trains only (no RAILRADAR_API_KEY)"
    print(f"FogETA API on http://localhost:{a.port}/api ({mode}; {trains}); {app}. Ctrl+C to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
