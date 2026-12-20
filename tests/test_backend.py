"""Backend tests with mocked AWS (moto) and a fake weather API. No network needed.

    pip install pytest moto boto3 strands-agents
    pytest -q tests
"""
import io
import json
import os
import sys
import urllib.error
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
    # 12301 reaches Kanpur the morning after it leaves Howrah: pick a day after one it runs on.
    day = next((_today + timedelta(days=k)).isoformat() for k in range(3)
               if (_today + timedelta(days=k - 1)).strftime("%a") not in ("Fri", "Sun"))
    code, body = get(http.journey_handler, **{"from": "CNB", "to": "NDLS", "date": day})
    assert code == 200, body
    nums = [t["number"] for t in body["trains"]]
    assert "12301" in nums and len(nums) >= 5
    for t in body["trains"]:
        assert t["from"]["code"] == "CNB" and t["to"]["code"] == "NDLS"
        assert t["from"]["likely"] <= t["to"]["likely"]
        assert t["from"]["likely"][:10] == day or t["from"]["scheduled"][:10] == day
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


def _leg(number, name, a, dep, b, arr, minutes, day="2026-12-20"):
    return {"train": {"number": number, "name": name, "classes": ["3A"]}, "durationMinutes": minutes,
            "from": {"code": a, "name": a, "departure": dep, "date": day},
            "to": {"code": b, "name": b, "arrival": arr, "date": day}}


# NDLS to CNB: the Vande Bharat direct in 4 h 8 min, and a change at Aligarh taking 8 h 40 min.
PLAN = {"data": {"segments": [{"plan": {
    "direct": [_leg("22436", "New Delhi - Varanasi Vande Bharat Express", "NDLS", "06:00", "CNB", "10:08", 248)],
    "itineraries": [{"legs": [_leg("12001", "Shatabdi", "NDLS", "06:00", "ALJN", "07:30", 90),
                              _leg("12002", "Shatabdi", "ALJN", "09:00", "CNB", "14:40", 340)],
                     "transfers": [{"station": {"code": "ALJN", "name": "Aligarh"}, "waitMinutes": 90, "risk": "safe"}],
                     "totalDurationMinutes": 520}],
}}]}}


class FakeRailRadar(rr.RailRadar):
    def __init__(self, tmp_path):
        super().__init__("test", rr.LocalStore(tmp_path))
        self.calls = []

    def _request(self, path, params=None, body=None):
        self.calls.append(path)
        if path == "/v1/journeys/plan":
            return PLAN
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


def test_fog_speed_rules():
    from fogeta.engine import SCENARIOS, FogParams
    p = FogParams()
    assert p.cap(600) is None and p.cap(600, automatic=True) is None
    assert p.cap(300) == p.cap(300, automatic=True) == 75  # SR 3.61/4 with a fog safe device
    assert p.cap(150) == 75 and 30 < p.cap(150, automatic=True) < 75  # some double yellows
    assert p.cap(40) == p.cap(40, automatic=True) == 25
    for auto in (False, True):
        for vis in (40, 100, 300):
            o, lk, pe = (SCENARIOS[s].cap(vis, auto) for s in ("optimistic", "likely", "pessimistic"))
            assert o >= lk >= pe


def test_automatic_sections():
    from fogeta.signalling import automatic_hops
    from fogeta.timetable import load_train

    def km(number):
        pts = load_train(number).points
        return sum(b.km - a.km for a, b, auto in zip(pts, pts[1:], automatic_hops(pts)) if auto)
    assert km("12301") == pytest.approx(763, abs=2) == km("12302")  # Ghaziabad to Pt. DDU, both ways
    assert km("12004") == pytest.approx(483, abs=2)  # Ghaziabad to Kanpur to Lucknow (ends at LJN)
    assert km("12555") == pytest.approx(483, abs=2)  # the same line, via LKO
    assert km("12002") == 0  # Delhi to Bhopal: no published source, so treated as absolute block

    # Same stations, longer way round: not this line
    pts = load_train("12301").points
    for p in pts:
        p.km *= 1.2
    assert not any(automatic_hops(pts))


def test_record_actuals_fills_only_observed_arrivals(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import record_actuals as ra
    monkeypatch.setattr(ra, "RAW", tmp_path)

    class Client:
        calls = 0

        def _request(self, path, params):
            Client.calls += 1
            seen = "observed" if "12301" in path else "predicted"
            return {"data": {"status": "completed", "route": [
                {"stationCode": "NDLS", "provenance": seen, "actualArrival": "2026-12-19T10:13:53+05:30"}]}}
    row = lambda n, **k: {"train": n, "origin_date": "2026-12-18", "destination": "NDLS", "recorded_at": "2026-12-19T00:45",
                          "scheduled_arrival": "2026-12-19T10:05", "actual_arrival": "", **k}
    rows = [row("12301"), row("12301"), row("12309"), row("12313", actual_arrival="2026-12-19T09:00"),
            row("12393", scheduled_arrival="2026-12-20T09:00")]
    assert ra.fill(rows, Client(), 5, datetime(2026, 12, 19, 14, 0)) == 2 == Client.calls
    assert [r["actual_arrival"] for r in rows] == ["2026-12-19T10:13"] * 2 + ["", "2026-12-19T09:00", ""]
    assert ra.scored(rows) == [rows[1]]  # the last forecast, on today's timetable
    old = row("12301", scheduled_arrival="2026-12-19T09:55", actual_arrival="2026-12-19T10:13")
    assert ra.scored([old]) == []


def test_journey_hides_connections_slower_than_going_direct(fake_rr, table, fake_weather):
    code, body = get(http.journey_handler, **{"from": "NDLS", "to": "CNB", "date": TODAY})
    assert code == 200, body
    assert any(o["number"] == "22436" for o in body["others"])
    assert body["connections"] == [] and body["connections_hidden"] == 1


def _option(minutes, transfers=1):
    arrive = f"2026-12-2{1 + minutes // 1440}T{minutes % 1440 // 60:02d}:{minutes % 60:02d}"
    legs = [{"number": "99999", "name": "x", "from": {"code": "A", "time": f"2026-12-20T0{i}:00"},
             "to": {"code": "B", "time": arrive}} for i in range(transfers + 1)]
    return {"legs": legs, "minutes": minutes, "transfers": [{"code": "B", "wait_min": 60}] * transfers}


def test_a_connection_must_save_real_time():
    fast, close = _option(600), _option(1150)
    kept, hidden = service._worth_changing(None, [fast, close], direct_min=1200)
    assert kept == [fast] and hidden == 1  # 10 h vs 20 h direct: worth it; 19 h 10 min: not
    kept, _ = service._worth_changing(None, [_option(2000)], direct_min=None)
    assert len(kept) == 1  # no direct train at all: show it
    two = _option(500, transfers=2)
    kept, _ = service._worth_changing(None, [fast, two], direct_min=None)
    assert kept == [fast]  # a second change only to save 1 h 40 min: no
    kept, _ = service._worth_changing(None, [_option(1000), _option(1250), _option(1400)], direct_min=None)
    assert [o["minutes"] for o in kept] == [1000, 1250]  # 6 h 40 min slower than the best: left out


def test_fog_can_break_a_connection(table, fake_weather):
    # 12301 runs into dense fog overnight (fake weather), so a 20-minute change at Kanpur is at risk.
    t = service._train("12301")
    start = datetime.fromisoformat(f"{TODAY}T{t.origin_dep_hhmm}")
    at = lambda code, key: (start + timedelta(minutes=getattr(t.points[t.index_of(code)], key))).isoformat(timespec="minutes")
    option = {"legs": [
        {"number": "12301", "name": "Rajdhani", "from": {"code": "HWH", "time": at("HWH", "sched_dep")},
         "to": {"code": "CNB", "time": at("CNB", "sched_arr")}},
        {"number": "99999", "name": "Onward", "from": {"code": "CNB", "time": None}, "to": {"code": "LKO", "time": None}},
    ], "transfers": [{"code": "CNB", "wait_min": 20}], "minutes": 900}
    service._fog_check(service.corrected(fc.OpenMeteoProvider()), option)
    assert option["legs"][0]["fog"]["to"]["delay_min"]["likely"] > 0
    assert option["transfers"][0]["fog"]["status"] in ("missed", "tight")
    assert option["legs"][1]["fog"] is None  # no timetable for it: no guess


def test_journey_still_lists_trains_when_the_weather_is_down(fake_rr, table, monkeypatch):
    def refuse(url, timeout=0):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(fc.urllib.request, "urlopen", refuse)
    code, body = get(http.journey_handler, **{"from": "NDLS", "to": "CNB", "date": TODAY})
    assert code == 200, body
    assert body["trains"] == [] and any(o["number"] == "22436" for o in body["others"])
    assert "timetable times" in body["others_note"]


def _dep(number, code, origin=TODAY):
    t = service._train(number)
    start = datetime.fromisoformat(f"{origin}T{t.origin_dep_hhmm}")
    return (start + timedelta(minutes=t.points[t.index_of(code)].sched_dep)).isoformat(timespec="minutes")


def _runs(number):
    """A recent origin date this bundled train runs on."""
    t = service._train(number)
    for back in range(0, 3):
        d = (datetime.fromisoformat(TODAY) - timedelta(days=back)).date()
        if t.runs_on(d):
            return d.isoformat()


def test_trip_says_whether_you_make_the_change(table, fake_weather):
    # Prayagraj to Kanpur on the Howrah Rajdhani, then Kanpur to New Delhi on 12313, 35 min later
    # by the timetable, with dense fog overnight (fake weather).
    o1 = _runs("12301")
    first = f"12301.PRYJ.CNB.{_dep('12301', 'PRYJ', o1)}"
    t2 = service._train("12313")
    arr = datetime.fromisoformat(_dep("12301", "CNB", o1))
    o2 = (arr + timedelta(minutes=35) - timedelta(minutes=t2.points[t2.index_of("CNB")].sched_dep)).date().isoformat()
    second = f"12313.CNB.NDLS.{_dep('12313', 'CNB', o2)}"
    code, body = get(http.trip_handler, legs=f"{first}~{second}")
    assert code == 200, body
    [c] = body["changes"]
    assert c["at"]["code"] == "CNB" and 0 <= c["chance"] <= 1
    assert c["status"] == ("safe" if c["chance"] >= 0.9 else "tight" if c["chance"] >= 0.5 else "miss")
    assert [l["number"] for l in body["legs"]] == ["12301", "12313"]


def test_trip_legs_must_join_up(table, fake_weather):
    o1 = _runs("12301")
    # The second train leaves from Howrah, nowhere near Kanpur where the first one arrives.
    code, body = get(http.trip_handler, legs=f"12301.PRYJ.CNB.{_dep('12301', 'PRYJ', o1)}~12301.HWH.ASN.{_dep('12301', 'HWH', o1)}")
    assert code == 400 and "same town" in body["error"]  # Prayagraj is ~190 km from Kanpur


def test_chance_of_making_a_change():
    at = lambda h, m: f"2026-12-20T{h:02d}:{m:02d}"
    on_time = {"earliest": at(4, 45), "likely": at(4, 45), "latest": at(4, 45)}
    leaves = {"earliest": at(5, 20), "likely": at(5, 20), "latest": at(5, 20)}
    assert service._chance(on_time, leaves) == 1.0  # 35 min to spare, no fog
    foggy = {"earliest": at(4, 50), "likely": at(5, 30), "latest": at(6, 40)}
    assert service._chance(foggy, leaves) < 0.1  # likely arrives after it's gone
    some = {"earliest": at(4, 45), "likely": at(4, 55), "latest": at(5, 30)}
    assert 0.3 < service._chance(some, leaves) < 0.95


def test_next_trains_you_could_still_catch(fake_rr):
    after = datetime(2026, 12, 20, 5, 0)
    found = service._next_trains("NDLS", "CNB", after, after + timedelta(hours=2), skip="12313")
    assert [f["number"] for f in found] == ["22436"]  # leaves 06:00, after 05:00 + 15 min
    assert not found[0]["safe"]  # but before the worst case (07:00) + 15 min
    assert found[0]["leg"] == "22436.NDLS.CNB.2026-12-20T06:00"


# ---------- connection alerts ----------

from fogeta import alerts  # noqa: E402
from api import watch as watch_mod  # noqa: E402


def test_change_time_depends_on_station_and_pace():
    assert alerts.change_time("KSJ") == (8, 15, 30)
    assert alerts.change_time("CNB") == (10, 20, 40)  # a big junction takes longer
    assert alerts.change_time("CNB", "luggage")[1] > alerts.change_time("CNB", "quick")[1]


def test_silent_train_could_be_later():
    stop = {"scheduled": "2026-12-20T04:00", "earliest": "2026-12-20T04:10", "likely": "2026-12-20T04:20",
            "latest": "2026-12-20T04:40", "delay_min": {"low": 10, "likely": 20, "high": 40}}
    now = datetime(2026, 12, 20, 3, 0)
    assert alerts.confidence(alerts.silence("2026-12-20T02:55", now)) == "observed"
    assert alerts.widen(stop, 5) is stop  # fresh: nothing changes
    silent = alerts.silence("2026-12-20T02:15", now)
    assert silent == 45 and alerts.confidence(silent) == "patchy"
    w = alerts.widen(stop, silent)
    assert w["earliest"] == stop["earliest"]  # it can't have gained time
    assert w["latest"] == "2026-12-20T05:10" and w["likely"] == "2026-12-20T04:30"
    assert w["delay_min"]["high"] == 70
    assert alerts.confidence(None) == "forecast"


def test_alert_only_on_trustworthy_readings():
    # Patchy data, far from the change: one bad reading isn't enough...
    s, a = alerts.decide(None, 0.5, "patchy", 180)
    assert a is None and s["level"] == "ok" and s["pending"] == "at_risk"
    # ...a second one confirms it.
    s, a = alerts.decide(s, 0.55, "patchy", 170)
    assert a == "at_risk"
    # Same level again: no repeat.
    s, a = alerts.decide(s, 0.6, "observed", 160)
    assert a is None
    # Wobbling just above the threshold doesn't send "back on track"...
    s, a = alerts.decide(s, 0.75, "observed", 150)
    assert a is None and s["level"] == "at_risk"
    # ...a clear recovery does, once.
    s, a = alerts.decide(s, 0.9, "observed", 140)
    assert a == "recovered"
    s, a = alerts.decide(s, 0.95, "observed", 130)
    assert a is None


def test_alert_at_once_when_sure_or_short_of_time():
    assert alerts.decide(None, 0.5, "observed", 120)[1] == "at_risk"  # fresh GPS position, near the change
    assert alerts.decide(None, 0.5, "observed", 400)[1] is None       # ...but far out it waits for a second reading
    assert alerts.decide(None, 0.5, "forecast", 40)[1] == "at_risk"   # no time to wait
    assert alerts.decide(None, 0.05, "patchy", 300)[1] == "likely_miss"  # hopeless either way
    s, a = alerts.decide(None, 0.5, "observed", 150)
    assert alerts.decide(s, 0.2, "observed", 140)[1] == "likely_miss"  # it got worse


def _trip_legs():
    o1 = _runs("12301")
    first = f"12301.PRYJ.CNB.{_dep('12301', 'PRYJ', o1)}"
    t2 = service._train("12313")
    arr = datetime.fromisoformat(_dep("12301", "CNB", o1))
    o2 = (arr + timedelta(minutes=35) - timedelta(minutes=t2.points[t2.index_of("CNB")].sched_dep)).date().isoformat()
    return f"{first}~12313.CNB.NDLS.{_dep('12313', 'CNB', o2)}"


class RecordingNotifier(watch_mod.LogNotifier):
    def __init__(self):
        self.sent = []

    def send(self, w, alert):
        self.sent.append(alert)


def test_watch_alerts_once_and_keeps_readings(table, fake_weather, tmp_path):
    store, note = watch_mod.LocalWatchStore(tmp_path), RecordingNotifier()
    provider = service.corrected(fc.OpenMeteoProvider())
    legs = _trip_legs()
    w = watch_mod.create_watch(provider, store, note, legs, "luggage")
    assert store.get(w["id"])["trip"]["changes"][0]["change_min"] == [14, 30, 55]  # CNB, with luggage
    assert len(w["readings"]) == 1 and [x["id"] for x in store.active()] == [w["id"]]
    first = len(note.sent)
    # Not due yet: nothing rechecked.
    assert watch_mod.check_watch(provider, store, note, w)["last_check"] == w["last_check"]
    soon = datetime.fromisoformat(legs.split(".")[3].split("~")[0]) - timedelta(hours=1)  # an hour before the first train
    w = watch_mod.check_watch(provider, store, note, w, now=soon, force=True)
    assert len(w["readings"]) == 2
    kinds = [a["kind"] for a in note.sent]
    assert len(kinds) == len(set(kinds))  # never the same alert twice
    assert len(note.sent) >= first and len(w["alerts"]) == len(note.sent)
    watch_mod.stop_watch(store, note, w["id"])
    assert store.get(w["id"]) is None


def test_alert_message_names_the_next_train():
    t = {"legs": [{"number": "12301", "name": "Rajdhani"}, {"number": "12313", "name": "Sealdah Rajdhani"}],
         "changes": [{"at": {"code": "CNB", "name": "Kanpur Central"}, "chance": 0.2, "confidence": "patchy", "silent_min": 40,
                      "change_min": [10, 20, 40], "likely_min": 10,
                      "arrive": {"likely": "2026-12-20T05:10", "delay_min": {"likely": 75}},
                      "depart": {"likely": "2026-12-20T05:20"},
                      "alternatives": [{"number": "12419", "name": "Gomti Exp", "safe": True,
                                        "from": {"scheduled": "2026-12-20T07:05"},
                                        "to": {"name": "New Delhi", "scheduled": "2026-12-20T12:10"}}]}]}
    m = watch_mod._message(t, 0, "likely_miss")
    assert m["title"] == "You'll probably miss 12313 at Kanpur Central"
    assert "1 h 15 min late" in m["body"] and "40 min ago" in m["body"] and "12419 Gomti Exp at 07:05" in m["body"]


def test_watch_api_on_aws(table, fake_weather, monkeypatch):
    sns = boto3.client("sns")
    monkeypatch.setenv("ALERTS_TOPIC", sns.create_topic(Name="alerts")["TopicArn"])
    event = {"requestContext": {"http": {"method": "POST"}},
             "body": json.dumps({"legs": _trip_legs(), "email": "traveller@example.com"})}
    r = http.watch_handler(event, None)
    assert r["statusCode"] == 201, r["body"]
    w = json.loads(r["body"])
    assert w["email"] and "subscription" not in w
    subs = sns.list_subscriptions()["Subscriptions"]
    assert len(subs) == 1 and subs[0]["Endpoint"] == "traveller@example.com"
    code, body = get(http.watch_handler, id=w["id"])
    assert code == 200 and body["id"] == w["id"]
    assert http.watch_tick({}, None)["checked"] == 0  # just checked
    r = http.watch_handler({"requestContext": {"http": {"method": "DELETE"}}, "queryStringParameters": {"id": w["id"]}}, None)
    assert r["statusCode"] == 200
    assert get(http.watch_handler, id=w["id"])[0] == 404


# ---------- restarting from the last station really seen ----------

def _position(train, start, seen, station, **k):
    at = {p.code: p for p in train.points}
    iso = lambda m: (start + timedelta(minutes=m)).isoformat(timespec="minutes")
    return {"status": "running", "station": station, "where": "departed", "delay_min": 5, "updated": None,
            "seen": [{"code": c, "observed": ok,
                      "arr": None if a is None else iso(at[c].sched_arr + a),
                      "dep": None if d is None else iso(at[c].sched_dep + d)} for c, a, d, ok in seen], **k}


def test_forecast_restarts_from_the_last_observed_departure():
    from fogeta.progress import last_observed
    from fogeta.timetable import load_train
    t, start = load_train("12424"), datetime(2026, 12, 18, 16, 20)
    find = lambda seen, station="DDU", **k: last_observed(t, start, _position(t, start, seen, station, **k))
    a = find([("CNB", 5, 14, True), ("PRYJ", 8, 30, True), ("DDU", 40, 40, False)])
    assert (a.code, a.late_min) == ("PRYJ", 30)  # DDU is only RailRadar's estimate
    assert find([("CNB", 5, 14, True), ("PRYJ", 8, None, True)]).code == "CNB"  # never seen leaving PRYJ
    still = find([("CNB", 5, 14, True), ("PRYJ", 8, None, True)], station="PRYJ", where="at-station",
                 updated="2026-12-19T00:10")
    assert still.code == "PRYJ" and still.left == datetime(2026, 12, 19, 0, 10)  # standing there now
    assert find([("CNB", 5, 14, False)]) is None
    # Reported standing at a later station, though not marked observed: newer than PRYJ.
    here = find([("PRYJ", 8, 30, True), ("DDU", 101, 110, False)], where="at-station", updated="2026-12-19T03:05")
    assert here.code == "DDU" and here.left == datetime(2026, 12, 19, 3, 5)


def test_early_delays_read_as_early():
    from fogeta.cli import fmt_delay
    assert [fmt_delay(m) for m in (-24, -3, 24, 240, -75)] == ["24m early", "on time", "24m late", "4h00m late", "1h15m early"]


def test_ranges_grow_with_time_since_last_seen(table, fake_weather):
    from fogeta.spread import usual_error
    widths = [usual_error(h)[1] - usual_error(h)[0] for h in (0, 0.5, 2, 5, 10, 40)]
    assert widths[0] == 0 and widths == sorted(widths)
    code, body = get(http.predict_handler, train="12301", date=TODAY, at="CNB", late="95")
    ahead = [x for x in body["stops"] if not x.get("passed")]
    assert ahead[0]["delay_min"] == {"likely": 95, "low": 95, "high": 95}  # where it is now: no doubt
    for x in ahead:
        assert x["earliest"] <= x["likely"] <= x["latest"]
    assert ahead[-1]["delay_min"]["high"] - ahead[-1]["delay_min"]["likely"] >= 70


def test_live_forecast_recalculates_as_stations_pass(fake_rr, table, fake_weather, monkeypatch):
    t = service._train("12301")
    day = _running_date()
    start = datetime.fromisoformat(f"{day}T{t.origin_dep_hhmm}")
    seen = [("GAYA", 0, 20, True)]
    cnb = (start + timedelta(minutes=t.points[t.index_of("CNB")].sched_arr + 200)).isoformat(timespec="minutes")

    def forecast():
        monkeypatch.setattr(service, "live_position", lambda *a: _position(t, start, seen, "ETW", updated=cnb))
        return service.run_prediction(service.corrected(fc.OpenMeteoProvider()), "12301", day, live=True)
    first = forecast()
    assert first["inputs"]["at"] == "GAYA" and first["inputs"]["late"] == 20  # not RailRadar's "5 late at ETW"
    stops = {x["code"]: x for x in first["stops"]}
    assert stops["CNB"]["passed"] and stops["CNB"]["actual"] is None and stops["CNB"]["latest"] <= cnb
    assert not stops["NDLS"].get("passed") and first["live"]["observed_station"] == "GAYA"
    seen.append(("PRYJ", 90, 100, True))
    second = forecast()
    assert second["inputs"]["at"] == "PRYJ" and second["inputs"]["late"] == 100
    late = lambda p: p["stops"][-1]["delay_min"]
    assert late(second)["likely"] > late(first)["likely"]
    assert late(second)["high"] - late(second)["likely"] < late(first)["high"] - late(first)["likely"]


def test_change_to_another_station_in_town_takes_longer():
    same = alerts.transfer_time("CNB", "CNB", 0)
    across = alerts.transfer_time("CNB", "CPA", 2.2)
    assert same == alerts.change_time("CNB")
    assert all(a > b for a, b in zip(across, same))
    assert alerts.transfer_time("CNB", "CPA", None)[1] > across[1]  # unknown distance: assume across town


def test_nearby_stations(monkeypatch):
    names = {"CNB": "Kanpur Central", "CPA": "Kanpur Anwrganj", "CPC": "Kanpur Central Goods Shed",
             "KSJ": "Kasganj", "NDLS": "New Delhi", "DLI": "Delhi Jn", "NZM": "Hazrat Nizamuddin Jn"}
    monkeypatch.setattr(service, "_all_station_names", lambda: names)
    service._station_coords.cache_clear()
    assert [s["code"] for s in service.nearby_stations("CNB")] == ["CPA"]  # not the goods shed, not Kasganj
    assert {"DLI", "NZM"} <= {s["code"] for s in service.nearby_stations("NDLS")}  # Delhi's stations don't share a name
    with pytest.raises(service.BadRequest):
        service.nearby_stations("NOPE")
