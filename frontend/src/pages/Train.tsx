import { Fragment, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, type Prediction, type PredictedStop, type TrainSummary } from "../api";
import { FogMap } from "../components/FogMap";
import { trainKind } from "../components/scene";
import { CountUp, VisibilityMeter, visFraction, visibilityLabel } from "../components/graphics";
import { Delay, ErrorNote, Loading, ObservedNote, Page, place, ScenarioNote } from "../components/ui";
import { dayKey, dayLabel, delayText, duration, hhmm, istDate, isLate, parseIST, relativeDay } from "../time";

const WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];

/** Does the train leave its origin on this date (YYYY-MM-DD)? */
function runsOn(t: TrainSummary, date: string): boolean {
  return !t.run_days.length || t.run_days.includes(WEEKDAYS[new Date(`${date}T12:00:00Z`).getUTCDay()]);
}

/** Which run matters now? A run that left earlier and is probably still going, else the next one. */
function defaultRunDate(t: TrainSummary): string {
  for (const back of [2, 1]) {
    const d = istDate(-back);
    const end = parseIST(`${d}T${t.departs}`).getTime() + (t.duration_min + 8 * 60) * 60000;
    if (runsOn(t, d) && Date.now() < end) return d;
  }
  return [0, 1, 2].map(istDate).find((d) => runsOn(t, d)) ?? istDate(0);
}

function runDates(t: TrainSummary): string[] {
  const days = t.duration_min > 24 * 60 ? [-2, -1, 0, 1] : [-1, 0, 1];
  return days.map(istDate).filter((d) => runsOn(t, d));
}

type Position = { state: "before" | "between" | "after"; i: number };

function whereNow(stops: PredictedStop[]): Position {
  const now = Date.now();
  const t = stops.map((s) => parseIST(s.likely).getTime());
  if (now < t[0]) return { state: "before", i: -1 };
  if (now >= t[t.length - 1]) return { state: "after", i: t.length - 1 };
  let i = 0;
  while (i < t.length - 1 && t[i + 1] <= now) i++;
  return { state: "between", i };
}

export default function Train() {
  const { number = "" } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [train, setTrain] = useState<TrainSummary | null>(null);
  const [trainError, setTrainError] = useState("");
  const [pred, setPred] = useState<Prediction | null>(null);
  const [error, setError] = useState("");

  // Any train in India: the server fetches its timetable the first time anyone opens it.
  useEffect(() => {
    let live = true;
    setTrain(null); setTrainError("");
    api.train(number).then((t) => live && setTrain(t)).catch((e: Error) => live && setTrainError(e.message));
    return () => { live = false; };
  }, [number]);

  const date = params.get("date") ?? (train ? defaultRunDate(train) : "");
  const at = params.get("at") ?? "";
  const late = params.get("late") ?? "";
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";

  useEffect(() => {
    if (!train || !date) return;
    let live = true;
    setPred(null); setError("");
    api.predict({ train: number, date, at, late, live: at ? undefined : "1" }).then((p) => live && setPred(p)).catch((e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [train, number, date, at, late]);

  useEffect(() => { if (train) document.title = `${train.number} ${train.name}: FogETA`; }, [train]);

  const link = (changes: Record<string, string | null>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) (v === null ? p.delete(k) : p.set(k, v));
    return `/train/${number}?${p}`;
  };

  if (trainError || !train) {
    return (
      <Page density={0.4} hero={<>
        <Link className="back" to="/"><span aria-hidden="true">←</span> All trains</Link>
        <div className="hero-train"><span className="plate big">{number}</span></div>
      </>}>
        <div className="panel rise">
          {trainError ? <ErrorNote>{trainError}</ErrorNote> : <Loading>Loading the timetable…</Loading>}
        </div>
      </Page>
    );
  }

  const stops = pred?.stops ?? [];
  const target = stops.find((s) => s.code === to) ?? stops[stops.length - 1];
  const worstVis = Math.min(Infinity, ...(pred?.sections ?? []).filter((x) => x.added_min >= 5 && x.worst_visibility_m !== null).map((x) => x.worst_visibility_m!));
  const density = pred ? (Number.isFinite(worstVis) ? 0.45 + 0.55 * (1 - visFraction(worstVis)) : 0.2) : 0.5;
  const c = pred?.conditions;
  const seeing = c && `${visibilityLabel(c.visibility_m).toLowerCase()}, ${c.visibility_m >= 1000 ? `${(c.visibility_m / 1000).toFixed(1)} km` : `${c.visibility_m} m`}`;
  const kind = trainKind(train.name);
  const label = { number: train.number, name: train.name, from: train.from.name, to: train.to.name };
  const scene = c ? {
    kind, label, when: parseIST(c.time), lat: c.lat, lon: c.lon, visibility: c.visibility_m,
    note: c.phase === "running" ? `Now near ${c.near} · ${hhmm(c.time)} · ${seeing}`
      : c.phase === "before" ? `At departure from ${c.near} · ${hhmm(c.time)}, ${dayLabel(c.time)} · ${seeing} expected`
      : `On arrival at ${c.near} · ${hhmm(c.time)} · ${seeing}`,
  } : { kind, label };

  const hero = (
    <>
      <Link className="back" to={from && to ? `/journey?from=${from}&to=${to}&date=${istDate(0)}` : "/"}>
        <span aria-hidden="true">←</span> {from && to ? "Back to trains on this route" : "All trains"}
      </Link>
      <div className="hero-train">
        <span className="plate big">{number}</span>
        <h1 className="hero-title small">{train?.name ?? "\u00a0"}</h1>
      </div>
      {target ? (
        <>
          <p className="hero-eta" aria-live="polite">
            {isLate(target.delay_min.likely)
              ? <>About <span className="late-glow"><CountUp value={target.delay_min.likely} format={(n) => duration(n)} /></span> late into {target.name}</>
              : <>Likely <span className="ok-glow">on time</span> into {target.name}</>}
          </p>
          <p className="hero-sub">
            Most likely {hhmm(target.likely)} on {dayLabel(target.likely)}. It could be anywhere from {hhmm(target.earliest)} to {hhmm(target.latest)}.
          </p>
        </>
      ) : <p className="hero-eta">{error ? "No forecast right now" : "Reading the fog…"}</p>}
    </>
  );

  return (
    <Page hero={hero} density={density} scene={scene}>
      <div className="panel rise">
        {train && (
          <fieldset className="chips runs">
            <legend>Which run?</legend>
            {runDates(train).map((d) => {
              const leaves = parseIST(`${d}T${train.departs}`).getTime();
              return (
                <button key={d} type="button" aria-pressed={d === date} onClick={() => navigate(link({ date: d, at: null, late: null }))}>
                  {leaves < Date.now() ? "Left" : "Leaves"} {relativeDay(d)}<small>{dayLabel(`${d}T${train.departs}`)} {train.departs}</small>
                </button>
              );
            })}
          </fieldset>
        )}
        {error && <ErrorNote>{error}</ErrorNote>}
        {!error && !pred && <Loading>Working out the fog forecast…</Loading>}
        {pred && train && <Forecast key={`${date}-${at}-${late}`} pred={pred} train={train} from={from} to={to} late={late} link={link} />}
      </div>
    </Page>
  );
}

function Forecast({ pred, train, from, to, late, link }: {
  pred: Prediction; train: TrainSummary; from: string; to: string; late: string;
  link: (c: Record<string, string | null>) => string;
}) {
  const navigate = useNavigate();
  const stops = pred.stops;
  // With a live position, where the train is comes from RailRadar, not from the forecast's times.
  const pos = useMemo<Position>(() => {
    const i = pred.live ? stops.findIndex((s) => s.code === pred.live!.station) : -1;
    if (i < 0) return whereNow(stops);
    if (pred.live!.status === "completed" || i === stops.length - 1) return { state: "after", i };
    return { state: "between", i };
  }, [stops, pred.live]);
  const sections = useMemo(() => new Map(pred.sections.map((s) => [`${s.from}>${s.to}`, s])), [pred.sections]);
  const fromIdx = stops.findIndex((s) => s.code === from);
  const toIdx = stops.findIndex((s) => s.code === to);
  const onJourney = (i: number) => fromIdx < 0 || toIdx < 0 || (i >= fromIdx && i <= toIdx);

  const [station, setStation] = useState(pred.inputs.at ?? (pos.state === "between" ? stops[pos.i].code : train.stops[0].code));
  const [mins, setMins] = useState(late);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    navigate(link({ at: station, late: mins || "0" }));
  };

  const last = stops[stops.length - 1];
  const lv = pred.live;
  const ago = lv?.updated ? Math.round((Date.now() - parseIST(lv.updated).getTime()) / 60000) : null;
  const asOf = lv?.updated ? ` Live position as of ${hhmm(lv.updated)}${ago !== null && ago > 1 ? ` (${duration(ago)} ago)` : ""}.` : "";
  let now;
  if (lv && pos.i >= 0 && stops[pos.i]?.code === lv.station) {
    const here = stops[pos.i];
    const when = here.actual ?? here.likely;
    const next = stops[pos.i + 1];
    if (pos.state === "after") {
      now = <><strong>Arrived at {here.name} at {hhmm(when)}</strong><p>{delayText(lv.delay_min)}.{asOf}</p></>;
    } else if (lv.where === "at-station") {
      now = <><strong>At {here.name} now</strong><p>Reached at {hhmm(when)}, {delayText(lv.delay_min).toLowerCase()}.{next ? ` Next: ${next.name}, expected ${hhmm(next.likely)}.` : ""}{asOf}</p></>;
    } else {
      now = <><strong>Left {here.name}{here.actual ? ` at ${hhmm(here.actual)}` : ""}</strong>
        <p>{delayText(lv.delay_min)}.{next ? ` Next: ${next.name}, expected ${hhmm(next.likely)}.` : ""}{asOf}</p></>;
    }
  } else if (pos.state === "before") {
    now = <><strong>Not left {stops[0].name} yet</strong><p>Expected to leave at {hhmm(stops[0].likely)}, {dayLabel(stops[0].likely)}.</p></>;
  } else if (pos.state === "between") {
    now = <><strong>Probably between {stops[pos.i].name} and {stops[pos.i + 1].name}</strong>
      <p>Estimated from the timetable and fog forecast: RailRadar has no live position for this run. If you know where it is, update the forecast below.</p></>;
  } else {
    now = <><strong>Probably arrived at {last.name}</strong><p>Expected around {hhmm(last.likely)}, {dayLabel(last.likely)}. No live record of this run.</p></>;
  }

  const fog = pred.sections.filter((x) => x.added_min >= 5);
  const fogMin = fog.reduce((n, x) => n + x.added_min, 0);
  const fogKm = fog.reduce((n, x) => n + x.fog_km, 0);
  const worst = Math.min(Infinity, ...fog.filter((x) => x.worst_visibility_m !== null).map((x) => x.worst_visibility_m!));
  const target = stops[toIdx] ?? last;

  return (
    <>
      <ScenarioNote source={pred.source} />
      {pred.live && (
        <div className="live-banner" role="status">
          <span>
            <span className="live-dot" aria-hidden="true" /> Live: {pred.live.status === "completed" ? "arrived at" : pred.live.where === "at-station" ? "at" : "last passed"} {place(pred.live.station_name ?? pred.live.station)},{" "}
            {delayText(pred.live.delay_min).toLowerCase()}
            {pred.live.updated && <small> · as of {hhmm(pred.live.updated)}</small>}
          </span>
          <span>{pred.live.status === "completed" ? "Journey complete" : "Forecast from here on"}</span>
        </div>
      )}
      {pred.mode === "live" && !pred.live && (
        <div className="live-banner" role="status">
          <span><span className="live-dot" aria-hidden="true" /> Updated from {stops.find((s) => !s.passed)?.name}, {delayText(pred.inputs.late).toLowerCase()}</span>
          <Link to={link({ at: null, late: null })}>Back to the full forecast</Link>
        </div>
      )}

      <TripLink stops={stops} from={from} to={to} train={train.number} />

      <ul className="stats">
        <li className="stat" style={{ ["--i" as string]: "0" }}>
          <span className="stat-label">Likely delay into {target.code}</span>
          <span className={isLate(target.delay_min.likely) ? "stat-value late" : "stat-value ok"}>
            {isLate(target.delay_min.likely) ? <CountUp value={target.delay_min.likely} format={(n) => duration(n)} /> : "On time"}
          </span>
          <span className="stat-sub">Range {delayText(target.delay_min.low).toLowerCase()} to {delayText(target.delay_min.high).toLowerCase()}</span>
        </li>
        <li className="stat" style={{ ["--i" as string]: "1" }}>
          <span className="stat-label">Likely arrival</span>
          <span className="stat-value">{hhmm(target.likely)}</span>
          <span className="stat-sub">{dayLabel(target.likely)} · timetable {hhmm(target.scheduled)}</span>
        </li>
        <li className="stat" style={{ ["--i" as string]: "2" }}>
          <span className="stat-label">Fog on the way</span>
          <span className="stat-value">{fog.length ? <><CountUp value={fogKm} /> km</> : "None"}</span>
          <span className="stat-sub">{fog.length ? `${fog.length} stretch${fog.length > 1 ? "es" : ""}, adding ${duration(fogMin)}` : "No fog slowdowns expected"}</span>
        </li>
        <li className="stat" style={{ ["--i" as string]: "3" }}>
          <span className="stat-label">Worst visibility</span>
          {Number.isFinite(worst) ? (
            <>
              <span className="stat-value"><CountUp value={worst} /> m</span>
              <VisibilityMeter meters={worst} />
            </>
          ) : <><span className="stat-value ok">Clear</span><span className="stat-sub">Good enough for full speed</span></>}
        </li>
      </ul>

      <div className="now" aria-live="polite"><span className={`now-icon ${pos.state}`} aria-hidden="true" /><div>{now}</div></div>

      {pred.path?.length > 1 && <FogMap stops={stops} path={pred.path} sections={pred.sections} />}

      <ObservedNote reports={pred.observations} />
      {fromIdx >= 0 && toIdx >= 0 && (
        <p className="your-trip">Your trip: {stops[fromIdx].name} to {stops[toIdx].name}. Other stops are dimmed.</p>
      )}

      <h2 className="section-h">Stop by stop</h2>
      <ol className="timeline">
        {stops.map((s, i) => {
          const showDay = i === 0 || dayKey(s.likely) !== dayKey(stops[i - 1].likely);
          const passed = s.passed || pos.state === "after" || (pos.state === "between" && i <= pos.i);
          const next = stops[i + 1];
          const sec = next && sections.get(`${s.code}>${next.code}`);
          const cls = ["stop", passed && "passed", !onJourney(i) && "off-trip", (i === fromIdx || i === toIdx) && "trip-end"].filter(Boolean).join(" ");
          return (
            <Fragment key={s.code}>
              <li className={cls} style={{ ["--i" as string]: String(Math.min(i, 16)) }}>
                <div className="stop-time">
                  {showDay && <span className="day">{dayLabel(s.likely)}</span>}
                  <span className="pred">{s.passed && !s.actual ? "—" : hhmm(s.likely)}</span>
                  <span className="sched">Timetable {hhmm(s.scheduled)}</span>
                </div>
                <div className="stop-rail"><span className="stop-dot" aria-hidden="true" /></div>
                <div className="stop-body">
                  <h3 className="stop-name">
                    {s.name}
                    {i === fromIdx && <span className="trip-tag">You board</span>}
                    {i === toIdx && <span className="trip-tag">You get off</span>}
                  </h3>
                  <p className="stop-meta">
                    {s.passed
                      ? s.actual
                        ? <>{i === 0 ? "Left" : "Reached"} at {hhmm(s.actual)}: <Delay min={s.delay_min.likely} />{!s.observed && " (estimated)"}</>
                        : "Already passed; time not reported"
                      : <>{i === 0 ? "Departs" : "Arrives"}: <Delay min={s.delay_min.likely} />
                        {s.earliest !== s.latest && `, could be ${hhmm(s.earliest)} to ${hhmm(s.latest)}`}</>}
                  </p>
                </div>
              </li>
              {pos.state === "between" && pos.i === i && (
                <li className="here">
                  <span />
                  <span className="here-mark" aria-hidden="true">
                    <svg viewBox="0 0 24 24"><rect x="5" y="3" width="14" height="14" rx="3" /><path d="M5 11h14M8 17l-2 4M16 17l2 4" /></svg>
                  </span>
                  <span className="here-label">{pred.live ? <>Train is here <small>live position{pred.live.where === "at-station" ? ", at the station" : ""}</small></> : <>Train is probably here <small>estimate, not live tracking</small></>}</span>
                </li>
              )}
              {sec && sec.added_min >= 5 && sec.fog_start && sec.fog_end && (
                // Fog before your boarding stop stays bright: it's what makes your train late.
                <li className={`fog${sec.added_min < 20 ? " minor" : ""}${toIdx >= 0 && i >= toIdx ? " off-trip" : ""}`}>
                  <span />
                  <span className="fog-rail" aria-hidden="true"><i /><i /><i /></span>
                  <div className="fog-body">
                    <span className="fog-tag">{sec.worst_visibility_m !== null ? visibilityLabel(sec.worst_visibility_m) : "Fog"}</span>
                    <strong>Fog adds {duration(sec.added_min)} here</strong>
                    <p>About {sec.fog_km} km in fog between {hhmm(sec.fog_start)} and {hhmm(sec.fog_end)}, with visibility down to {sec.worst_visibility_m} m.</p>
                    {sec.worst_visibility_m !== null && <VisibilityMeter meters={sec.worst_visibility_m} />}
                  </div>
                </li>
              )}
            </Fragment>
          );
        })}
      </ol>

      <section className="update" aria-labelledby="upd-h">
        <h2 id="upd-h">{pred.live ? "Know better where the train is?" : "Know where the train is?"}</h2>
        <p>
          Check <a href="https://enquiry.indianrail.gov.in/mntes/" target="_blank" rel="noopener noreferrer">NTES (opens in a new tab)</a> or
          Where is my Train for train {train.number}, then enter the last station it passed and how late it was. The forecast for the rest of the trip gets sharper.
        </p>
        <form onSubmit={submit}>
          <div className="field">
            <label htmlFor="at">Station</label>
            <select id="at" value={station} onChange={(e) => setStation(e.target.value)}>
              {train.stops.map((s) => <option key={s.code} value={s.code}>{s.name} ({s.code})</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="late">Minutes late</label>
            <input id="late" type="number" inputMode="numeric" min={0} max={1440} step={1} required value={mins} onChange={(e) => setMins(e.target.value)} />
          </div>
          <button className="btn btn-glow" type="submit">Update forecast</button>
        </form>
      </section>
    </>
  );
}

/** Catching another train after this one? Start a trip with this train as the first leg. */
function TripLink({ stops, from, to, train }: { stops: PredictedStop[]; from: string; to: string; train: string }) {
  const a = stops.find((s) => s.code === from) ?? stops[0];
  const b = stops.find((s) => s.code === to) ?? stops[stops.length - 1];
  if (!a || !b || a === b) return null;
  const leg = `${train}.${a.code}.${b.code}.${a.scheduled}`;
  return (
    <p className="trip-link">
      Catching another train at {b.name}?{" "}
      <Link to={`/trip?stops=${a.code},${b.code},&date=${dayKey(a.scheduled)}&legs=${leg}~`}>Check your connection <span aria-hidden="true">→</span></Link>
    </p>
  );
}
