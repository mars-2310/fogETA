import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, type Journey as JourneyData, type JourneyTrain } from "../api";
import { Delay, ErrorNote, Loading, Page, ScenarioNote } from "../components/ui";
import { dayKey, dayLabel, duration, hhmm, istDate, isLate, parseIST, relativeDay } from "../time";

type Sort = "departure" | "arrival";

const ms = (iso: string) => parseIST(iso).getTime();

export default function Journey() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const from = (params.get("from") ?? "").toUpperCase();
  const to = (params.get("to") ?? "").toUpperCase();
  const date = params.get("date") ?? istDate(0);
  const sort: Sort = params.get("sort") === "arrival" ? "arrival" : "departure";

  const [data, setData] = useState<JourneyData | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    setData(null); setError("");
    api.journey({ from, to, date }).then((d) => live && setData(d)).catch((e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [from, to, date]);

  useEffect(() => {
    document.title = data ? `${data.from.name} to ${data.to.name}: FogETA` : "Journey: FogETA";
  }, [data]);

  const set = (k: string, v: string) => { const p = new URLSearchParams(params); p.set(k, v); setParams(p, { replace: k === "sort" }); };

  const now = Date.now();
  const rows = useMemo(() => {
    if (!data) return [];
    const key = (t: JourneyTrain) => ms(sort === "arrival" ? t.to.likely : t.from.likely);
    return [...data.trains].sort((a, b) => key(a) - key(b));
  }, [data, sort]);

  const [showGone, setShowGone] = useState(false);
  const upcoming = rows.filter((t) => ms(t.from.likely) >= now);
  const gone = rows.filter((t) => ms(t.from.likely) < now);
  const visible = showGone ? [...upcoming, ...gone] : upcoming;

  // The train most likely to get you there first, among those you can still catch.
  const best = useMemo(() => {
    const catchable = rows.filter((t) => ms(t.from.earliest) > now);
    return catchable.length ? catchable.reduce((a, b) => (ms(b.to.likely) < ms(a.to.likely) ? b : a)).number : null;
  }, [rows, now]);

  // One time axis for every train shown, so their bars can be compared at a glance.
  const axis = useMemo(() => {
    if (!visible.length) return null;
    const HOUR = 3600_000;
    const t0 = Math.floor(Math.min(...visible.flatMap((t) => [ms(t.from.scheduled), ms(t.from.earliest)])) / HOUR) * HOUR;
    const t1 = Math.ceil(Math.max(...visible.flatMap((t) => [ms(t.to.scheduled), ms(t.to.latest)])) / HOUR) * HOUR;
    const span = Math.max(t1 - t0, HOUR);
    const step = span > 30 * HOUR ? 6 * HOUR : span > 14 * HOUR ? 3 * HOUR : span > 6 * HOUR ? 2 * HOUR : HOUR;
    const ticks: number[] = [];
    for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) ticks.push(t);
    return { t0, span, ticks, x: (iso: string) => ((ms(iso) - t0) / span) * 100 };
  }, [visible]);

  const worst = Math.max(0, ...rows.map((t) => t.to.delay_min.likely));
  const others = data?.others ?? [];
  const title = data ? `${data.from.name} → ${data.to.name}` : `${from} → ${to}`;
  const plural = (n: number) => `${n} train${n === 1 ? "" : "s"}`;
  const count = !data ? "Comparing trains…"
    : !rows.length && data.others?.length ? `${plural(data.others.length)} ${relativeDay(date)}`
    : !rows.length ? `No direct trains ${relativeDay(date)}`
    : !upcoming.length ? `No more trains ${relativeDay(date)}`
    : !gone.length ? `${plural(upcoming.length)} ${relativeDay(date)}, with fog delays`
    : `${plural(upcoming.length)} still to leave ${relativeDay(date)}, with fog delays`;

  return (
    <Page density={Math.min(1, 0.3 + worst / 240)} hero={<>
      <Link className="back" to="/?tab=journey"><span aria-hidden="true">←</span> New search</Link>
      <h1 className="hero-title small">{title}</h1>
      <p className="hero-sub" aria-live="polite">{count}</p>
    </>}>
      <div className="panel rise">
        <div className="toolbar">
          <fieldset className="chips">
            <legend>Travelling</legend>
            {[["Today", istDate(0)], ["Tomorrow", istDate(1)]].map(([l, d]) => (
              <button key={d} type="button" aria-pressed={date === d} onClick={() => set("date", d)}>{l}</button>
            ))}
          </fieldset>
          <fieldset className="chips">
            <legend>Sort by</legend>
            <button type="button" aria-pressed={sort === "departure"} onClick={() => set("sort", "departure")}>Departure</button>
            <button type="button" aria-pressed={sort === "arrival"} onClick={() => set("sort", "arrival")}>Likely arrival</button>
          </fieldset>
        </div>

        {error && <ErrorNote>{error}</ErrorNote>}
        {!error && !data && <Loading>Checking the fog along every route…</Loading>}
        {data && <ScenarioNote source={data.source} />}

        {data && !rows.length && !others.length && (
          <div className="empty-box">
            <p>No covered train runs from {data.from.name} to {data.to.name} {relativeDay(date)}.</p>
            <button type="button" className="btn" onClick={() => navigate(`/journey?from=${to}&to=${from}&date=${date}`)}>
              Try {data.to.name} to {data.from.name}
            </button>
          </div>
        )}

        {!!rows.length && !upcoming.length && !showGone && (
          <div className="empty-box">
            <p>
              {rows.length === 1
                ? `The only train from ${data?.from.name} to ${data?.to.name} ${relativeDay(date)} has already left.`
                : `All ${rows.length} trains from ${data?.from.name} to ${data?.to.name} ${relativeDay(date)} have already left.`}
            </p>
            {date !== istDate(1) && (
              <button type="button" className="btn" onClick={() => set("date", istDate(1))}>See tomorrow's trains</button>
            )}
          </div>
        )}

        {!!visible.length && axis && (
          <>
            <div className="chart-legend" aria-hidden="true">
              <span><i className="lg-sched" /> Timetable</span>
              <span><i className="lg-likely" /> Likely with fog</span>
              <span><i className="lg-range" /> Arrival range</span>
            </div>
            <div className="axis" aria-hidden="true">
              {axis.ticks.map((t) => (
                <span key={t} style={{ left: `${((t - axis.t0) / axis.span) * 100}%` }}>
                  {new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(t)}
                </span>
              ))}
            </div>
            <ol className="journey-list">
              {visible.map((t, i) => {
                const left = ms(t.from.likely) < now;
                const arrived = ms(t.to.likely) < now;
                const travel = (ms(t.to.likely) - ms(t.from.likely)) / 60000;
                const nextDay = dayKey(t.to.likely) !== dayKey(t.from.likely);
                const late = isLate(t.to.delay_min.likely);
                return (
                  <li key={`${t.number}-${t.date}`} className={left ? "jl-row gone" : "jl-row"} style={{ ["--i" as string]: String(Math.min(i, 10)) }}>
                    <Link to={`/train/${t.number}?date=${t.date}&from=${from}&to=${to}`} className={best === t.number ? "jl-card best" : "jl-card"}>
                      <div className="jl-head">
                        <span className="plate">{t.number}</span>
                        <span className="jl-name">{t.name}</span>
                        {best === t.number && <span className="badge"><span aria-hidden="true">★</span> Likely to get you there first</span>}
                        {left && <span className="jl-status">{arrived ? "Already arrived" : "Already left"}</span>}
                      </div>
                      <div className="jl-times">
                        <div className="jl-leg">
                          <span className="jl-label">Leaves {t.from.code}</span>
                          <span className="jl-time">{hhmm(t.from.likely)}</span>
                          <span className="jl-sched">Timetable {hhmm(t.from.scheduled)} · <Delay min={t.from.delay_min.likely} /></span>
                        </div>
                        <div className="jl-mid" aria-hidden="true"><span>{duration(travel)}</span><i /></div>
                        <div className="jl-leg right">
                          <span className="jl-label">Reaches {t.to.code}{nextDay ? `, ${dayLabel(t.to.likely)}` : ""}</span>
                          <span className={late ? "jl-time late" : "jl-time"}>{hhmm(t.to.likely)}</span>
                          <span className="jl-sched">Timetable {hhmm(t.to.scheduled)} · <Delay min={t.to.delay_min.likely} /></span>
                        </div>
                      </div>
                      <div className="jl-bars" role="img"
                        aria-label={`Timetable ${hhmm(t.from.scheduled)} to ${hhmm(t.to.scheduled)}; likely ${hhmm(t.from.likely)} to ${hhmm(t.to.likely)}, arriving between ${hhmm(t.to.earliest)} and ${hhmm(t.to.latest)}`}>
                        <span className="bar sched" style={{ left: `${axis.x(t.from.scheduled)}%`, width: `${axis.x(t.to.scheduled) - axis.x(t.from.scheduled)}%` }} />
                        <span className={late ? "bar likely late" : "bar likely"} style={{ left: `${axis.x(t.from.likely)}%`, width: `${axis.x(t.to.likely) - axis.x(t.from.likely)}%` }} />
                        <span className="bar range" style={{ left: `${axis.x(t.to.earliest)}%`, width: `${Math.max(0.6, axis.x(t.to.latest) - axis.x(t.to.earliest))}%` }} />
                      </div>
                      <p className="jl-foot">Arrival could be anywhere from {hhmm(t.to.earliest)} to {hhmm(t.to.latest)}.</p>
                    </Link>
                  </li>
                );
              })}
            </ol>
          </>
        )}

        {!!gone.length && (
          <button type="button" className="text-btn" aria-expanded={showGone} onClick={() => setShowGone((v) => !v)}>
            {showGone ? `Hide the ${plural(gone.length)} that already left` : `Show the ${plural(gone.length)} that already left`}
          </button>
        )}

        {!!others.length && (
          <section className="others" aria-labelledby="others-h">
            <h2 id="others-h" className="section-h">More trains on this route</h2>
            <p className="others-sub">Timetable times. Open one to load its full route and forecast the fog.</p>
            <ol className="hit-list">
              {others.map((o, i) => {
                const left = ms(o.from.scheduled) < now;
                return (
                  <li key={o.number} className={left ? "gone" : ""} style={{ ["--i" as string]: String(Math.min(i, 14)) }}>
                    <Link to={`/train/${o.number}?date=${o.date}&from=${from}&to=${to}`} className="hit">
                      <span className="plate small">{o.number}</span>
                      <span className="hit-name">{o.name}{left && <small> · already left</small>}</span>
                      <span className="hit-route">
                        <b>{hhmm(o.from.scheduled)}</b> → <b>{hhmm(o.to.scheduled)}</b>
                        {dayKey(o.to.scheduled) !== dayKey(o.from.scheduled) ? ` ${dayLabel(o.to.scheduled)}` : ""}
                        {" · "}{duration((ms(o.to.scheduled) - ms(o.from.scheduled)) / 60000)}
                      </span>
                      <span className="hit-go" aria-hidden="true">→</span>
                    </Link>
                  </li>
                );
              })}
            </ol>
          </section>
        )}
        {data?.others_note && <p className="others-sub">{data.others_note}</p>}
      </div>
    </Page>
  );
}
