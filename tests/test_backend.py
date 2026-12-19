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
import fogeta.observed as obs  # noqa: E402
from api.cache import MetarStore  # noqa: E402

_today = datetime.now(IST).date()
# The first day in the forecast window on which 12301 and 12302 both run (not Fri or Sun).
TODAY = next((_today + timedelta(days=k)).isoformat() for k in range(3)
             if (_today + timedelta(days=k)).strftime("%a") not in ("Fri", "Sun"))


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


@pytest.fixture(autouse=True)
def no_airport_reports(monkeypatch):
    """Tests never call aviationweather.gov; each starts with no airport reports."""
    monkeypatch.setattr(obs, "fetch_stations", lambda timeout=15.0: [])
    obs._Shared.stations, obs._Shared.fetched = None, 0.0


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
    ahead = [x for x in body["stops"] if not x.get("passed")]
    assert ahead[0]["code"] == "CNB" and ahead[0]["delay_min"]["likely"] == 95
    assert body["stops"][0]["code"] == "HWH" and body["stops"][0]["passed"]  # covered stops still shown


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
    assert any(t["number"] == "12301" for t in found["trains"])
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


# ---------- live airport reports ----------

class ConstantForecast:
    """A forecast that says 6 km everywhere, always (like the real one on a missed fog night)."""
    def prepare(self, train):
        pass

    def visibility(self, lat, lon, when):
        return 6000.0


NIGHT = datetime(2026, 12, 18, 21, 0)
VARANASI = obs.Station("VEBN", "Varanasi/Shastri Intl", 25.45, 82.86, [(NIGHT, 300.0)])


@pytest.mark.parametrize("raw,visib,want", [
    ("METAR VEBN 181500Z 00000KT 0800 R27/1000 MIFG NSC 12/12 Q1020", 0.5, 800),
    ("METAR VIDP 181500Z 26004KT 9999 NSC 14/05 Q1020", 6.2, 10000),
    ("METAR VILK 181500Z VRB02KT CAVOK 14/12 Q1020", "6+", 10000),
    ("METAR XXXX 181500Z 00000KT M1/4SM FG", 0.25, 402),
])
def test_metar_visibility(raw, visib, want):
    assert round(obs.visibility_m({"rawOb": raw, "visib": visib})) == want


def test_correction_near_and_far():
    c = obs.ObservedCorrection(ConstantForecast(), [VARANASI])
    c._near = [VARANASI]
    at_airport = c.visibility(25.45, 82.86, NIGHT)
    assert 250 < at_airport < 400  # trusts the report where it was made
    later = c.visibility(25.45, 82.86, NIGHT + timedelta(hours=6))
    assert at_airport < later < 2000  # still foggy in the small hours, a little less sure
    assert c.visibility(25.45, 82.86, NIGHT + timedelta(hours=15)) == 6000  # fog lifted by late morning
    assert c.visibility(25.45, 85.9, NIGHT) == 6000  # 300 km away: untouched
    assert c.visibility(25.45, 82.86, NIGHT - timedelta(hours=2)) == 6000  # before the report


def test_airport_outage_falls_back_to_forecast(monkeypatch):
    def down(timeout=15.0):
        raise OSError("no route to host")
    monkeypatch.setattr(obs, "fetch_stations", down)
    assert obs.shared_stations() == []


def test_metar_store_roundtrip(table):
    MetarStore().put([VARANASI])
    fetched_at, stations = MetarStore().get()
    assert stations[0].icao == "VEBN" and stations[0].obs == [(NIGHT, 300.0)]


def test_predict_reports_airports_and_corrects(table, fake_weather, monkeypatch):
    # The fake forecast has dense fog at Kanpur overnight, but Kanpur airport (VECX)
    # reports clear air an hour before 12301 passes: the fog there should be thinned out.
    _, plain = get(http.predict_handler, train="12301", date=TODAY)
    cnb = next(s for s in plain["stops"] if s["code"] == "CNB")
    seen = datetime.fromisoformat(cnb["scheduled"]) - timedelta(hours=1)
    kanpur = obs.Station("VECX", "Kanpur/Chakeri", 26.40, 80.41, [(seen, 10000.0)])
    monkeypatch.setattr(obs, "fetch_stations", lambda timeout=15.0: [kanpur])
    obs._Shared.stations, obs._Shared.fetched = None, 0.0
    # Keep the reports recent enough to be listed.
    monkeypatch.setattr("api.service.datetime", type("D", (), {
        "now": staticmethod(lambda tz=None: (seen + timedelta(hours=1)).replace(tzinfo=IST)),
        "strptime": staticmethod(datetime.strptime), "fromisoformat": staticmethod(datetime.fromisoformat)}))
    _, body = get(http.predict_handler, train="12301", date=TODAY)
    assert [o["icao"] for o in body["observations"]] == ["VECX"]
    assert body["stops"][-1]["delay_min"]["likely"] < plain["stops"][-1]["delay_min"]["likely"]


def test_run_days():
    from datetime import date
    from fogeta.timetable import load_train
    t = load_train("12301")  # Howrah Rajdhani: not on Sundays
    assert t.runs_on(date(2026, 12, 18)) and not t.runs_on(date(2026, 12, 20))
    assert "RailRadar" in t.source


# ---------- every train via RailRadar (faked: no network, no quota) ----------

from api import service  # noqa: E402
from fogeta import railradar as rr  # noqa: E402

VB = {"success": True, "data": {
    "train": {"number": "22436", "name": "New Delhi - Varanasi Vande Bharat Express", "runDays": ["mon", "tue", "wed", "fri", "sat", "sun"]},
    "route": [
        {"station": {"code": "NDLS", "name": "New Delhi", "lat": 28.642, "lng": 77.220}, "isHalt": True,
         "arrival": None, "arrivalDay": None, "departure": "06:00", "departureDay": 1, "distance": 0},
        {"station": {"code": "CNB", "name": "Kanpur Central", "lat": 26.454, "lng": 80.351}, "isHalt": True,
         "arrival": "10:08", "arrivalDay": 1, "departure": "10:10", "departureDay": 1, "distance": 440},
        {"station": {"code": "BSB", "name": "Varanasi Jn", "lat": 25.327, "lng": 82.987}, "isHalt": True,
         "arrival": "14:00", "arrivalDay": 1, "departure": None, "departureDay": None, "distance": 759},
    ]}}


class FakeRailRadar(rr.RailRadar):
    def __init__(self, tmp_path):
        super().__init__("test", rr.LocalStore(tmp_path))
        self.calls = []

    def _request(self, path, params=None):
        self.calls.append(path)
        if path == "/v1/lookup/trains/compressed":
            return {"data": "22436|New Delhi - Varanasi Vande Bharat Express|NDLS|BSB\n12301|Howrah Rajdhani|HWH|NDLS\n"}
        if path == "/v1/lookup/stations":
            return {"data": {"NDLS": "New Delhi", "CNB": "Kanpur Central", "BSB": "Varanasi Jn"}}
        if path == "/v1/trains/22436":
            return VB
        if path.startswith("/v1/trains/between/"):
            return {"data": {"trains": [{"train": {"number": "22436", "name": "Vande Bharat"},
                                         "from": {"departure": "06:00", "day": 1, "name": "New Delhi"},
                                         "to": {"arrival": "10:08", "day": 1, "name": "Kanpur Central"}}]}}
        raise rr.NotFound(path)


@pytest.fixture
def fake_rr(tmp_path):
    client = FakeRailRadar(tmp_path)
    service.set_railradar(client)
    service._train.cache_clear()
    yield client
    service.set_railradar(None)
    service._train.cache_clear()


def test_search_every_train(fake_rr):
    hits = service.search_trains("vande")
    assert [h["number"] for h in hits] == ["22436"] and not hits[0]["saved"]
    assert service.search_trains("12301")[0]["saved"]  # bundled
    service.search_trains("varanasi")
    assert fake_rr.calls.count("/v1/lookup/trains/compressed") == 1  # list fetched once


def test_unknown_train_is_fetched_once_then_saved(fake_rr, table, fake_weather):
    [t] = service.list_trains(number="22436")
    assert t["to"]["code"] == "BSB" and "thu" not in t["run_days"]
    code, body = get(http.predict_handler, train="22436", date=TODAY) if datetime.fromisoformat(TODAY).strftime("%a") != "Thu" \
        else get(http.predict_handler, train="22436", date=(datetime.fromisoformat(TODAY) + timedelta(days=1)).date().isoformat())
    assert code == 200, body
    service._train.cache_clear()
    service.list_trains(number="22436")
    assert fake_rr.calls.count("/v1/trains/22436") == 1  # second time from the store
    assert "22436" in service.train_numbers()


def test_train_that_does_not_exist(fake_rr):
    with pytest.raises(service.BadRequest, match="no train 99999"):
        service.get_train("99999")


def test_railradar_down_is_503(fake_rr, monkeypatch):
    def down(path, params=None):
        raise rr.Unavailable("quota used up")
    monkeypatch.setattr(fake_rr, "_request", down)
    code, body = get(http.trains, number="22436")
    assert code == 503 and "right now" in body["error"]


def test_journey_lists_other_trains(fake_rr, table, fake_weather):
    code, body = get(http.journey_handler, **{"from": "NDLS", "to": "CNB", "date": TODAY})
    assert code == 200, body
    assert any(o["number"] == "22436" for o in body["others"])
    assert all(o["number"] not in {t["number"] for t in body["trains"]} for o in body["others"])


def test_station_search_covers_all_stations(fake_rr):
    assert [s["code"] for s in service.list_stations("varanasi")] == ["BSB"]


def test_fog_map_grid(table, fake_weather):
    start = f"{TODAY}T00:00"
    code, body = get(http.fogmap_handler, train="12301", start=start, hours="6")
    assert code == 200, body
    assert body["nx"] * body["ny"] <= service.MAX_MAP_CELLS and len(body["vis"]) == 6
    assert all(len(f) == body["nx"] * body["ny"] for f in body["vis"])
    assert min(body["vis"][3]) <= 200  # the fake forecast's 03:00 dense fog shows on the map
    code, body = get(http.fogmap_handler, train="12301", start=start, hours="99")
    assert code == 400


def test_fog_map_follows_the_view(table, fake_weather):
    start = f"{TODAY}T00:00"
    code, wide = get(http.fogmap_handler, bbox="20,75,30,90", start=start, hours="2")
    assert code == 200, wide
    code, close = get(http.fogmap_handler, bbox="26,80,27,81", start=start, hours="2")
    assert code == 200 and close["step"] == 0.25 < wide["step"]  # finer when zoomed in
    assert close["lat0"] % close["step"] == 0 and close["lon0"] % close["step"] == 0  # snapped: cells reused
    assert get(http.fogmap_handler, bbox="30,75,20,90", start=start, hours="2")[0] == 400


def _running_date():
    """A recent day 12301 left Howrah (Mon-Sat), so it's running or done by now."""
    for back in (1, 2):
        d = (datetime.now(IST) - timedelta(days=back)).date()
        if d.strftime("%a") != "Sun":
            return d.isoformat()


def test_live_position_starts_the_forecast_where_the_train_is(fake_rr, table, fake_weather, monkeypatch):
    real = fake_rr._request
    day = _running_date()

    def request(path, params=None):
        if path == "/v1/trains/12301/live":
            fake_rr.calls.append(path)
            return {"data": {"status": "running", "isLive": True, "delayMinutes": 47,
                             "lastUpdatedAt": "2026-12-19T00:50:58+05:30",
                             "currentLocation": {"stationCode": "CNB", "stationName": "Kanpur Central",
                                                 "status": "at-station", "distanceFromOriginKm": 1000},
                             "route": [{"stationCode": "ASN", "status": "departed", "provenance": "observed",
                                        "actualArrival": f"{day}T18:59:09+05:30"}]}}
        return real(path, params)
    monkeypatch.setattr(fake_rr, "_request", request)
    code, body = get(http.predict_handler, train="12301", date=day, live="1")
    assert code == 200, body
    assert body["live"]["station"] == "CNB" and body["live"]["updated"] == "2026-12-19T00:50"
    assert body["inputs"]["at"] == "CNB" and body["inputs"]["late"] == 47 and body["mode"] == "live"
    assert body["stops"][-1]["delay_min"]["low"] >= 40  # already 47 late; can recover a little
    codes = [x["code"] for x in body["stops"]]
    assert codes[0] == "HWH" and codes.index("CNB") > codes.index("ASN")  # the whole journey, not just what's left
    asn = body["stops"][codes.index("ASN")]
    assert asn["passed"] and asn["observed"] and asn["actual"] == f"{day}T18:59" and asn["delay_min"]["likely"] == 12
    assert not body["stops"][codes.index("CNB")].get("passed")
    assert body["path"][0][2] == 0 and body["stops"][codes.index("CNB")]["km"] > 900
    get(http.predict_handler, train="12301", date=day, live="1")
    assert fake_rr.calls.count("/v1/trains/12301/live") == 1  # kept for 10 minutes
    code, body = get(http.predict_handler, train="12301", date=day, live="1", at="PRYJ", late="5")
    assert body["inputs"]["at"] == "PRYJ" and "live" not in body  # what the user typed wins
    assert body["stops"][0]["code"] == "HWH" and body["stops"][0]["passed"] and body["stops"][0]["actual"] is None


def test_no_live_position_means_the_normal_forecast(fake_rr, table, fake_weather):
    code, body = get(http.predict_handler, train="12301", date=_running_date(), live="1")
    assert code == 200 and "live" not in body and body["mode"] == "pre-departure"


def test_prediction_reports_conditions_for_the_scene(table, fake_weather):
    code, body = get(http.predict_handler, train="12301", date=TODAY)
    c = body["conditions"]
    assert code == 200 and c["phase"] in ("before", "running", "arrived")
    assert c["visibility_m"] > 0 and c["near"] and 20 < c["lat"] < 30
