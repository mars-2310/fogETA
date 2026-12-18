import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, type Journey as JourneyData, type JourneyTrain } from "../api";
import { Delay, ErrorNote, Loading, Page, ScenarioNote } from "../components/ui";
import { dayKey, dayLabel, duration, hhmm, istDate, parseIST, relativeDay } from "../time";

type Sort = "departure" | "arrival";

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
    const key = (t: JourneyTrain) => parseIST(sort === "arrival" ? t.to.likely : t.from.likely).getTime();
    return [...data.trains].sort((a, b) => key(a) - key(b));
  }, [data, sort]);

  const [showGone, setShowGone] = useState(false);
  const upcoming = rows.filter((t) => parseIST(t.from.likely).getTime() >= now);
  const gone = rows.filter((t) => parseIST(t.from.likely).getTime() < now);
  const visible = showGone ? [...upcoming, ...gone] : upcoming;

  // The train most likely to get you there first, among those you can still catch.
  const best = useMemo(() => {
    const catchable = rows.filter((t) => parseIST(t.from.earliest).getTime() > now);
    return catchable.length ? catchable.reduce((a, b) => (parseIST(b.to.likely) < parseIST(a.to.likely) ? b : a)).number : null;
  }, [rows, now]);

  const title = data ? `${data.from.name} to ${data.to.name}` : `${from} to ${to}`;
  const plural = (n: number) => `${n} train${n === 1 ? "" : "s"}`;
  const count = !data ? "Comparing trains…"
    : !rows.length ? `No covered trains ${relativeDay(date)}`
    : !upcoming.length ? `No more trains ${relativeDay(date)}`
    : !gone.length ? `${plural(upcoming.length)} ${relativeDay(date)}, with fog delays`
    : `${plural(upcoming.length)} still to leave ${relativeDay(date)}, with fog delays`;

  return (
    <Page board={<>
      <h1 className="board-train journey-title">{title}</h1>
      <p className="board-eta">{count}</p>
    </>}>
      <Link className="back" to="/?tab=journey">New search</Link>
      <div className="toolbar">
        <fieldset className="when">
          <legend>Travelling</legend>
          {[["Today", istDate(0)], ["Tomorrow", istDate(1)]].map(([l, d]) => (
            <button key={d} type="button" aria-pressed={date === d} onClick={() => set("date", d)}>{l}</button>
          ))}
        </fieldset>
        <fieldset className="when">
          <legend>Sort by</legend>
          <button type="button" aria-pressed={sort === "departure"} onClick={() => set("sort", "departure")}>Departure</button>
          <button type="button" aria-pressed={sort === "arrival"} onClick={() => set("sort", "arrival")}>Likely arrival</button>
        </fieldset>
      </div>

      {error && <ErrorNote>{error}</ErrorNote>}
      {!error && !data && <Loading>Checking the fog along every route…</Loading>}
      {data && <ScenarioNote source={data.source} />}

      {data && !rows.length && (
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

      {!!visible.length && (
        <ol className="journey-list">
          {visible.map((t) => {
            const left = parseIST(t.from.likely).getTime() < now;
            const arrived = parseIST(t.to.likely).getTime() < now;
            const travel = (parseIST(t.to.likely).getTime() - parseIST(t.from.likely).getTime()) / 60000;
            const nextDay = dayKey(t.to.likely) !== dayKey(t.from.likely);
            return (
              <li key={`${t.number}-${t.date}`} className={left ? "jl-row gone" : "jl-row"}>
                <Link to={`/train/${t.number}?date=${t.date}&from=${from}&to=${to}`}>
                  <div className="jl-train">
                    <span className="tl-number">{t.number}</span>
                    <span className="tl-name">{t.name}</span>
                    {best === t.number && <span className="badge">Likely to get you there first</span>}
                    {left && <span className="jl-status">{arrived ? "Already arrived" : "Already left"}</span>}
                  </div>
                  <div className="jl-leg">
                    <span className="jl-label">Leaves {t.from.code}</span>
                    <span className="jl-time">{hhmm(t.from.likely)}</span>
                    <span className="jl-sched">Sched {hhmm(t.from.scheduled)}</span>
                    <Delay min={t.from.delay_min.likely} />
                  </div>
                  <div className="jl-leg">
                    <span className="jl-label">Reaches {t.to.code}{nextDay ? `, ${dayLabel(t.to.likely)}` : ""}</span>
                    <span className="jl-time">{hhmm(t.to.likely)}</span>
                    <span className="jl-sched">Sched {hhmm(t.to.scheduled)}</span>
                    <Delay min={t.to.delay_min.likely} />
                  </div>
                  <p className="jl-foot">
                    {duration(travel)} on the train. Arrival could be {hhmm(t.to.earliest)} to {hhmm(t.to.latest)}.
                  </p>
                </Link>
              </li>
            );
          })}
        </ol>
      )}

      {!!gone.length && (
        <button type="button" className="text-btn" aria-expanded={showGone} onClick={() => setShowGone((v) => !v)}>
          {showGone ? `Hide the ${plural(gone.length)} that already left` : `Show the ${plural(gone.length)} that already left`}
        </button>
      )}
    </Page>
  );
}
