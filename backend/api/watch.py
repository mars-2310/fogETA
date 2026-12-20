"""Watched trips: FogETA rechecks your connections while you travel and warns you when one is at risk.

Every few minutes (EventBridge on AWS, a thread in dev_server.py) `run_watches` re-forecasts each
active trip from the latest live positions and weather, feeds each change's chance into
fogeta.alerts.decide, and sends whatever alerts that returns: by email through SNS on AWS, and
always into the watch itself, which the web page polls and shows as a browser notification.

A watch record:
    {id, legs, pace, created, ends, done, last_check, state: {change no.: decide() state},
     readings: [{at, chances: [...], confidence: [...]}], alerts: [...], trip: the latest trip()}
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path

from fogeta import alerts

from .service import IST, BadRequest, trip

log = logging.getLogger(__name__)

CHECK_EVERY_MIN = 9      # the schedule runs every 10 min; a page can't force checks more often than this
START_BEFORE_H = 12      # start watching this long before the first train leaves
KEEP_READINGS = 60
KEEP_DAYS = 3            # forget a watch this long after its last train
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def _now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="minutes")


# ---------- where watches are kept ----------

class LocalWatchStore:
    """One JSON file per watch (dev server)."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def _path(self, wid: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", wid or ""):
            raise BadRequest("Unknown watch")
        return self.folder / f"{wid}.json"

    def get(self, wid: str) -> dict | None:
        p = self._path(wid)
        return json.loads(p.read_text()) if p.exists() else None

    def put(self, w: dict) -> None:
        self._path(w["id"]).write_text(json.dumps(w))

    def delete(self, wid: str) -> None:
        self._path(wid).unlink(missing_ok=True)

    def active(self) -> list[dict]:
        out = []
        for p in self.folder.glob("*.json"):
            w = json.loads(p.read_text())
            if not w.get("done"):
                out.append(w)
        return out


class DynamoWatchStore:
    """Watches in the forecast table (cell "watch:<id>"), with an index item listing active ones
    so the schedule needn't scan the table. Items expire by TTL a few days after the last train."""
    INDEX = "watch:index"

    def __init__(self, table_name: str | None = None):
        import boto3
        self.table = boto3.resource("dynamodb").Table(table_name or os.environ["FORECAST_TABLE"])

    def get(self, wid: str) -> dict | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", wid or ""):
            raise BadRequest("Unknown watch")
        item = self.table.get_item(Key={"cell": f"watch:{wid}"}).get("Item")
        return json.loads(item["data"]) if item else None

    def put(self, w: dict) -> None:
        ends = datetime.fromisoformat(w["ends"])
        expires = int(time.time()) + max(0, int((ends - _now()).total_seconds())) + KEEP_DAYS * 86400
        self.table.put_item(Item={"cell": f"watch:{w['id']}", "data": json.dumps(w), "expires_at": expires})
        op = "DELETE" if w.get("done") else "ADD"
        self.table.update_item(Key={"cell": self.INDEX}, UpdateExpression=f"{op} ids :i",
                               ExpressionAttributeValues={":i": {w["id"]}})

    def delete(self, wid: str) -> None:
        self.table.delete_item(Key={"cell": f"watch:{wid}"})
        self.table.update_item(Key={"cell": self.INDEX}, UpdateExpression="DELETE ids :i",
                               ExpressionAttributeValues={":i": {wid}})

    def active(self) -> list[dict]:
        item = self.table.get_item(Key={"cell": self.INDEX}).get("Item") or {}
        return [w for wid in item.get("ids", []) if (w := self.get(wid)) and not w.get("done")]


# ---------- how alerts are sent ----------

class LogNotifier:
    """Dev server: alerts only go into the watch (the page shows them) and the log."""

    def subscribe(self, wid: str, email: str) -> str | None:
        log.info("email alerts for watch %s are only sent on AWS", wid)
        return None

    def unsubscribe(self, arn: str | None) -> None:
        pass

    def send(self, w: dict, alert: dict) -> None:
        log.info("alert for watch %s: %s", w["id"], alert["title"])


class SnsNotifier:
    """One SNS topic for everyone; each email subscription has a filter policy so it only gets
    its own watch's alerts. SNS asks the address to confirm before it sends anything."""

    def __init__(self, topic_arn: str | None = None):
        import boto3
        self.sns = boto3.client("sns")
        self.topic = topic_arn or os.environ["ALERTS_TOPIC"]

    def subscribe(self, wid: str, email: str) -> str | None:
        r = self.sns.subscribe(TopicArn=self.topic, Protocol="email", Endpoint=email, ReturnSubscriptionArn=True,
                               Attributes={"FilterPolicy": json.dumps({"watch_id": [wid]})})
        return r.get("SubscriptionArn")

    def unsubscribe(self, arn: str | None) -> None:
        if arn and arn.startswith("arn:"):
            try:
                self.sns.unsubscribe(SubscriptionArn=arn)
            except Exception:  # not confirmed yet, or already gone
                log.warning("couldn't unsubscribe %s", arn, exc_info=True)

    def send(self, w: dict, alert: dict) -> None:
        link = os.environ.get("APP_URL", "").rstrip("/")
        body = alert["body"] + (f"\n\nYour trip: {link}/#/trip?watch={w['id']}" if link else "")
        self.sns.publish(TopicArn=self.topic, Subject=alert["title"][:99], Message=body,
                         MessageAttributes={"watch_id": {"DataType": "String", "StringValue": w["id"]}})


# ---------- the alert text ----------

def _hm(iso: str) -> str:
    return iso[11:16]


def _late(m: int) -> str:
    return "on time" if m <= 5 else f"{m // 60} h {m % 60} min late" if m >= 60 else f"{m} min late"


def _message(t: dict, i: int, kind: str) -> dict:
    """The words of an alert about change i of trip t."""
    c, x, y = t["changes"][i], t["legs"][i], t["legs"][i + 1]
    pct = f"{round(min(0.97, max(0.03, c['chance'])) * 100)}%"
    at = c["at"]["name"]
    title = {"at_risk": f"Connection at {at} at risk ({pct} chance)",
             "likely_miss": f"You'll probably miss {y['number']} at {at}",
             "recovered": f"Back on track at {at} ({pct} chance)"}[kind]
    lines = [f"{x['number']} {x['name']} should reach {at} at {_hm(c['arrive']['likely'])} "
             f"({_late(c['arrive']['delay_min']['likely'])}); {y['number']} {y['name']} leaves at {_hm(c['depart']['likely'])}."]
    if c.get("leave_from"):
        lines.append(f"{y['number']} leaves from {c['leave_from']['name']}, {c['leave_from']['km']} km away, so you need to get across town.")
    lo, mode, hi = c["change_min"]
    gap = c["likely_min"]
    lines.append((f"That leaves {gap} min to change platforms" if gap >= 0 else f"It's likely to leave {-gap} min before you arrive")
                 + f"; it usually takes {mode} min ({lo} to {hi}).")
    if c["confidence"] == "patchy":
        lines.append(f"{x['number']} last reported its position {c['silent_min']} min ago, so it may be later still.")
    elif c["confidence"] == "forecast":
        lines.append(f"{x['number']} isn't sending live positions yet; this is from the fog forecast.")
    alt = next((a for a in c["alternatives"] if a["safe"]), None) or (c["alternatives"][0] if c["alternatives"] else None)
    if kind != "recovered" and alt:
        lines.append(f"Next train you could take: {alt['number']} {alt['name']} at {_hm(alt['from']['scheduled'])}, "
                     f"reaching {alt['to']['name']} at {_hm(alt['to']['scheduled'])}"
                     + (" (catchable even if you're very late)." if alt["safe"] else " (if you're not too late)."))
    elif kind != "recovered":
        lines.append("No later direct train found on that stretch today or tomorrow.")
    return {"title": title, "body": "\n".join(lines), "alternative": alt}


# ---------- creating and checking watches ----------

def create_watch(provider, store, notifier, legs: str, pace: str = "normal", email: str | None = None,
                 now: datetime | None = None) -> dict:
    now = now or _now()
    email = (email or "").strip() or None
    if email and not EMAIL.fullmatch(email):
        raise BadRequest("That email address doesn't look right")
    t = trip(provider, legs, pace, now)  # checks the trip makes sense, and is the first reading
    if not t["changes"]:
        raise BadRequest("Add a second train: there's no connection to watch")
    last = t["legs"][-1]["to"]["latest"]
    w = {"id": secrets.token_urlsafe(9), "legs": legs, "pace": pace, "created": _iso(now), "ends": last,
         "done": False, "last_check": None, "state": {}, "readings": [], "alerts": [], "trip": None,
         "email": bool(email), "subscription": None}
    if email:
        w["subscription"] = notifier.subscribe(w["id"], email)
    _apply(w, t, notifier, now)
    store.put(w)
    return w


def _apply(w: dict, t: dict, notifier, now: datetime) -> None:
    """Record one reading of the trip and send what decide() says to send."""
    w["trip"], w["last_check"] = t, _iso(now)
    w["readings"] = (w["readings"] + [{"at": _iso(now), "chances": [c["chance"] for c in t["changes"]],
                                       "confidence": [c["confidence"] for c in t["changes"]]}])[-KEEP_READINGS:]
    for i, c in enumerate(t["changes"]):
        if c["confidence"] == "arrived" and c["minutes_left"] < -30:
            continue  # this change is over
        state, kind = alerts.decide(w["state"].get(str(i)), c["chance"], c["confidence"], c["minutes_left"])
        w["state"][str(i)] = state
        if kind:
            msg = _message(t, i, kind)
            alert = {"at": _iso(now), "change": i, "kind": kind, "chance": c["chance"], **msg}
            w["alerts"].append(alert)
            try:
                notifier.send(w, alert)
            except Exception:
                log.exception("couldn't send alert for watch %s", w["id"])
    w["done"] = now > datetime.fromisoformat(w["ends"]) + timedelta(hours=1)


def check_watch(provider, store, notifier, w: dict, now: datetime | None = None, force: bool = False) -> dict:
    now = now or _now()
    if w.get("done"):
        return w
    if not force and w["last_check"] and now - datetime.fromisoformat(w["last_check"]) < timedelta(minutes=CHECK_EVERY_MIN):
        return w
    first = datetime.fromisoformat(w["legs"].split("~")[0].split(".")[3])
    if now < first - timedelta(hours=START_BEFORE_H):
        return w
    try:
        t = trip(provider, w["legs"], w["pace"], now)
    except BadRequest as e:  # e.g. the trip has slipped out of the forecast's dates
        log.warning("watch %s: %s", w["id"], e)
        w["done"] = now > datetime.fromisoformat(w["ends"])
        store.put(w)
        return w
    _apply(w, t, notifier, now)
    store.put(w)
    return w


def run_watches(provider, store, notifier, now: datetime | None = None) -> int:
    """Check every active watch that's due. Returns how many were checked."""
    n = 0
    for w in store.active():
        try:
            before = w["last_check"]
            if check_watch(provider, store, notifier, w, now)["last_check"] != before:
                n += 1
        except Exception:
            log.exception("watch %s failed", w.get("id"))
    return n


def public(w: dict) -> dict:
    """What the page sees: everything but the subscription."""
    return {k: v for k, v in w.items() if k != "subscription"}


def stop_watch(store, notifier, wid: str) -> None:
    w = store.get(wid)
    if not w:
        raise BadRequest("Unknown watch")
    notifier.unsubscribe(w.get("subscription"))
    store.delete(wid)
