"""Lambda handlers behind API Gateway (HTTP API, payload v2).

GET /trains?q=patna
GET /predict?train=12301&date=2026-12-19[&at=CNB&late=95][&dep=16:50]
"""
from __future__ import annotations

import json
import logging
import urllib.error

from .cache import DynamoCachedOpenMeteo, MetarStore
from .service import BadRequest, corrected, journey, list_stations, list_trains, run_prediction

log = logging.getLogger()
log.setLevel(logging.INFO)


def _resp(status, body):
    return {"statusCode": status, "headers": {"content-type": "application/json"},
            "body": json.dumps(body)}


def trains(event, context):
    q = (event.get("queryStringParameters") or {}).get("q", "")
    return _resp(200, {"trains": list_trains(q)})


def stations(event, context):
    q = (event.get("queryStringParameters") or {}).get("q", "")
    return _resp(200, {"stations": list_stations(q)})


def journey_handler(event, context):
    p = event.get("queryStringParameters") or {}
    base = DynamoCachedOpenMeteo()
    provider = corrected(base, MetarStore())
    try:
        out = journey(provider, p.get("from", ""), p.get("to", ""), p.get("date"))
    except BadRequest as e:
        return _resp(400, {"error": str(e)})
    except (urllib.error.URLError, TimeoutError) as e:
        log.exception("forecast fetch failed")
        return _resp(502, {"error": f"Weather forecast unavailable right now: {e}"})
    return _resp(200, out)


def predict_handler(event, context):
    p = event.get("queryStringParameters") or {}
    base = DynamoCachedOpenMeteo()
    provider = corrected(base, MetarStore())
    try:
        out = run_prediction(provider, p.get("train", ""), p.get("date"), p.get("at"),
                             p.get("late", 0), p.get("dep"))
    except BadRequest as e:
        return _resp(400, {"error": str(e)})
    except (urllib.error.URLError, TimeoutError) as e:
        log.exception("forecast fetch failed")
        return _resp(502, {"error": f"Weather forecast unavailable right now: {e}"})
    log.info(json.dumps({"train": p.get("train"), "cache_hits": base.hits, "cache_misses": base.misses}))
    return _resp(200, out)
