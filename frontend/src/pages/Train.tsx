import { Fragment, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, type Prediction, type PredictedStop, type TrainSummary } from "../api";
import { Delay, ErrorNote, Loading, ObservedNote, Page, ScenarioNote } from "../components/ui";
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
  const [trains, setTrains] = useState<TrainSummary[] | null>(null);
  const [pred, setPred] = useState<Prediction | null>(null);
  const [error, setError] = useState("");

  useEffect(() => { api.trains().then(setTrains).catch((e: Error) => setError(e.message)); }, []);
  const train = trains?.find((t) => t.number === number);

  const date = params.get("date") ?? (train ? defaultRunDate(train) : "");
  const at = params.get("at") ?? "";
  const late = params.get("late") ?? "";
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";

  useEffect(() => {
    if (!train || !date) return;
    let live = true;
    setPred(null); setError("");
    api.predict({ train: number, date, at, late }).then((p) => live && setPred(p)).catch((e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [train, number, date, at, late]);

  useEffect(() => { if (train) document.title = `${train.number} ${train.name}: FogETA`; }, [train]);

  const link = (changes: Record<string, string | null>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) (v === null ? p.delete(k) : p.set(k, v));
    return `/train/${number}?${p}`;
  };

  if (trains && !train) {
    return (
      <Page board={<h1 className="board-title">Train {number}</h1>}>
        <Link className="back" to="/">All trains</Link>
        <ErrorNote>FogETA doesn't cover train {number} yet. Pick one from the list of covered trains.</ErrorNote>
      </Page>
    );
  }

  const stops = pred?.stops ?? [];
  const target = stops.find((s) => s.code === to) ?? stops[stops.length - 1];

  const board = (
    <>
      <span className="board-number">{number}</span>
      <h1 className="board-train">{train?.name ?? "\u00a0"}</h1>
      {target ? (
        <>
          <p className="board-eta" aria-live="polite">
            {isLate(target.delay_min.likely) ? `About ${duration(target.delay_min.likely)} late into ${target.name}` : `Likely on time into ${target.name}`}
          </p>
          <p className="board-range">
            Arriving {hhmm(target.likely)} on {dayLabel(target.likely)} is most likely. It could be anywhere from {hhmm(target.earliest)} to {hhmm(target.latest)}.
          </p>
        </>
      ) : <p className="board-eta">{error ? "No forecast right now" : "Forecasting…"}</p>}
    </>
  );

  return (
    <Page board={board}>
      <Link className="back" to={from && to ? `/journey?from=${from}&to=${to}&date=${istDate(0)}` : "/"}>
        {from && to ? "Back to trains on this route" : "All trains"}
      </Link>
      {train && (
        <fieldset className="when runs">
          <legend>Which run?</legend>
          {runDates(train).map((d) => {
            const leaves = parseIST(`${d}T${train.departs}`).getTime();
            return (
              <button key={d} type="button" aria-pressed={d === date} onClick={() => navigate(link({ date: d, at: null, late: null }))}>
                {leaves < Date.now() ? "Left" : "Leaves"} {relativeDay(d)}, {dayLabel(`${d}T${train.departs}`)} {train.departs}
              </button>
            );
          })}
        </fieldset>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
      {!error && !pred && <Loading>Working out the fog forecast…</Loading>}
      {pred && train && <Forecast pred={pred} train={train} from={from} to={to} late={late} link={link} />}
    </Page>
  );
}

function Forecast({ pred, train, from, to, late, link }: {
  pred: Prediction; train: TrainSummary; from: string; to: string; late: string;
  link: (c: Record<string, string | null>) => string;
}) {
  const navigate = useNavigate();
  const stops = pred.stops;
  const pos = useMemo(() => whereNow(stops), [stops]);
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
  let now;
  if (pos.state === "before") {
    now = <><strong>Not left {stops[0].name} yet</strong><p>Expected to leave at {hhmm(stops[0].likely)}, {dayLabel(stops[0].likely)}.</p></>;
  } else if (pos.state === "between") {
    now = <><strong>Probably between {stops[pos.i].name} and {stops[pos.i + 1].name}</strong>
      <p>Estimated from the timetable and fog forecast, not live tracking. If you know where it is, update the forecast below.</p></>;
  } else {
    now = <><strong>Probably arrived at {last.name}</strong><p>Expected around {hhmm(last.likely)}, {dayLabel(last.likely)}.</p></>;
  }

  return (
    <>
      <ScenarioNote source={pred.source} />
      <ObservedNote reports={pred.observations} />
      {pred.mode === "live" && (
        <div className="live-banner" role="status">
          <span>Updated from {stops[0].name}, {delayText(Number(late)).toLowerCase()}</span>
          <Link to={link({ at: null, late: null })}>Back to the full forecast</Link>
        </div>
      )}
      <div className="now" aria-live="polite">{now}</div>
      {fromIdx >= 0 && toIdx >= 0 && (
        <p className="your-trip">Your trip: {stops[fromIdx].name} to {stops[toIdx].name}. Other stops are dimmed.</p>
      )}

      <h2 className="sr-only">Stops</h2>
      <ol className="timeline">
        {stops.map((s, i) => {
          const showDay = i === 0 || dayKey(s.likely) !== dayKey(stops[i - 1].likely);
          const passed = pos.state === "after" || (pos.state === "between" && i <= pos.i);
          const next = stops[i + 1];
          const sec = next && sections.get(`${s.code}>${next.code}`);
          const cls = ["stop", passed && "passed", !onJourney(i) && "off-trip", (i === fromIdx || i === toIdx) && "trip-end"].filter(Boolean).join(" ");
          return (
            <Fragment key={s.code}>
              <li className={cls}>
                <div className="stop-time">
                  {showDay && <span className="day">{dayLabel(s.likely)}</span>}
                  <span className="pred">{hhmm(s.likely)}</span>
                  <span className="sched">Sched {hhmm(s.scheduled)}</span>
                </div>
                <div className="stop-rail"><span className="stop-dot" aria-hidden="true" /></div>
                <div className="stop-body">
                  <h3 className="stop-name">
                    {s.name}
                    {i === fromIdx && <span className="trip-tag">You board</span>}
                    {i === toIdx && <span className="trip-tag">You get off</span>}
                  </h3>
                  <p className="stop-meta">
                    {i === 0 ? "Departs" : "Arrives"}: <Delay min={s.delay_min.likely} />
                    {s.earliest !== s.latest && `, could be ${hhmm(s.earliest)} to ${hhmm(s.latest)}`}
                  </p>
                </div>
              </li>
              {pos.state === "between" && pos.i === i && (
                <li className="here">
                  <span /><span className="here-mark" aria-hidden="true" /><span className="here-label">Train is probably here</span>
                </li>
              )}
              {sec && sec.added_min >= 5 && sec.fog_start && sec.fog_end && (
                // Fog before your boarding stop stays bright: it's what makes your train late.
                <li className={`fog${sec.added_min < 20 ? " minor" : ""}${toIdx >= 0 && i >= toIdx ? " off-trip" : ""}`}>
                  <span />
                  <span className="fog-rail" aria-hidden="true" />
                  <div className="fog-body">
                    <strong>Fog adds {duration(sec.added_min)} here</strong>
                    <p>About {sec.fog_km} km in fog between {hhmm(sec.fog_start)} and {hhmm(sec.fog_end)}, with visibility down to {sec.worst_visibility_m} m.</p>
                  </div>
                </li>
              )}
            </Fragment>
          );
        })}
      </ol>

      <section className="update" aria-labelledby="upd-h">
        <h2 id="upd-h">Know where the train is?</h2>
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
          <button className="btn" type="submit">Update forecast</button>
        </form>
      </section>
    </>
  );
}
