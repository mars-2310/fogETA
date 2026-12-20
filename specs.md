# FogETA: design spec

Fog delay forecasts for Indian Railways trains. Entry for **Winter Hacks** (WeMakeDevs x AWS Builder Center).

Last updated: 18 Dec 2026, 20:20 IST.

---

## 1. Hackathon constraints

| Item | Detail |
|---|---|
| Event | Winter Hacks, Event 03 of the Bharat Builds Tour (WeMakeDevs x AWS Builder Center) |
| Window | Thu 17 Dec 2026, 08:00 IST → **Sun 20 Dec 2026, midnight IST** |
| Theme | Winter and the festive season: help people through winter, or make a celebration more fun |
| Must use | AWS open-source tools (Strands Agents, SAM CLI, LocalStack) and/or AWS services (Lambda, Amplify, DynamoDB). Required to win a prize |
| Judging | Idea and impact, built on AWS, design and usability, execution (it works), 3-minute demo video. No live demo |
| Submit | Repo, writeup, demo video under 3 minutes |
| Eligibility | Students in India, 18+, verified on AWS Builder Center (can be done after submitting) |
| Extra | Top 10 students from top projects skip Amazon's screening for an internship or full-time interview (2027/2028 grads) |

---

## 2. The idea and why we chose it

**Problem:** every winter, dense fog across the north Indian plains makes trains run hours late. Passengers find out only once the train is already late, and can't plan when to leave for the station or whether to switch trains.

**FogETA:** predicts how late a train will run because of fog **before it leaves**, stop by stop, and updates the prediction while it's running, the way a maps app recalculates your arrival time.

**How we got here (decisions in order):**
1. Started from the hackathon's listed ideas. Combined "fog-aware commute" and "clean-air window" into one app.
2. **Dropped it:** Google Maps already shows hyperlocal AQI in India (NAQI-aligned, sensor-based) and in-navigation fog alerts. We'd be a weaker copy.
3. Brainstormed ideas a big consumer app wouldn't build. Shortlisted: cold-night outreach router, fog train-delay forecaster, garbage-burning reporter, wedding guest logistics.
4. **Chose the fog train-delay forecaster** (gut call, and nobody forecasts tomorrow's train delay).
5. **Dropped "learn delays from history"** because no usable winter delay data exists:
   - The IIT Kharagpur nationwide dataset (RSTGCN, 2025) covers September 2024 only and isn't released.
   - The 2016–18 Mughalsarai dataset isn't in its GitHub repo.
   - Sites with running history (runningstatus.in etc.) block automated access. **We don't scrape them.**
6. **Rebuilt it as a simulation:** "where the train will be when the fog is." No historical data needed, and every minute of delay is explainable.

**Name:** FogETA (Fog + ETA). Say it "Fog-E-T-A" in the demo. Considered: Kohra, Kitni Der, Fogcast, Dhundla.

---

## 3. How the forecast works

1. **Where the train will be, and when.** The timetable lists every station the train passes (not just stops), giving a position-over-time trace. Passing times are smoothed by distance between commercial stops (the source rounds to the minute).
2. **What the fog will be there, then.** Walk the route in 5 km steps. At each step, look up forecast visibility at the place and the time the train will *actually* be there (not the scheduled time).
3. **Fog slows the train.** Speed is capped by the fog working rules for the section's signalling when the cap is below the scheduled average speed.
4. **Knock-on effects.** A late train reaches later stretches later, which may mean thicker fog, or fog that has lifted.
5. **Recovery.** In clear weather, a late train claws back a share of scheduled running time (timetable slack).
6. **Stops.** A late train still dwells a minimum time; an early train never leaves before schedule.
7. **A range, not one number.** Three parameter sets give optimistic / likely / pessimistic.
8. **Live updates.** The user enters the station the train is at and how late it is (from NTES or Where is my Train); the simulation restarts from there. Like a maps app rerouting.

### Parameters

The limits for 75, 60, 50 and 30 km/h and the 180 m threshold are Northern Railway rules (SR 3.61/4 and GR 3.61); the rest are assumptions to calibrate. See the README for sources.

| Parameter | Optimistic | Likely | Pessimistic |
|---|---|---|---|
| Fog safe device working | yes | yes | no |
| Absolute block, < 500 m | 75 km/h | 75 km/h | 50 km/h |
| Automatic block, < 500 m | 75 km/h | 75 km/h | 60 km/h |
| Automatic block, < 180 m: share run on double yellow (30 km/h) | 10% | 25% | 50% |
| Any section, < 50 m | 35 km/h | 25 km/h | 15 km/h |
| Forecast visibility multiplier | ×1.4 | ×1.0 | ×0.7 |
| Recovery when late (share of running time) | 7% | 5% | 3% |
| Minimum dwell when late | 2 min | 2 min | 2 min |

### Known limits (say these in the writeup)

- Models **fog slowdowns only**. A late incoming rake, congestion, crossings and breakdowns aren't modelled, so treat results as the fog share of the delay.
- Forecast visibility is coarse (~25 km grid), and fog is hard to forecast. Hence the range.
- Timetables are a snapshot from RailRadar (refresh with `scripts/fetch_timetables.py`); temporary diversions or rescheduling on the day aren't seen.
- Trains are only forecast on days they run (12301 not on Sundays, 12302 not on Fridays).
- Positions are **estimates, not live tracking**. The app says so.

### Validation plan

Each night this weekend, forecast 3–4 trains before departure, record their actual arrival delays from NTES, compare, and tune the speed caps. Put the comparison in the writeup; real-world validation is rare in hackathon entries.

---

## 4. Data

| Data | Source | Notes |
|---|---|---|
| Timetables, station coordinates | RailRadar API (`GET /v1/trains/{number}`), fetched 18 Dec 2026 | Every passing station with times, coordinates, track distance, halts and running days. `scripts/fetch_timetables.py`; 20 requests per refresh of the free 500/month. Replaced DataMeet 2016, which was badly out of date (e.g. 12301 now leaves 16:50, stops at Asansol, reaches NDLS 10:05, runs 6 days a week; ALD→PRYJ, MGS→DDU) |
| Visibility forecast | Open-Meteo hourly `visibility` | No API key. 0.25° grid cells along the route, fetched in batches of 50, interpolated in time. `past_days=2` so long trains already running are covered |
| Any other train | RailRadar API on demand | Train list (1 req/week), station list (1 req/week), a train's schedule the first time it's opened (1 req, kept 30 days), trains between stations (1 req per search, kept a day). Shared store: DynamoDB / local files. Free plan 500 req/month; past that, saved trains keep working and new ones show "try later" |
| Live visibility | Aviation Weather Center METAR API (aviationweather.gov) | Free, no key. ~35 airports in the plains, every 30-60 min. Corrects the forecast near the route (see `observed.py`). Shared in DynamoDB on AWS, refreshed every 15 min |
| Air quality (not used now) | Open-Meteo air-quality API (CAMS) | From the dropped AQI idea |
| Live position | Typed in by the user | No scraping. No public NTES or PNR API |

**Covered trains (20):** 12301/12302 and 12313/12314 (Howrah and Sealdah Rajdhani), 12309/12310 (Patna Rajdhani), 12423/12424 (Dibrugarh Rajdhani), 12001/12002 (Bhopal Shatabdi), 12003/12004 (Lucknow Swarna Shatabdi), 12393/12394 (Sampoorna Kranti), 12397/12398 (Mahabodhi), 12555/12556 (Gorakhdham), 12559/12560 (Shiv Ganga). 58 stops served.

---

## 5. Architecture

```
                 ┌────────────────────────── AWS ──────────────────────────┐
 Browser ──────▶ │ Amplify Hosting (React app)                             │
   │             │                                                         │
   ├── GET ────▶ │ API Gateway (HTTP API)                                  │
   │             │   /trains    → TrainsFunction   (Lambda, Python 3.12)   │
   │             │   /stations  → StationsFunction                         │
   │             │   /predict   → PredictFunction ─┐                       │
   │             │   /journey   → JourneyFunction ─┼─▶ DynamoDB forecast   │
   │             │                                 │    cache (TTL) ──▶ Open-Meteo
   └── POST ───▶ │ Function URL → AgentFunction ───┘                       │
                 │   Strands Agent on Amazon Bedrock                       │
                 └─────────────────────────────────────────────────────────┘
```

- **Infrastructure as code:** AWS SAM (`template.yaml`), deploy with `sam build` and `sam deploy --guided`.
- **Forecast cache:** one DynamoDB item per grid cell; fresh for 1 hour, expires after 6 hours (TTL).
- **Agent on a function URL**, not API Gateway, because agent replies can exceed API Gateway's 30-second limit. The template adds the `lambda:InvokeFunction` permission that public function URLs need since October 2025.
- **Model:** default `global.anthropic.claude-sonnet-4-6` (enable in the Bedrock console first; overridable with `ModelId` and `BedrockRegion`).
- **Local development:** `dev_server.py` serves the same API with a shared in-memory forecast cache (1-hour refresh) and a `--scenario-fog` offline test night.

### Stack decisions

| Decision | Choice | Why |
|---|---|---|
| Backend language | **Python** | Kept after considering a Bun/TypeScript rewrite. The simulation takes 1–4 ms per train, so the language isn't the bottleneck; waiting for the forecast and Lambda cold starts are |
| Frontend | **React + TypeScript + Vite**, React Router | Replaced the first plain HTML/JS version |
| Package manager / dev runner | **Bun** | Fast installs and dev server |
| Fonts | Self-hosted (@fontsource, Latin subsets only) | Faster first load than Google Fonts |
| Agent | Strands Agents (Python SDK) | Counts as an AWS open-source tool for judging |

### Speed levers (not yet done, pick as needed)

1. Refresh forecasts for all covered routes hourly on a schedule (EventBridge), so no user waits for Open-Meteo.
2. Give the prediction Lambdas their own small package; they currently ship the agent's ~83 MB of libraries and cold-start slower.

---

## 6. API

| Endpoint | Purpose |
|---|---|
| `GET /trains?q=` | Covered trains: number, name, origin, destination, departure, duration, stops |
| `GET /stations?q=` | Stations covered trains stop at, most-served first |
| `GET /predict?train=&date=[&at=&late=][&dep=]` | Stop-by-stop forecast with likely time and range, plus fog sections (minutes added, km in fog, time window, worst visibility). `date` = the day the train leaves its **origin**. `at` + `late` = live update |
| `GET /journey?from=&to=&date=` | Every covered train that stops at `from` and later at `to`, leaving `from` on `date`, with fog-adjusted departure and arrival. Works out each train's origin date |
| `POST {agent url}` `{"question", "history"}` | Plain-language assistant. Tools: `find_trains`, `predict_delay` |

Errors: 400 with a message for bad input (uncovered train, station not on route, bad date, date outside the window of two days ago to two days ahead); 502 when the weather service is down.

**Assistant rules:** always takes numbers from `predict_delay`, never estimates. Advises when to leave for the station using the **earliest** time in the range (a missed train is worse than waiting) and tells users to check NTES. Mentions once that only fog is modelled.

---

## 7. App design

### Visual identity

- **Indian station name board:** yellow `#f2c230` with black lettering and a thick black rule. Used for the header and key labels.
- **Fog:** cool greys for the page (`#dde2e5`, `#f1f3f4`), slate ink `#1f2a30`.
- **Late** in maroon `#8a2433`, **on time** in green `#2e6a4c`.
- **Type:** Barlow Condensed (signage-like) for headings and times; Noto Sans for body text.
- **The one bold element:** hazy, slowly drifting fog bands drawn over the track on stretches where fog slows the train. Motion turns off with reduced-motion settings.

### Screens

**Home: two search tabs**
- *Train number or name:* type a number, name or station; filterable list of covered trains.
- *From one station to another:* From and To with suggestions, a swap button, Today or Tomorrow, then "Compare trains". Shortcuts for busy fog-belt routes (Kanpur → New Delhi, New Delhi → Patna, Allahabad → New Delhi, New Delhi → Lucknow).

**Journey results**
- Header: route, and how many trains are still to leave.
- One row per train: number, name, leaves (likely time, scheduled, delay), reaches (likely, scheduled, delay), time on board, arrival range.
- Sort by departure or likely arrival.
- Badge "Likely to get you there first" on the fastest train you can still catch.
- Trains that already left are hidden behind "Show the N trains that already left".
- Empty states: no train on this route (offer the reverse direction); all trains have left (offer tomorrow).

**Train page**
- Header: number, name, "About 3 h 51 min late into New Delhi", most likely arrival and range (uses your destination when you came from a journey search).
- Run picker: left yesterday / today / tomorrow (and two days ago for trains over 24 hours). Defaults to a run that's probably still on the way.
- "Now" panel: not left yet / probably between X and Y / probably arrived. Says it's an estimate, not live tracking.
- Timeline: predicted time, scheduled time and day label per stop; delay and range; yellow "train is probably here" marker; fog bands between stops.
- Your trip: "You board" and "You get off" tags, other stops dimmed. Fog **before** your boarding stop stays bright, because it's what makes your train late.
- "Know where the train is?" form: station + minutes late → live update, with a banner and "Back to the full forecast".

### Copy principles

Plain verbs, sentence case, from the passenger's point of view. Errors say what happened and what to do. Always clear that positions are estimates.

### Accessibility

Visible keyboard focus, focus moves to content on page change, live regions for status and result counts, reduced motion respected, tested at 390 px mobile width.

---

## 8. Explicitly out of scope

- **Scraping** NTES, runningstatus.in or similar. They block automated access.
- **PNR status.** No public PNR API. Journey search plus the train page covers most of the need.
- **Live GPS tracking.** Positions are estimated.
- **Non-fog delay causes.**

---

## 9. Status

| Part | Status |
|---|---|
| Simulation engine + CLI | Built. Tested on the offline fog night; clear weather gives zero delay on all 20 trains |
| Backend API + DynamoDB cache + agent | Built. 19 offline tests pass (mocked AWS and weather) |
| SAM template | Valid against the current CloudFormation schema |
| React app | Built, type-checks; tested in a headless browser on desktop and mobile with the test fog night |
| Real Open-Meteo forecast | Works (~3 s for a new route). On 18 Dec it badly missed fog forming at Varanasi, Lucknow and Patna, so it's now corrected with live airport reports |
| Validation | 18 Dec forecasts for all 20 trains saved in `validation/`; actual arrivals to fill in from NTES |
| AWS deploy + Bedrock call | **Not yet done** |

## 10. Next steps

1. Run with tonight's real forecast; check the numbers look sane.
2. Start validation: predict 3–4 trains tonight, record actual delays tomorrow.
3. Deploy to AWS early Saturday (Bedrock model access first). Set a budget alert.
4. Host the app on Amplify (`VITE_API_BASE` = `ApiUrl`, SPA rewrite rule in the README).
5. Optional: hourly forecast refresh, lighter prediction Lambdas, assistant chat in the app.
6. Writeup with the validation table, then the demo video by Sunday 20:00. Submit by Sunday 22:00.

### Open design questions

- Who is the primary user: a passenger, someone picking a passenger up, or an operator watching many trains?
- Should the assistant appear in the app, and where?
- Alerts ("your train is now likely 3 h late, leave at 08:30")?
- What's the one five-second moment in the demo video?
