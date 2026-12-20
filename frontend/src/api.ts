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
  status: string | null; // "running", "completed"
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
  date: string | null; // date it leaves its origin, when known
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
  /** Ways with one or two changes, only those that save real time over going direct. */
  connections?: Connection[];
  connections_hidden?: number;
  source?: "scenario" | "forecast";
}

export interface ConnectionLeg {
  number: string;
  name: string;
  category?: string | null;
  classes: string[];
  date?: string | null; // when this train leaves its origin, if known
  from: StationRef & { time: string | null };
  to: StationRef & { time: string | null };
  minutes: number | null;
  /** FogETA's forecast for this leg, when we have the train's timetable. */
  fog?: { from: StopTimes & { delay_min: DelayRange }; to: StopTimes & { delay_min: DelayRange } } | null;
}

export interface Transfer {
  code: string;
  name: string | null;
  wait_min: number | null;
  risk?: string | null; // "safe", "tight"... from the usual delays
  probability?: number | null;
  overnight: boolean;
  walk_to?: string | null; // when the next train leaves from another station in the city
  backup?: { trainNumber: string; trainName: string; departure: string; date: string } | null;
  fog?: { incoming_late_min: number; incoming_worst_min: number; status: "ok" | "tight" | "missed" } | null;
}

/** A trip on several trains you chose, and whether you'll make each change. */
export interface TripLeg {
  number: string;
  name: string;
  date: string; // when the train leaves its origin
  from: StationRef & StopTimes & { passed: boolean };
  to: StationRef & StopTimes & { passed: boolean };
  live?: LivePosition | null;
}

export interface NextTrain {
  number: string;
  name: string;
  from: StationRef & { scheduled: string };
  to: StationRef & { scheduled: string };
  safe: boolean; // catchable even if your train arrives at its worst-case time
  leg: string; // to swap it into the trip
}

export interface TripChange {
  at: StationRef;
  arrive: StopTimes;
  depart: StopTimes;
  planned_min: number; // time to change by the timetable
  likely_min: number; // ...with the likely fog delays (negative: it's gone before you arrive)
  worst_min: number; // ...if your train is as late as it could be and the next one on time
  chance: number; // 0..1
  status: "safe" | "tight" | "miss";
  alternatives: NextTrain[];
  change_min: [number, number, number]; // minutes from getting off to boarding the next train: quickest, usual, slowest
  leave_from?: (StationRef & { km: number }) | null; // the next train leaves from another station in town
  /** observed: fresh GPS position; patchy: an old one; forecast: none yet; arrived: already there */
  confidence: "observed" | "patchy" | "forecast" | "arrived";
  silent_min: number | null; // minutes since the arriving train last reported its position
  minutes_left: number; // until the next train likely leaves
}

export type Pace = "quick" | "normal" | "luggage";

export interface Trip {
  legs: TripLeg[];
  changes: TripChange[];
  change_min: number;
  pace: Pace;
  checked: string;
}

export interface TripAlert {
  at: string;
  change: number;
  kind: "at_risk" | "likely_miss" | "recovered";
  chance: number;
  title: string;
  body: string;
  alternative: NextTrain | null;
}

/** A trip FogETA keeps rechecking, every 10 minutes, to warn you if a connection is at risk. */
export interface Watch {
  id: string;
  legs: string;
  pace: Pace;
  created: string;
  ends: string;
  done: boolean;
  last_check: string | null;
  email: boolean;
  readings: { at: string; chances: number[]; confidence: TripChange["confidence"][] }[];
  alerts: TripAlert[];
  trip: Trip | null;
}

export interface Connection {
  legs: ConnectionLeg[];
  transfers: Transfer[];
  minutes: number;
  km: number | null;
}

/** Any train in India, from the search. `saved`: its full timetable is already loaded. */
export interface TrainHit {
  number: string;
  name: string;
  from: string; // station code
  to: string;
  saved: boolean;
}

async function get<T>(path: string, params: Record<string, string | number | undefined | null> = {}, init?: RequestInit): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}${qs.size ? `?${qs}` : ""}`, init);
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
  /** Other stations in the same town, closest and busiest first. km: straight line, when known. */
  nearby: (code: string) => get<{ stations: (StationRef & { km: number | null })[] }>("/stations", { near: code }).then((r) => r.stations),
  searchStations: (q: string) => get<{ stations: Station[] }>("/stations", { q }).then((r) => r.stations),
  predict: (p: { train: string; date?: string; at?: string; late?: string; live?: string }) => get<Prediction>("/predict", p),
  fogmap: (p: { train?: string; bbox?: string; start: string; hours: number }) => get<FogGrid>("/fogmap", p),
  journey: (p: { from: string; to: string; date?: string }) => get<Journey>("/journey", p),
  trip: (legs: string, pace: Pace = "normal") => get<Trip>("/trip", { legs, pace }),
  watch: (id: string, check = false) => get<Watch>("/watch", { id, check: check ? 1 : undefined }),
  startWatch: (legs: string, pace: Pace, email?: string) => get<Watch>("/watch", {}, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ legs, pace, email: email || undefined }),
  }),
  stopWatch: (id: string) => get<{ stopped: boolean }>("/watch", { id }, { method: "DELETE" }),
};
