// Typed client for the FogETA API (dev_server.py locally, API Gateway on AWS).
const API_BASE: string = import.meta.env.VITE_API_BASE ?? "/api";

export interface StationRef { code: string; name: string }

export interface TrainSummary {
  number: string;
  name: string;
  from: StationRef;
  to: StationRef;
  departs: string; // HH:MM at origin
  duration_min: number;
  stops: StationRef[];
  run_days: string[]; // days it leaves its origin, "mon".."sun"; empty = unknown
}

export interface Station extends StationRef { trains: number }

export interface DelayRange { likely: number; low: number; high: number }

export interface StopTimes {
  scheduled: string; // "YYYY-MM-DDTHH:MM", IST
  likely: string;
  earliest: string;
  latest: string;
  delay_min: DelayRange;
}

export interface PredictedStop extends StopTimes, StationRef {
  lat: number;
  lon: number;
  km: number; // along the track from the origin
  /** Already passed when the forecast was made from mid-route. */
  passed?: boolean;
  actual?: string | null; // when it really passed, if known
  observed?: boolean; // that time is from GPS on board (otherwise an estimate)
}

export interface FogSection {
  from: string;
  to: string;
  added_min: number;
  fog_km: number;
  worst_visibility_m: number | null;
  fog_start: string | null;
  fog_end: string | null;
}

export interface AirportReport {
  icao: string;
  name: string;
  time: string; // IST
  visibility_m: number;
  forecast_m: number;
  lat?: number;
  lon?: number;
}

/** Hourly visibility on a grid around a route, for the fog heatmap. */
export interface FogGrid {
  lat0: number;
  lon0: number;
  step: number;
  nx: number;
  ny: number;
  start: string; // IST, first hour
  hours: number;
  vis: number[][]; // [hour][row * nx + col], metres; row 0 is the southern edge
  airports: AirportReport[];
}

/** Where a running train is now (GPS from passengers on board). */
export interface LivePosition {
  station: string;
  station_name: string | null;
  where: string | null; // "at-station", "departed", ...
  delay_min: number;
  updated: string | null;
  km: number | null;
  speed_kmh: number | null;
}

export interface Prediction {
  train: { number: string; name: string };
  observations?: AirportReport[];
  path: [number, number, number][]; // [lat, lon, km] along the track
  timetable_source?: string;
  mode: "live" | "pre-departure";
  stops: PredictedStop[];
  sections: FogSection[];
  inputs: { date: string; at: string | null; late: number; dep: string };
  live?: LivePosition;
  /** Where the train is now (or at departure / on arrival), for the hero scene. */
  conditions?: {
    phase: "before" | "running" | "arrived";
    time: string;
    lat: number;
    lon: number;
    visibility_m: number;
    near: string;
  } | null;
  source?: "scenario" | "forecast";
}

export interface JourneyTrain {
  number: string;
  name: string;
  date: string; // date the train leaves its origin
  from: StationRef & StopTimes;
  to: StationRef & StopTimes;
}

/** A train on the route we don't have the full timetable for yet: timetable times only. */
export interface JourneyOther {
  number: string;
  name: string;
  date: string; // date it leaves its origin
  from: StationRef & { scheduled: string };
  to: StationRef & { scheduled: string };
}

export interface Journey {
  from: StationRef;
  to: StationRef;
  date: string;
  trains: JourneyTrain[];
  others?: JourneyOther[];
  others_note?: string | null;
  source?: "scenario" | "forecast";
}

/** Any train in India, from the search. `saved`: its full timetable is already loaded. */
export interface TrainHit {
  number: string;
  name: string;
  from: string; // station code
  to: string;
  saved: boolean;
}

async function get<T>(path: string, params: Record<string, string | number | undefined | null> = {}): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}${qs.size ? `?${qs}` : ""}`);
  } catch {
    throw new Error("Couldn't reach the FogETA service. Check your connection and try again.");
  }
  let body: { error?: string } = {};
  try { body = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new Error(body.error ?? `The FogETA service returned an error (${res.status}).`);
  return body as T;
}

let trainsPromise: Promise<TrainSummary[]> | null = null;
let stationsPromise: Promise<Station[]> | null = null;

export const api = {
  trains: () => (trainsPromise ??= get<{ trains: TrainSummary[] }>("/trains").then((r) => r.trains)
    .catch((e) => { trainsPromise = null; throw e; })),
  stations: () => (stationsPromise ??= get<{ stations: Station[] }>("/stations").then((r) => r.stations)
    .catch((e) => { stationsPromise = null; throw e; })),
  /** One train's summary; fetches its timetable on the server if it's new to FogETA. */
  train: (number: string) => get<{ trains: TrainSummary[] }>("/trains", { number }).then((r) => r.trains[0]),
  search: (q: string) => get<{ trains: TrainHit[] }>("/trains/search", { q }).then((r) => r.trains),
  searchStations: (q: string) => get<{ stations: Station[] }>("/stations", { q }).then((r) => r.stations),
  predict: (p: { train: string; date?: string; at?: string; late?: string; live?: string }) => get<Prediction>("/predict", p),
  fogmap: (p: { train?: string; bbox?: string; start: string; hours: number }) => get<FogGrid>("/fogmap", p),
  journey: (p: { from: string; to: string; date?: string }) => get<Journey>("/journey", p),
};
