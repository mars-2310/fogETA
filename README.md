# FogETA: fog delay forecasts for Indian Railways

Predicts how late a train will run because of fog, **before it leaves**, and updates the
prediction while it's running, the way a maps app recalculates your arrival time.

## How it works

1. **Where the train will be, and when.** The current timetable (from the RailRadar API) lists
   every station the train passes with its track distance, so we know where it should be at any
   moment of the run, and which days it runs.
2. **What the fog will be like there, at that moment.** We look up the hourly visibility
   forecast (Open-Meteo) at each 5 km step, at the time the train will *actually* be there.
   **Corrected with live airport readings.** Weather models are poor at fog (on 18 Dec at 20:30
   Varanasi airport measured 800 m while the forecast said 6.4 km), so we compare the forecast with
   the visibility airports along the route are actually reporting (METARs, every 30-60 min) and
   correct it nearby: fully close to an airport, fading out by ~150 km, carried through the night
   and dropped by late morning when fog lifts.
3. **How much the fog slows it.** In fog, speed is capped by visibility band. Railway rules allow
   at most 75 km/h in fog with fog devices; in dense fog trains run much slower.
4. **Knock-on effects.** A train that falls behind reaches the next stretch later, which may mean
   thicker fog, or fog that has already lifted. In clear weather a late train makes up some time.
5. **A range, not one number.** Optimistic, likely and pessimistic parameter sets give a band
   ("3h20m–5h10m late") instead of false precision.
6. **Live updates.** Tell it where the train is now and how late it is (from NTES or Where is my
   Train), and it recalculates the rest of the route.

## Web app

React + TypeScript (Vite), managed with Bun. Two ways to search:

- **By train:** number, name or a station on its route. Opens a stop-by-stop timeline with
  predicted times, where fog slows the train, and where it probably is now. If you know where it
  actually is (from NTES or Where is my Train), enter it to update the rest of the forecast.
- **By journey:** from one station to another, today or tomorrow. Compares every covered train on
  that route with fog-adjusted departure and arrival, marks the one likely to get you there first,
  and tucks away trains that have already left.

Positions and times are estimates from the timetable and fog forecast, not live tracking, and the
app says so. There's no PNR lookup: Indian Railways has no public PNR API.

### Run it locally

Two terminals:

```bash
# 1. API (Python 3.10+, nothing to install)
python dev_server.py                 # real Open-Meteo forecast
python dev_server.py --scenario-fog  # or: offline test fog night

# 2. Web app
cd frontend
bun install
bun run dev                          # http://localhost:5173, forwards /api to the API
```

Or build once and let the API server serve it all on http://localhost:8000:

```bash
cd frontend && bun run build && cd .. && python dev_server.py
```

### Host it on AWS Amplify

1. Deploy the backend first (below) and note the `ApiUrl` output.
2. In Amplify Hosting, connect your repo, set the app root to `frontend`, the build command to
   `bun install && bun run build` (or `npm ci && npm run build`), and the output folder to `dist`.
3. Add the environment variable `VITE_API_BASE` = your `ApiUrl`.
4. Add a rewrite so deep links work: source `</^[^.]+$|\.(?!(css|gif|ico|jpg|js|png|txt|svg|woff|woff2|ttf|map|json)$)([^.]+$)/>`,
   target `/index.html`, type `200 (Rewrite)`.

## Run the engine from the command line

Python 3.10+, no dependencies for the engine.

```bash
cd backend

# Live forecast (needs internet; uses Open-Meteo, no API key)
python -m fogeta.cli 12301 --date 2026-12-19

# Live update: the train is leaving Kanpur 95 minutes late
python -m fogeta.cli 12301 --date 2026-12-19 --at CNB --late 95

# Started 2 hours late from the origin
python -m fogeta.cli 12301 --date 2026-12-19 --late 120

# Plain forecast, without the live airport correction
python -m fogeta.cli 12301 --date 2026-12-19 --no-obs

# Offline test with a made-up dense-fog night (not a forecast)
python -m fogeta.cli 12301 --date 2026-12-19 --scenario-fog

# JSON for the API / frontend
python -m fogeta.cli 12301 --date 2026-12-19 --json
```

`--date` is the date the train leaves its origin. If a train's origin departure time has changed
since the timetable was published, pass `--dep HH:MM`.

## Trains included

12301/12302 and 12313/12314 (Howrah and Sealdah Rajdhani), 12309/12310 (Patna Rajdhani),
12423/12424 (Dibrugarh Rajdhani), 12001/12002 (Bhopal Shatabdi), 12003/12004 (Lucknow Swarna
Shatabdi), 12393/12394 (Sampoorna Kranti), 12397/12398 (Mahabodhi), 12555/12556 (Gorakhdham),
12559/12560 (Shiv Ganga).

**Every train in India is searchable** when a RailRadar key is set: the search covers all ~13,400
active trains, and the first time anyone opens a train its timetable is fetched (1 request) and
saved for 30 days, so everyone after gets it free. Journey search lists every direct train on the
route (1 request per search, saved for a day): full fog forecasts for saved trains, timetable times
for the rest. Fetched data stays in `.cache/railradar/store/` locally or DynamoDB on AWS, never in
the repo (RailRadar's terms allow display, not bulk redistribution). Without a key, only the 20
trains below are covered. On AWS, pass the key at deploy time:
`sam deploy --parameter-overrides RailRadarApiKey=rg_...` (stored as a NoEcho parameter).

**Live position.** When a train is running, its page asks RailRadar where it is now (GPS shared by
passengers on board; 1 request per train, kept for 10 minutes) and starts the forecast from that
station with the current delay, so only the fog still ahead is predicted. A station and delay the
user types in themselves always win. No position, no problem: the page falls back to the timetable.
Stops already passed stay on the page, with the times the train really passed them where known.

**The train scene follows the real moment.** The animated hero on a train's page is drawn for where
the train is now (or at departure, or on arrival): the sky, sun, moon and stars come from the real sun
position at that place and time, and the fog thickness from the visibility forecast there.

The 20 bundled timetables come from the [RailRadar API](https://railradar.in/docs) (free plan: 500 requests a
month; one request per train). Put your key in `.env` (git-ignored) as `RAILRADAR_API_KEY=rg_...`, then:

```bash
python scripts/fetch_timetables.py              # convert cached responses (free)
python scripts/fetch_timetables.py --refresh    # fetch all 20 again (20 requests)
python scripts/fetch_timetables.py 12XXX 12YYY  # add trains: create backend/data/trains/12XXX.json first, or pass numbers
```

Timetables change a few times a year, so refresh before a demo rather than on every request.

## Assumptions to calibrate

All of these live in `FogParams` in `backend/fogeta/engine.py`:

| Parameter | Likely | Notes |
|---|---|---|
| Speed cap, visibility < 50 m | 25 km/h | very dense fog |
| Speed cap, < 200 m | 45 km/h | dense fog |
| Speed cap, < 500 m | 75 km/h | the railway's fog speed limit |
| Speed cap, < 1000 m | 100 km/h | shallow fog |
| Recovery when late, clear weather | 5% of running time | timetable slack |
| Minimum dwell when late | 2 min | |

**Validation plan:** each night this weekend, forecast 3 to 4 trains before departure, record their
actual arrival delays from NTES, and compare. Adjust the speed caps to fit.

**Known limits:** it models fog slowdowns only. A late incoming rake, congestion, crossings and
breakdowns aren't modelled, so treat results as the fog share of the delay. Forecast visibility is
coarse (about 25 km grid) and fog is hard to forecast, which is why the output is a range.

## Data

- Timetables: [RailRadar API](https://railradar.in/docs), fetched 18 Dec 2026 (independent
  service, not affiliated with Indian Railways). Earlier versions used DataMeet's 2016 data (CC0).
- Weather: [Open-Meteo](https://open-meteo.com) hourly visibility forecast.
- Map tiles: Esri World Dark Gray and World Imagery, and OpenStreetMap (no keys; credited on the map).
- Live visibility: airport METAR reports from the [Aviation Weather Center data API](https://aviationweather.gov/data/api/)
  (free, no key), refreshed every 15 minutes.

## Checking the forecasts against reality

```bash
python scripts/record_forecasts.py      # saves today's forecasts to validation/
```

Next day, fill in each train's actual arrival (from NTES, by hand) in `validation/log.csv`.

## Deploy to AWS

What gets created (`template.yaml`, AWS SAM):

| Resource | What it does |
|---|---|
| HTTP API + `TrainsFunction` | `GET /trains?q=kanpur`: saved trains; `?number=22436`: any train (fetched if new); `GET /trains/search?q=vande`: every train in India |
| HTTP API + `PredictFunction` | `GET /predict?train=12301&date=2026-12-19[&at=CNB&late=95]` |
| HTTP API + `StationsFunction` | `GET /stations?q=kan`: stations covered trains stop at |
| HTTP API + `FogMapFunction` | `GET /fogmap?train=12301&start=2026-12-18T16:00&hours=20`: hourly corrected visibility on a grid around the route, for the map's fog heatmap |
| HTTP API + `JourneyFunction` | `GET /journey?from=CNB&to=NDLS&date=2026-12-19`: every covered train on that route, fog-adjusted |
| `ForecastTable` (DynamoDB) | caches Open-Meteo forecasts per ~25 km grid cell; fresh for 1 h, expires after 6 h |
| `AgentFunction` + function URL | `POST {"question": "..."}`: Strands agent on Amazon Bedrock with `find_trains` and `predict_delay` tools |

The agent has its own function URL rather than an API Gateway route because agent replies can
take longer than API Gateway's 30-second limit.

### Steps

1. **Install tools:** AWS CLI (run `aws configure` with your keys) and AWS SAM CLI.
2. **Turn on the model:** in the Bedrock console, in the region you'll deploy to (Mumbai,
   `ap-south-1`, is closest), request access to Anthropic Claude Sonnet 4.6. The template's
   default `ModelId` is the global inference profile `global.anthropic.claude-sonnet-4-6`. If
   your region can't use it, deploy with `--parameter-overrides BedrockRegion=us-east-1`, or
   pick another model you have access to with `ModelId=...`.
3. **Build:** `sam build`. If it complains about the Python version or a binary package,
   use `sam build --use-container` (needs Docker).
4. **Deploy:** `sam deploy --guided`. Stack name `fogeta`, region `ap-south-1`. When asked
   whether it's OK that `AgentFunction` has no authentication, answer `y`.
5. **Try it** with the URLs printed under Outputs:

```bash
curl "$API_URL/trains?q=kanpur"
curl "$API_URL/predict?train=12301&date=2026-12-19"
curl -X POST "$AGENT_URL" -H 'content-type: application/json' \
  -d '{"question": "I board 12301 at Kanpur tomorrow morning. When should I leave for the station?"}'
```

**Cost and safety:** the agent URL is public, and every question is a paid Bedrock call. Set an
AWS budget alert, and run `sam delete` once judging is over.

## Tests

```bash
pip install pytest moto boto3 strands-agents
pytest -q tests
```

They mock DynamoDB and the weather API, so they run offline.

## Layout

```
backend/fogeta/timetable.py   load a route as time-stamped points
backend/fogeta/forecast.py    Open-Meteo provider + offline test fog night
backend/fogeta/engine.py      simulation, scenarios, live updates
backend/fogeta/observed.py    live airport reports and the forecast correction
backend/fogeta/railradar.py   every train in India on demand (RailRadar client, cached)
backend/fogeta/cli.py         command line and JSON output
backend/api/service.py        input checks + prediction shared by API and agent
backend/api/http.py           Lambda handlers for /trains and /predict
backend/api/cache.py          DynamoDB forecast cache
backend/api/agent.py          Strands agent and its tools
backend/data/trains/          prepared routes
template.yaml                 AWS SAM template
scripts/prepare_trains.py     build route files from DataMeet
scripts/record_forecasts.py   save forecasts for checking against actual delays
tests/test_backend.py         offline tests
frontend/src/pages/           Home (search), Journey (compare trains), Train (timeline)
frontend/src/api.ts           typed API client
dev_server.py                 local API (+ serves the built app)
```
