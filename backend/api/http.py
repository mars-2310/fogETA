"""Lambda handlers behind API Gateway (HTTP API, payload v2).

GET /trains?q=patna            trains we have timetables for (or ?number=12345: that train, fetched if needed)
GET /trains/search?q=vande     every train in India, by number, name or end station
GET /predict?train=12301&date=2026-12-19[&at=CNB&late=95][&dep=16:50]
GET /trip?legs=...&pace=normal          will I make my connections?
POST /watch {legs, pace, email?}         watch a trip and alert me; GET /watch?id=..[&check=1]; DELETE /watch?id=..
"""
from __future__ import annotations

import json
import logging
import urllib.error

from fogeta.railradar import RailRadar, key_from_env

from .cache import DynamoCachedOpenMeteo, MetarStore, RailRadarStore
from . import watch as watch_mod
from .service import (BadRequest, Unavailable, corrected, fog_map, journey, list_stations, list_trains, nearby_stations, run_prediction,
                      search_trains, set_railradar, trip)

log = logging.getLogger()
log.setLevel(logging.INFO)

if key_from_env():  # every train in India, not just the bundled ones
    set_railradar(RailRadar(key_from_env(), RailRadarStore()))


def _resp(status, body):
    return {"statusCode": status, "headers": {"content-type": "application/json"},
            "body": json.dumps(body)}


def _guard(fn):
    try:
        return fn()
    except BadRequest as e:
        return _resp(400, {"error": str(e)})
    except Unavailable as e:
        return _resp(503, {"error": str(e)})
    except (urllib.error.URLError, TimeoutError) as e:
        log.exception("forecast fetch failed")
        return _resp(502, {"error": f"Weather forecast unavailable right now: {e}"})


def trains(event, context):
    p = event.get("queryStringParameters") or {}
    if (event.get("rawPath") or "").endswith("/search"):
        return _guard(lambda: _resp(200, {"trains": search_trains(p.get("q", ""))}))
    return _guard(lambda: _resp(200, {"trains": list_trains(p.get("q", ""), p.get("number"))}))


def stations(event, context):
    p = event.get("queryStringParameters") or {}
    if p.get("near"):  # other stations in the same town
        return _guard(lambda: _resp(200, {"stations": nearby_stations(p["near"])}))
    return _resp(200, {"stations": list_stations(p.get("q", ""))})


def journey_handler(event, context):
    p = event.get("queryStringParameters") or {}
    base = DynamoCachedOpenMeteo()
    provider = corrected(base, MetarStore())
    return _guard(lambda: _resp(200, journey(provider, p.get("from", ""), p.get("to", ""), p.get("date"))))


def predict_handler(event, context):
    p = event.get("queryStringParameters") or {}
    base = DynamoCachedOpenMeteo()
    provider = corrected(base, MetarStore())
    out = _guard(lambda: run_prediction(provider, p.get("train", ""), p.get("date"), p.get("at"),
                                        p.get("late", 0), p.get("dep"), live=p.get("live") == "1"))
    if "statusCode" in out:
        return out
    log.info(json.dumps({"train": p.get("train"), "cache_hits": base.hits, "cache_misses": base.misses}))
    return _resp(200, out)


def trip_handler(event, context):
    p = event.get("queryStringParameters") or {}
    provider = corrected(DynamoCachedOpenMeteo(), MetarStore())
    return _guard(lambda: _resp(200, trip(provider, p.get("legs", ""), p.get("pace") or "normal")))


def watch_handler(event, context):
    """POST: start watching a trip. GET ?id=: the watch (check=1 rechecks it if due). DELETE ?id=: stop."""
    p = event.get("queryStringParameters") or {}
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    store, notifier = watch_mod.DynamoWatchStore(), watch_mod.SnsNotifier()

    def run():
        if method == "POST":
            try:
                body = json.loads(event.get("body") or "{}")
            except ValueError:
                raise BadRequest("Send JSON")
            provider = corrected(DynamoCachedOpenMeteo(), MetarStore())
            w = watch_mod.create_watch(provider, store, notifier, body.get("legs", ""), body.get("pace") or "normal",
                                       body.get("email"))
            return _resp(201, watch_mod.public(w))
        if method == "DELETE":
            watch_mod.stop_watch(store, notifier, p.get("id", ""))
            return _resp(200, {"stopped": True})
        w = store.get(p.get("id", ""))
        if not w:
            return _resp(404, {"error": "This watch has ended or doesn't exist"})
        if p.get("check") == "1":
            w = watch_mod.check_watch(corrected(DynamoCachedOpenMeteo(), MetarStore()), store, notifier, w)
        return _resp(200, watch_mod.public(w))
    return _guard(run)


def watch_tick(event, context):
    """EventBridge, every 10 minutes: recheck every active watch."""
    n = watch_mod.run_watches(corrected(DynamoCachedOpenMeteo(), MetarStore()),
                              watch_mod.DynamoWatchStore(), watch_mod.SnsNotifier())
    log.info(json.dumps({"watches_checked": n}))
    return {"checked": n}


def fogmap_handler(event, context):
    p = event.get("queryStringParameters") or {}
    provider = corrected(DynamoCachedOpenMeteo(), MetarStore())
    return _guard(lambda: _resp(200, fog_map(provider, p.get("train"), p.get("start"), p.get("hours", 24), p.get("bbox"))))
