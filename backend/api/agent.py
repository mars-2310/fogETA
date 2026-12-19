"""Plain-language assistant on top of the fog delay engine (Strands Agents on Bedrock).

Served from a Lambda function URL (no 30-second API Gateway limit).
POST {"question": "...", "history": [{"role": "user"|"assistant", "text": "..."}]}
  -> {"answer": "..."}
"""
from __future__ import annotations

import base64
import json
import re
import logging
import os
from datetime import datetime

from strands import Agent, tool
from strands.models import BedrockModel

from fogeta.railradar import RailRadar, key_from_env

from .cache import DynamoCachedOpenMeteo, MetarStore, RailRadarStore
from .service import IST, BadRequest, Unavailable, corrected, list_trains, run_prediction, search_trains, set_railradar

log = logging.getLogger()
log.setLevel(logging.INFO)

if key_from_env():
    set_railradar(RailRadar(key_from_env(), RailRadarStore()))

MAX_QUESTION_CHARS = 1000
MAX_HISTORY = 10



_AIRPORT_WORDS = re.compile(r"\b(international|intl|airport|arpt|airfield|aerodrome|afs|ab|af ?stn|af ?base|ap)\b\.?", re.I)


def _town(name: str) -> str:
    """A reading's place as a town name, without airport words (the app doesn't name sources)."""
    town = re.sub(r"\s{2,}", " ", _AIRPORT_WORDS.sub("", name.split("/")[0].split(",")[0])).strip()
    return town or name

def _short(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%a %H:%M")


@tool
def find_trains(query: str = "") -> dict:
    """Find trains by number, name or station. Returns the trains FogETA has full timetables
    for that match (number, name, origin, destination, departure, stops with station codes),
    plus `other_trains`: any train in India matching by number or name (number, name, end
    station codes); predict_delay works for those too. Use it to turn "Kanpur" into a code.

    Args:
        query: text to search for, e.g. "12301", "rajdhani", "vande bharat", "Kanpur", "CNB".
    """
    return {"trains": list_trains(query), "other_trains": search_trains(query, limit=15) if query else []}


@tool
def predict_delay(train_number: str, date: str = "", current_station: str = "",
                  late_minutes: float = 0) -> dict:
    """Forecast fog delays for a train, stop by stop, with a likely time and a range.

    Pre-departure: give train_number and date. Live update: also give the station
    code the train is at or just leaving (current_station) and how many minutes late
    it is there (late_minutes), as shown on NTES or Where is my Train. A late start
    from the origin is current_station empty with late_minutes set.

    Args:
        train_number: five-digit train number, e.g. "12301"
        date: date the train leaves its ORIGIN station, YYYY-MM-DD (IST). Empty means today.
        current_station: station code for a live update, e.g. "CNB". Empty for a forecast from the origin.
        late_minutes: minutes late at current_station (or at the origin if current_station is empty)
    """
    try:
        out = run_prediction(corrected(DynamoCachedOpenMeteo(), MetarStore()), train_number, date or None,
                             current_station or None, late_minutes, live=not current_station)
    except (BadRequest, Unavailable) as e:
        return {"error": str(e)}
    return {
        "train": out["train"], "mode": out["mode"], "summary": out["summary"]["headline"],
        "where_now": {k: v for k, v in out["live"].items() if k != "seen"} if out.get("live") else None,
        "stops": [{
            "code": s["code"], "name": s["name"], "scheduled": _short(s["scheduled"]),
            "likely": _short(s["likely"]), "earliest": _short(s["earliest"]), "latest": _short(s["latest"]),
            "already_passed": bool(s.get("passed")),
            "delay_min": s["delay_min"],
        } for s in out["stops"]],
        "fog_sections": [{
            "from": x["from"], "to": x["to"], "added_min": x["added_min"],
            "fog_from": _short(x["fog_start"]), "fog_to": _short(x["fog_end"]),
            "worst_visibility_m": x["worst_visibility_m"],
        } for x in out["sections"] if x["added_min"] >= 5],
        "visibility_now": [f"{_town(o['name'])}: {o['visibility_m']} m at {o['time'][11:]}"
                           for o in out.get("observations", [])[:5]],
    }


def system_prompt() -> str:
    now = datetime.now(IST)
    return f"""You help train passengers in north India plan around winter fog delays.
It is now {now:%A %d %B %Y, %H:%M} IST.

How you work:
- Always get numbers from predict_delay. Never estimate delays yourself.
- If you need a station code or aren't sure which train the user means, use find_trains.
- If the user tells you where their train is and how late it is, run a live update
  (current_station + late_minutes). Live updates are more accurate than pre-departure forecasts.
- `date` is when the train leaves its origin, which can be the day before the user boards.

How you answer:
- Lead with the answer: likely delay at the user's station and the range.
- Say where and when the fog slows the train, in one line.
- When to leave for the station: plan on the EARLIEST time in the range at their boarding
  station, not the likely one, because trains can make up time and a missed train is worse
  than waiting. Tell them to check NTES before leaving home.
- The forecast already includes live visibility readings near the route (visibility_now).
  If fog is being reported near the route, you can say so by place name. Don't mention
  where the data comes from (no airports, data providers or APIs).
- Mention once that this forecasts fog slowdowns only (not late incoming trains, congestion
  or breakdowns), so the real delay can be higher.
- Keep it short and plain. Times in 24-hour IST.
- If a train isn't covered, say so and list what is.
"""


def _model():
    return BedrockModel(model_id=os.environ.get("MODEL_ID") or None,
                        region_name=os.environ.get("BEDROCK_REGION") or None)


def ask(question: str, history: list[dict] | None = None) -> str:
    messages = [{"role": h["role"], "content": [{"text": h["text"][:MAX_QUESTION_CHARS * 4]}]}
                for h in (history or [])[-MAX_HISTORY:]
                if h.get("role") in ("user", "assistant") and h.get("text")]
    # Bedrock needs the conversation to start with a user turn and alternate.
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    if messages and messages[-1]["role"] == "user":
        messages.pop()
    agent = Agent(model=_model(), tools=[find_trains, predict_delay], system_prompt=system_prompt(),
                  messages=messages, callback_handler=None)
    return str(agent(question)).strip()


def handler(event, context):
    if (event.get("requestContext", {}).get("http", {}).get("method") or "POST") == "OPTIONS":
        return {"statusCode": 204}
    body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()
    try:
        data = json.loads(body)
        question = str(data.get("question", "")).strip()
        history = data.get("history") if isinstance(data.get("history"), list) else []
    except (json.JSONDecodeError, AttributeError):
        return _resp(400, {"error": "Send JSON: {\"question\": \"...\"}"})
    if not question:
        return _resp(400, {"error": "question is empty"})
    if len(question) > MAX_QUESTION_CHARS:
        return _resp(400, {"error": f"question is longer than {MAX_QUESTION_CHARS} characters"})
    try:
        return _resp(200, {"answer": ask(question, history)})
    except Exception:
        log.exception("agent failed")
        return _resp(500, {"error": "The assistant hit an error. Try again, or use the forecast table."})


def _resp(status, body):
    return {"statusCode": status, "headers": {"content-type": "application/json"}, "body": json.dumps(body)}
