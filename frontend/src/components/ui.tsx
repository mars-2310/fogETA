import { useEffect, useId, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { api, type AirportReport, type Station } from "../api";
import { delayText, isLate } from "../time";
import { visFraction, visibilityLabel } from "./graphics";

/** "Varanasi/Shastri Intl" -> "Varanasi" */
/** A town name for a reading's location, without "Airport", "Arpt", "Intl" and the like. */
export const place = (name: string) =>
  name.split("/")[0].split(",")[0]
    .replace(/\b(international|intl|airport|arpt|airfield|air ?port|aerodrome|afs|ab|af ?stn|af ?base|ap)\b\.?/gi, "")
    .replace(/\s{2,}/g, " ").trim() || name;
import { FogScene, Logo, TrainLoader, type TrainKind, type TrainLabel } from "./scene";

export function Header() {
  const { pathname, search } = useLocation();
  const journey = pathname === "/journey" || search.includes("tab=journey");
  return (
    <header className="topbar">
      <div className="topbar-inner">
        <Link className="brand" to="/" aria-label="FogETA home"><Logo /><span>Fog<b>ETA</b></span></Link>
        <nav aria-label="Search">
          <NavLink to="/" className={() => (!journey && pathname === "/" ? "active" : "")} end>Trains</NavLink>
          <NavLink to="/?tab=journey" className={() => (journey ? "active" : "")}>Journeys</NavLink>
        </nav>
      </div>
    </header>
  );
}

/** Every page: the top bar, a night-fog hero with the page's headline, then the content. */
/** What the hero scene shows: a moment and place, and how far you can see there. */
export interface SceneConditions { when?: Date; lat?: number; lon?: number; visibility?: number | null; note?: string; kind?: TrainKind; label?: TrainLabel }

export function Page({ hero, density, scene, children }: { hero: ReactNode; density?: number; scene?: SceneConditions; children: ReactNode }) {
  return (
    <>
      <Header />
      <section className="hero">
        <FogScene density={density} when={scene?.when} lat={scene?.lat} lon={scene?.lon} visibility={scene?.visibility} kind={scene?.kind} label={scene?.label} />
        <div className="hero-inner">{hero}</div>
        {scene?.note && <p className="scene-note">{scene.note}</p>}
      </section>
      <main id="main" tabIndex={-1}>{children}</main>
      <footer className="site-footer">
        <div className="footer-inner">
          <p>
            FogETA estimates delays from the timetable and live weather data. It models
            fog slowdowns only, so late incoming trains, congestion and breakdowns can add more. Check NTES before you leave.
          </p>
          <p className="credits">
            Weather data: Open-Meteo.
          </p>
        </div>
      </footer>
    </>
  );
}

export function Delay({ min }: { min: number }) {
  return <span className={isLate(min) ? "delay" : "delay on-time"}>{delayText(min)}</span>;
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return <div className="callout error" role="alert"><span className="callout-icon" aria-hidden="true">!</span><div>{children}</div></div>;
}

export function Loading({ children }: { children: string }) {
  return <TrainLoader label={children} />;
}

export function ScenarioNote({ source }: { source?: string }) {
  if (source !== "scenario") return null;
  return (
    <div className="callout note" role="note">
      <span className="callout-icon" aria-hidden="true">i</span>
      <div><strong>Test mode.</strong> This uses a made-up dense-fog night, not the real forecast.</div>
    </div>
  );
}

const km = (m: number) => (m >= 1000 ? `${(m / 1000).toFixed(m >= 9999 ? 0 : 1)} km` : `${m} m`);

/** Live visibility readings near the route, lowest first. */
export function ObservedNote({ reports }: { reports?: AirportReport[] }) {
  if (!reports?.length) return null;
  return (
    <details className="observed">
      <summary>
        <span className="live-dot" aria-hidden="true" />
        <span>
          <strong>Live visibility near the route.</strong> Lowest now: {place(reports[0].name)}, {km(reports[0].visibility_m)}.
        </span>
      </summary>
      <ul className="airports">
        {reports.map((r, i) => (
          <li key={r.icao} style={{ ["--i" as string]: String(i) }}>
            <span className="ap-name">{place(r.name)}<small>at {r.time.slice(11)}</small></span>
            <span className="ap-bars" aria-hidden="true">
              <span className="ap-bar measured" style={{ ["--f" as string]: String(visFraction(r.visibility_m)) }} />
            </span>
            <span className="ap-vals"><strong>{km(r.visibility_m)}</strong><small>{visibilityLabel(r.visibility_m).toLowerCase()}</small></span>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function useStations() {
  const [stations, setStations] = useState<Station[]>([]);
  useEffect(() => {
    let live = true;
    api.stations().then((s) => live && setStations(s)).catch(() => {});
    return () => { live = false; };
  }, []);
  return stations;
}

const label = (s: Station) => `${s.name} (${s.code})`;

/** Station picker: type a name or code; suggestions come from stations FogETA covers. */
export function StationField({ id, labelText, value, onChange, stations }: {
  id: string;
  labelText: string;
  value: string; // station code, or "" when nothing valid is chosen
  onChange: (code: string) => void;
  stations: Station[];
}) {
  const listId = useId();
  const [text, setText] = useState("");
  const [found, setFound] = useState<Station[]>([]);

  // Stations served by saved trains come with the page; any other station in India is searched as you type.
  useEffect(() => {
    const q = text.trim();
    if (q.length < 2 || stations.some((s) => label(s) === text)) return;
    let live = true;
    const t = setTimeout(() => { api.searchStations(q).then((r) => live && setFound(r)).catch(() => {}); }, 200);
    return () => { live = false; clearTimeout(t); };
  }, [text, stations]);
  const options = [...stations, ...found.filter((f) => !stations.some((s) => s.code === f.code))];

  // Show the chosen station's full name when the code changes from outside (e.g. swap, or a link).
  useEffect(() => {
    const s = stations.find((x) => x.code === value) ?? found.find((x) => x.code === value);
    if (s && text !== label(s)) setText(label(s));
    if (value && !s) {
      api.searchStations(value).then((r) => {
        const hit = r.find((x) => x.code === value);
        if (hit) { setFound((f) => [...f, hit]); setText(label(hit)); }
      }).catch(() => {});
    }
    if (!value && stations.some((x) => label(x) === text)) setText("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, stations]);

  const resolve = (t: string) => {
    const q = t.trim().toLowerCase();
    if (!q) return "";
    const exact = options.find((s) => label(s).toLowerCase() === q || s.code.toLowerCase() === q || s.name.toLowerCase() === q);
    if (exact) return exact.code;
    const starts = options.filter((s) => s.name.toLowerCase().startsWith(q));
    return starts.length === 1 ? starts[0].code : "";
  };

  return (
    <div className="field">
      <label htmlFor={id}>{labelText}</label>
      <input
        id={id}
        list={listId}
        autoComplete="off"
        placeholder="Station name or code"
        value={text}
        onChange={(e) => { setText(e.target.value); onChange(resolve(e.target.value)); }}
        onBlur={() => { const c = resolve(text); const s = options.find((x) => x.code === c); if (s) setText(label(s)); }}
      />
      <datalist id={listId}>
        {options.map((s) => <option key={s.code} value={label(s)} />)}
      </datalist>
    </div>
  );
}
