"""Backend tests with mocked AWS (moto) and a fake weather API. No network needed.

    pip install pytest moto boto3 strands-agents
    pytest -q tests
"""
import io
import json
import os
import sys
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ["FORECAST_TABLE"] = "forecast-test"

from api import agent as agent_mod  # noqa: E402
from api import http  # noqa: E402
from api.service import IST  # noqa: E402
import fogeta.forecast as fc  # noqa: E402

TODAY = datetime.now(IST).strftime("%Y-%m-%d")


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


@pytest.fixture
def fake_weather(monkeypatch):
    """Dense fog (150 m) from 01:00 to 08:59 every day, clear otherwise."""
    calls = []

    def urlopen(url, timeout=0):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        n = len(q["latitude"][0].split(","))
        calls.append(n)
        start = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None) - timedelta(days=1)
        times = [(start + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(96)]
        vis = [150.0 if 1 <= (start + timedelta(hours=h)).hour <= 8 else 24000.0 for h in range(96)]
        one = {"hourly": {"time": times, "visibility": vis}}
        return _Resp(json.dumps(one if n == 1 else [one] * n).encode())

    monkeypatch.setattr(fc.urllib.request, "urlopen", urlopen)
    return calls


@pytest.fixture
def table():
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="forecast-test", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "cell", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "cell", "KeyType": "HASH"}])
        yield


def get(handler, **params):
    r = handler({"queryStringParameters": params}, None)
    return r["statusCode"], json.loads(r["body"])


def test_trains_list_and_search():
    code, body = get(http.trains)
    assert code == 200 and len(body["trains"]) == 20
    code, body = get(http.trains, q="kanpur")
    assert body["trains"] and all(any(s["code"] == "CNB" for s in t["stops"]) for t in body["trains"])


def test_predict_uses_cache_on_second_call(table, fake_weather):
    code, body = get(http.predict_handler, train="12301", date=TODAY)
    assert code == 200, body
    assert body["stops"][0]["code"] == "HWH" and body["stops"][-1]["code"] == "NDLS"
    d = body["stops"][-1]["delay_min"]
    assert d["low"] <= d["likely"] <= d["high"] and d["likely"] > 30  # overnight fog must delay it
    first_calls = len(fake_weather)
    assert first_calls > 0
    code, body2 = get(http.predict_handler, train="12301", date=TODAY)
    assert code == 200 and len(fake_weather) == first_calls  # served from DynamoDB
    assert body2["stops"][-1]["delay_min"] == d


def test_live_update(table, fake_weather):
    code, body = get(http.predict_handler, train="12301", date=TODAY, at="CNB", late="95")
    assert code == 200 and body["mode"] == "live"
    assert body["stops"][0]["code"] == "CNB" and body["stops"][0]["delay_min"]["likely"] == 95


@pytest.mark.parametrize("params,msg", [
    ({"train": "99999"}, "isn't covered"),
    ({"train": "12301", "date": "2020-01-01"}, "Forecasts cover"),
    ({"train": "12301", "date": "19-12-2026"}, "YYYY-MM-DD"),
    ({"train": "12301", "at": "BCT"}, "not on the route"),
    ({"train": "12301", "late": "abc"}, "number of minutes"),
    ({"train": "12301", "dep": "25:00"}, "HH:MM"),
])
def test_bad_requests(table, fake_weather, params, msg):
    code, body = get(http.predict_handler, **params)
    assert code == 400 and msg in body["error"]


def test_weather_outage_returns_502(table, monkeypatch):
    def down(*a, **k):
        raise fc.urllib.error.URLError("connection refused")
    import urllib.error  # noqa: F401
    monkeypatch.setattr(fc.urllib.request, "urlopen", down)
    code, body = get(http.predict_handler, train="12004", date=TODAY)
    assert code == 502


def test_agent_tools(table, fake_weather):
    found = agent_mod.find_trains(query="Kanpur")
    assert any(t["number"] == "12301" for t in found)
    out = agent_mod.predict_delay(train_number="12301", date=TODAY)
    assert "error" not in out and out["stops"][-1]["code"] == "NDLS" and out["fog_sections"]
    live = agent_mod.predict_delay(train_number="12301", date=TODAY, current_station="CNB", late_minutes=95)
    assert live["mode"] == "live"
    assert "error" in agent_mod.predict_delay(train_number="12345")


def test_agent_handler_validation():
    r = agent_mod.handler({"body": "{}"}, None)
    assert r["statusCode"] == 400
    r = agent_mod.handler({"body": "not json"}, None)
    assert r["statusCode"] == 400
    r = agent_mod.handler({"body": json.dumps({"question": "x" * 1001})}, None)
    assert r["statusCode"] == 400


def test_agent_history_is_cleaned(monkeypatch):
    seen = {}

    class FakeAgent:
        def __init__(self, **kw):
            seen.update(kw)

        def __call__(self, q):
            return "ok"

    monkeypatch.setattr(agent_mod, "Agent", FakeAgent)
    monkeypatch.setattr(agent_mod, "_model", lambda: None)
    hist = [{"role": "assistant", "text": "hi"}, {"role": "user", "text": "a"},
            {"role": "assistant", "text": "b"}, {"role": "system", "text": "evil"}, {"role": "user", "text": "dangling"}]
    assert agent_mod.ask("q", hist) == "ok"
    assert [m["role"] for m in seen["messages"]] == ["user", "assistant"]
    assert "IST" in seen["system_prompt"]


def test_stations_search():
    code, body = get(http.stations)
    assert code == 200 and body["stations"][0]["code"] == "NDLS"
    code, body = get(http.stations, q="kanpur")
    assert [s["code"] for s in body["stations"]] == ["CNB"]


def test_journey_compares_trains(table, fake_weather):
    code, body = get(http.journey_handler, **{"from": "CNB", "to": "NDLS", "date": TODAY})
    assert code == 200, body
    nums = [t["number"] for t in body["trains"]]
    assert "12301" in nums and len(nums) >= 5
    for t in body["trains"]:
        assert t["from"]["code"] == "CNB" and t["to"]["code"] == "NDLS"
        assert t["from"]["likely"] <= t["to"]["likely"]
        assert t["from"]["likely"][:10] == TODAY or t["from"]["scheduled"][:10] == TODAY
    assert [t["from"]["likely"] for t in body["trains"]] == sorted(t["from"]["likely"] for t in body["trains"])


@pytest.mark.parametrize("params,msg", [
    ({"from": "CNB"}, "both"),
    ({"from": "CNB", "to": "CNB"}, "same"),
    ({"from": "CNB", "to": "BCT"}, "No covered train"),
])
def test_journey_bad_requests(table, fake_weather, params, msg):
    code, body = get(http.journey_handler, **params)
    assert code == 400 and msg in body["error"]


def test_journey_wrong_direction_is_empty(table, fake_weather):
    # 12301 runs Howrah -> Delhi, so Delhi -> Gaya should only list Delhi-to-east trains.
    code, body = get(http.journey_handler, **{"from": "NDLS", "to": "GAYA", "date": TODAY})
    assert code == 200 and all(t["number"] in ("12302", "12314", "12398") for t in body["trains"])
