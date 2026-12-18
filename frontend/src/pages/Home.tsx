import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, type TrainSummary } from "../api";
import { ErrorNote, Loading, Page, StationField, useStations } from "../components/ui";
import { istDate } from "../time";

const POPULAR = [
  { from: "CNB", to: "NDLS", label: "Kanpur to New Delhi" },
  { from: "NDLS", to: "PNBE", label: "New Delhi to Patna" },
  { from: "PRYJ", to: "NDLS", label: "Prayagraj to New Delhi" },
  { from: "DDU", to: "NDLS", label: "DDU (Mughalsarai) to New Delhi" },
];

type Tab = "train" | "journey";

export default function Home() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "journey" ? "journey" : "train";
  const setTab = (t: Tab) => setParams(t === "train" ? {} : { tab: t }, { replace: true });

  useEffect(() => { document.title = "FogETA: fog delay forecasts for trains"; }, []);

  return (
    <Page board={<>
      <h1 className="board-title">How late will the fog make your train?</h1>
      <p className="board-sub">Delay forecasts for trains through the north Indian fog belt, stop by stop, from the timetable and tonight's weather.</p>
    </>}>
      <div className="tabs" role="tablist" aria-label="Search by">
        <button role="tab" id="tab-train" aria-controls="panel-train" aria-selected={tab === "train"} onClick={() => setTab("train")}>Train number or name</button>
        <button role="tab" id="tab-journey" aria-controls="panel-journey" aria-selected={tab === "journey"} onClick={() => setTab("journey")}>From one station to another</button>
      </div>
      {tab === "train"
        ? <section role="tabpanel" id="panel-train" aria-labelledby="tab-train"><TrainSearch /></section>
        : <section role="tabpanel" id="panel-journey" aria-labelledby="tab-journey"><JourneySearch /></section>}
    </Page>
  );
}

function TrainSearch() {
  const [trains, setTrains] = useState<TrainSummary[] | null>(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");

  useEffect(() => { api.trains().then(setTrains).catch((e: Error) => setError(e.message)); }, []);

  const hits = useMemo(() => {
    const term = q.trim().toLowerCase();
    return (trains ?? []).filter((t) => !term || [t.number, t.name, ...t.stops.flatMap((s) => [s.code, s.name])]
      .join(" ").toLowerCase().includes(term));
  }, [trains, q]);

  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!trains) return <Loading>Loading trains…</Loading>;

  return (
    <>
      <div className="field">
        <label htmlFor="q">Find your train</label>
        <input id="q" type="search" autoComplete="off" value={q} onChange={(e) => setQ(e.target.value)}
          placeholder="e.g. 12301, Rajdhani, Kanpur" />
      </div>
      <p className="sr-only" aria-live="polite">{hits.length} trains found</p>
      {hits.length ? (
        <ul className="train-list">
          {hits.map((t) => (
            <li key={t.number}>
              <Link to={`/train/${t.number}`}>
                <span className="tl-number">{t.number}</span>
                <span className="tl-name">{t.name}</span>
                <span className="tl-route">{t.from.name} to {t.to.name}</span>
                <span className="tl-time">{t.departs}<small>departs</small></span>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">No covered train matches “{q}”. FogETA covers {trains.length} trains on fog-belt routes so far. Try a number like 12301 or a station like Kanpur.</p>
      )}
    </>
  );
}

function JourneySearch() {
  const stations = useStations();
  const navigate = useNavigate();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [date, setDate] = useState(istDate(0));
  const [error, setError] = useState("");

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!from || !to) return setError("Choose both stations from the suggestions.");
    if (from === to) return setError("Choose two different stations.");
    navigate(`/journey?from=${from}&to=${to}&date=${date}`);
  };

  return (
    <>
      <form className="journey-form" onSubmit={submit} noValidate>
        <StationField id="from" labelText="From" value={from} onChange={(c) => { setFrom(c); setError(""); }} stations={stations} />
        <button type="button" className="swap" onClick={() => { setFrom(to); setTo(from); }} aria-label="Swap from and to stations">⇅</button>
        <StationField id="to" labelText="To" value={to} onChange={(c) => { setTo(c); setError(""); }} stations={stations} />
        <fieldset className="when">
          <legend>Travelling</legend>
          {[["Today", istDate(0)], ["Tomorrow", istDate(1)]].map(([l, d]) => (
            <button key={d} type="button" aria-pressed={date === d} onClick={() => setDate(d)}>{l}</button>
          ))}
        </fieldset>
        <button className="btn" type="submit">Compare trains</button>
      </form>
      {error && <p className="form-error" role="alert">{error}</p>}
      <h2 className="popular-h">Busy fog-belt routes</h2>
      <ul className="popular">
        {POPULAR.map((p) => (
          <li key={p.label}><Link to={`/journey?from=${p.from}&to=${p.to}&date=${istDate(0)}`}>{p.label}</Link></li>
        ))}
      </ul>
    </>
  );
}
