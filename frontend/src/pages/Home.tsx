import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, type TrainHit, type TrainSummary } from "../api";
import { ErrorNote, Loading, Page, StationField, useStations } from "../components/ui";
import { duration, istDate } from "../time";

const POPULAR = [
  { from: "CNB", to: "NDLS", a: "Kanpur", b: "New Delhi" },
  { from: "NDLS", to: "PNBE", a: "New Delhi", b: "Patna" },
  { from: "PRYJ", to: "NDLS", a: "Prayagraj", b: "New Delhi" },
  { from: "DDU", to: "NDLS", a: "DDU (Mughalsarai)", b: "New Delhi" },
];

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

type Tab = "train" | "journey";

export default function Home() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "journey" ? "journey" : "train";
  const setTab = (t: Tab) => setParams(t === "train" ? {} : { tab: t }, { replace: true });

  useEffect(() => { document.title = "FogETA: fog delay forecasts for trains"; }, []);
  const [counts, setCounts] = useState<{ trains: number; stations: number } | null>(null);
  useEffect(() => {
    Promise.all([api.trains(), api.stations()]).then(([t, s]) => setCounts({ trains: t.length, stations: s.length })).catch(() => {});
  }, []);

  return (
    <Page density={0.7} hero={<>
      <p className="eyebrow"><span className="live-dot" aria-hidden="true" /> Winter fog forecast for north India</p>
      <h1 className="hero-title">How late will the fog<br /><span className="shine">make your train?</span></h1>
      <p className="hero-sub">Stop-by-stop delay forecasts from the timetable, tonight's weather and live fog readings along the line.</p>
      <ul className="hero-facts" aria-label="What FogETA covers">
        <li><strong>13,000+</strong> trains searchable</li>
        <li><strong>{counts?.trains ?? "–"}</strong> forecasts ready</li>
        <li><strong>Live</strong> fog readings</li>
      </ul>
    </>}>
      <div className="panel search-panel rise">
        <div className="segmented" role="tablist" aria-label="Search by" data-active={tab}>
          <span className="seg-glider" aria-hidden="true" />
          <button role="tab" id="tab-train" aria-controls="panel-train" aria-selected={tab === "train"} onClick={() => setTab("train")}>
            <TrainIcon /> Find a train
          </button>
          <button role="tab" id="tab-journey" aria-controls="panel-journey" aria-selected={tab === "journey"} onClick={() => setTab("journey")}>
            <RouteIcon /> Plan a journey
          </button>
        </div>
        {tab === "train"
          ? <section role="tabpanel" id="panel-train" aria-labelledby="tab-train" key="train" className="fade-in"><TrainSearch /></section>
          : <section role="tabpanel" id="panel-journey" aria-labelledby="tab-journey" key="journey" className="fade-in"><JourneySearch /></section>}
      </div>
    </Page>
  );
}

function TrainSearch() {
  const [trains, setTrains] = useState<TrainSummary[] | null>(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<TrainHit[]>([]);
  const [searching, setSearching] = useState(false);

  useEffect(() => { api.trains().then(setTrains).catch((e: Error) => setError(e.message)); }, []);

  // Every train in India, searched on the server (debounced so typing doesn't flood it).
  useEffect(() => {
    const term = q.trim();
    if (term.length < 2) { setHits([]); setSearching(false); return; }
    setSearching(true);
    let live = true;
    const t = setTimeout(() => {
      api.search(term).then((h) => live && setHits(h)).catch(() => live && setHits([])).finally(() => live && setSearching(false));
    }, 220);
    return () => { live = false; clearTimeout(t); };
  }, [q]);

  const ready = useMemo(() => {
    const term = q.trim().toLowerCase();
    const words = term.split(/\s+/).filter(Boolean);
    return (trains ?? []).filter((t) => {
      const hay = [t.number, t.name, ...t.stops.flatMap((s) => [s.code, s.name])].join(" ").toLowerCase();
      return words.every((w) => hay.includes(w));
    });
  }, [trains, q]);
  const more = hits.filter((h) => !ready.some((t) => t.number === h.number));

  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!trains) return <Loading>Loading trains…</Loading>;

  const term = q.trim();
  return (
    <>
      <div className="field search-field">
        <label htmlFor="q">Any train in India: number, name or station</label>
        <div className="input-icon">
          <SearchIcon />
          <input id="q" type="search" autoComplete="off" value={q} onChange={(e) => setQ(e.target.value)}
            placeholder="e.g. 12301, Vande Bharat, Kanpur" />
          {searching && <span className="spinner" aria-hidden="true" />}
        </div>
      </div>
      <p className="trip-link">
        Taking more than one train? <Link to="/trip">Check whether you'll make your connection <span aria-hidden="true">→</span></Link>
      </p>
      <p className="result-count" aria-live="polite">
        {!term ? `${trains.length} trains with forecasts ready. Search to find any of India's 13,000+ trains.`
          : `${ready.length + more.length}${hits.length >= 40 ? "+" : ""} trains match “${term}”`}
      </p>

      {!!ready.length && (
        <>
          {term && <h2 className="list-h"><span className="ready-dot" aria-hidden="true" /> Forecast ready</h2>}
          <ul className="train-grid">
            {ready.map((t, i) => (
              <li key={t.number} style={{ ["--i" as string]: String(Math.min(i, 12)) }}>
                <Link to={`/train/${t.number}`} className="train-card">
                  <span className="plate">{t.number}</span>
                  <span className="tc-name">{t.name}</span>
                  <span className="tc-route" aria-label={`${t.from.name} to ${t.to.name}`}>
                    <span className="tc-end"><b>{t.from.code}</b>{t.departs}</span>
                    <span className="tc-line" aria-hidden="true"><i /></span>
                    <span className="tc-end right"><b>{t.to.code}</b>{duration(t.duration_min)}</span>
                  </span>
                  <span className="tc-days" aria-label={daysLabel(t.run_days)}>
                    {DAYS.map((d) => <i key={d} className={!t.run_days.length || t.run_days.includes(d) ? "on" : ""}>{d[0].toUpperCase()}</i>)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}

      {!!more.length && (
        <>
          <h2 className="list-h">More trains <small>timetable loads when you open one</small></h2>
          <ul className="hit-list">
            {more.map((h, i) => (
              <li key={h.number} style={{ ["--i" as string]: String(Math.min(i, 14)) }}>
                <Link to={`/train/${h.number}`} className="hit">
                  <span className="plate small">{h.number}</span>
                  <span className="hit-name">{h.name}</span>
                  <span className="hit-route">{h.from} <span aria-label="to">→</span> {h.to}</span>
                  <span className="hit-go" aria-hidden="true">→</span>
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}

      {term && !ready.length && !more.length && !searching && (
        <p className="empty">No train matches “{term}”. Try a five-digit number like 12301, or words from the name like “Vande Bharat Varanasi”.</p>
      )}
    </>
  );
}

function daysLabel(days: string[]) {
  return !days.length || days.length === 7 ? "Runs daily" : `Runs ${days.map((d) => d[0].toUpperCase() + d.slice(1)).join(", ")}`;
}

function JourneySearch() {
  const stations = useStations();
  const navigate = useNavigate();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [date, setDate] = useState(istDate(0));
  const [error, setError] = useState("");
  const [spin, setSpin] = useState(0);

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
        <button type="button" className="swap" style={{ ["--spin" as string]: `${spin * 180}deg` }}
          onClick={() => { setFrom(to); setTo(from); setSpin((s) => s + 1); }} aria-label="Swap from and to stations">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4v14m0 0-3-3m3 3 3-3M17 20V6m0 0-3 3m3-3 3 3" /></svg>
        </button>
        <StationField id="to" labelText="To" value={to} onChange={(c) => { setTo(c); setError(""); }} stations={stations} />
        <fieldset className="chips">
          <legend>Travelling</legend>
          {[["Today", istDate(0)], ["Tomorrow", istDate(1)]].map(([l, d]) => (
            <button key={d} type="button" aria-pressed={date === d} onClick={() => setDate(d)}>{l}</button>
          ))}
        </fieldset>
        <div className="form-actions">
          <button className="btn btn-glow" type="submit">Compare trains <span aria-hidden="true">→</span></button>
          <button type="button" className="btn ghost"
            onClick={() => navigate(`/trip?stops=${from},,${to}&date=${date}`)}>
            <span aria-hidden="true">＋</span> Add stop
          </button>
        </div>
      </form>
      <p className="form-hint">Changing trains on the way? Add a stop to check whether you'll make your connection.</p>
      {error && <p className="form-error" role="alert">{error}</p>}
      <h2 className="section-h">Busy fog-belt routes</h2>
      <ul className="route-chips">
        {POPULAR.map((p, i) => (
          <li key={p.from + p.to} style={{ ["--i" as string]: String(i) }}>
            <Link to={`/journey?from=${p.from}&to=${p.to}&date=${istDate(0)}`}>
              <span>{p.a}</span><span className="rc-arrow" aria-label="to">⟶</span><span>{p.b}</span>
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function TrainIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
      <rect x="5" y="3" width="14" height="14" rx="3" /><path d="M5 11h14M9 21l-2 0M15 21h2M8 17l-2 4M16 17l2 4" />
      <circle cx="9" cy="14" r="0.8" /><circle cx="15" cy="14" r="0.8" />
    </svg>
  );
}

function RouteIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">
      <circle cx="5" cy="18" r="2.5" /><circle cx="19" cy="6" r="2.5" /><path d="M7.5 18H15a3.5 3.5 0 0 0 0-7H9a3.5 3.5 0 0 1 0-7h7.5" />
    </svg>
  );
}

function SearchIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><circle cx="11" cy="11" r="6.5" /><path d="m16 16 4.5 4.5" /></svg>;
}
