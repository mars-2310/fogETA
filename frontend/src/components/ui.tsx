import { useEffect, useId, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, type AirportReport, type Station } from "../api";
import { delayText, isLate } from "../time";

export function Board({ children }: { children?: ReactNode }) {
  return (
    <header className="board">
      <div className="board-inner">
        <Link className="brand" to="/">FogETA</Link>
        {children}
      </div>
    </header>
  );
}

export function Page({ board, children }: { board: ReactNode; children: ReactNode }) {
  return (
    <>
      <Board>{board}</Board>
      <main id="main" tabIndex={-1}>{children}</main>
      <footer className="site-footer">
        <p>
          FogETA estimates delays from the timetable and the weather forecast. It models fog slowdowns only,
          so late incoming trains, congestion and breakdowns can add more. Check NTES before you leave.
        </p>
        <p className="credits">Timetables: DataMeet (2016). Weather: Open-Meteo.</p>
      </footer>
    </>
  );
}

export function Delay({ min }: { min: number }) {
  return <span className={isLate(min) ? "delay" : "delay on-time"}>{delayText(min)}</span>;
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return <div className="error" role="alert">{children}</div>;
}

export function Loading({ children }: { children: ReactNode }) {
  return <p className="loading" role="status">{children}</p>;
}

export function ScenarioNote({ source }: { source?: string }) {
  if (source !== "scenario") return null;
  return <div className="note" role="note">Test mode: this uses a made-up dense-fog night, not the real forecast.</div>;
}

/** Which live airport readings corrected this forecast, lowest visibility first. */
export function ObservedNote({ reports }: { reports?: AirportReport[] }) {
  if (!reports?.length) return null;
  const shown = reports.slice(0, 3);
  const km = (m: number) => (m >= 1000 ? `${(m / 1000).toFixed(m >= 9999 ? 0 : 1)} km` : `${m} m`);
  return (
    <details className="observed">
      <summary>
        Corrected with live readings from {reports.length} airport{reports.length > 1 ? "s" : ""} near the route.
        {" "}Lowest now: {shown[0].name.split("/")[0]}, {km(shown[0].visibility_m)}.
      </summary>
      <ul>
        {reports.map((r) => (
          <li key={r.icao}>
            {r.name} at {r.time.slice(11)}: <strong>{km(r.visibility_m)}</strong> measured, forecast said {km(r.forecast_m)}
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

  // Show the chosen station's full name when the code changes from outside (e.g. swap).
  useEffect(() => {
    const s = stations.find((x) => x.code === value);
    if (s && text !== label(s)) setText(label(s));
    if (!value && stations.some((x) => label(x) === text)) setText("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, stations]);

  const resolve = (t: string) => {
    const q = t.trim().toLowerCase();
    if (!q) return "";
    const exact = stations.find((s) => label(s).toLowerCase() === q || s.code.toLowerCase() === q || s.name.toLowerCase() === q);
    if (exact) return exact.code;
    const starts = stations.filter((s) => s.name.toLowerCase().startsWith(q));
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
        onBlur={() => { const c = resolve(text); const s = stations.find((x) => x.code === c); if (s) setText(label(s)); }}
      />
      <datalist id={listId}>
        {stations.map((s) => <option key={s.code} value={label(s)} />)}
      </datalist>
    </div>
  );
}
