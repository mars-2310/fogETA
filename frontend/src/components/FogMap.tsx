import { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { api, type FogGrid, type FogSection, type PredictedStop } from "../api";
import { dayLabel, hhmm, parseIST } from "../time";
import { visibilityLabel } from "./graphics";
import { place } from "./ui";

// ---------- colours: visibility -> heatmap colour, interpolated in log space ----------

type RGBA = [number, number, number, number];
// Weather-radar style: every band has its own hue, so even light haze shows; only clear air
// (10 km+) is transparent. Thicker fog is warmer and more opaque.
const STOPS: [number, RGBA][] = [
  [20, [200, 30, 170, 0.88]],    // very dense fog: magenta
  [50, [235, 45, 75, 0.84]],     // dense fog: red
  [200, [255, 130, 35, 0.78]],   // fog: orange
  [500, [250, 205, 45, 0.72]],   // shallow fog: yellow
  [1000, [120, 210, 90, 0.64]],  // mist: green
  [2000, [45, 190, 200, 0.56]],  // haze: cyan
  [4000, [70, 135, 235, 0.46]],  // light haze: blue
  [8000, [130, 110, 220, 0.3]],  // faint haze: violet
  [10000, [130, 110, 220, 0]],   // clear
];
const LSTOPS = STOPS.map(([v, c]) => [Math.log10(v), c] as const);

function colourOfLog(lv: number): RGBA {
  if (lv <= LSTOPS[0][0]) return LSTOPS[0][1];
  for (let i = 1; i < LSTOPS.length; i++) {
    const [b, cb] = LSTOPS[i];
    if (lv <= b) {
      const [a, ca] = LSTOPS[i - 1];
      const f = (lv - a) / (b - a);
      return [0, 1, 2, 3].map((k) => ca[k] + f * (cb[k] - ca[k])) as RGBA;
    }
  }
  return LSTOPS[LSTOPS.length - 1][1];
}

export const LEGEND = [
  { label: "Very dense fog", sub: "< 50 m", m: 32 },
  { label: "Dense fog", sub: "< 200 m", m: 100 },
  { label: "Fog", sub: "< 500 m", m: 316 },
  { label: "Shallow fog", sub: "< 1 km", m: 707 },
  { label: "Mist", sub: "< 2 km", m: 1414 },
  { label: "Haze", sub: "< 4 km", m: 2828 },
  { label: "Light haze", sub: "< 8 km", m: 5657 },
  { label: "Faint haze", sub: "< 10 km", m: 8944 },
];
const css = (m: number) => { const [r, g, b] = colourOfLog(Math.log10(Math.max(20, Math.min(m, 9000)))); return `rgb(${r | 0},${g | 0},${b | 0})`; };

// ---------- grid sampling ----------

const merc = (lat: number) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));
const unmerc = (y: number) => (360 / Math.PI) * Math.atan(Math.exp(y)) - 90;

class Field {
  logs: Float32Array[];
  constructor(public g: FogGrid) {
    this.logs = g.vis.map((f) => Float32Array.from(f, (v) => Math.log10(Math.max(v, 20))));
  }
  bounds(): L.LatLngBoundsExpression {
    const { lat0, lon0, step, nx, ny } = this.g;
    return [[lat0 - step / 2, lon0 - step / 2], [lat0 + (ny - 1) * step + step / 2, lon0 + (nx - 1) * step + step / 2]];
  }
  /** log10 visibility at a place and fractional hour, bilinear in space and linear in time. */
  sample(lat: number, lon: number, h: number): number {
    const { lat0, lon0, step, nx, ny } = this.g;
    const gx = Math.min(Math.max((lon - lon0) / step, 0), nx - 1);
    const gy = Math.min(Math.max((lat - lat0) / step, 0), ny - 1);
    const x0 = Math.min(Math.floor(gx), nx - 2), y0 = Math.min(Math.floor(gy), ny - 2);
    const fx = gx - x0, fy = gy - y0;
    const at = (f: Float32Array) => {
      const i = y0 * nx + x0;
      const top = f[i] * (1 - fx) + f[i + 1] * fx;
      const bot = f[i + nx] * (1 - fx) + f[i + nx + 1] * fx;
      return top * (1 - fy) + bot * fy;
    };
    const h0 = Math.min(Math.max(Math.floor(h), 0), this.logs.length - 1);
    const h1 = Math.min(h0 + 1, this.logs.length - 1);
    const ft = Math.min(Math.max(h - h0, 0), 1);
    return at(this.logs[h0]) * (1 - ft) + at(this.logs[h1]) * ft;
  }
  /** The heatmap for fractional hour h, as an image in Web Mercator so it lines up with the tiles. */
  render(h: number, canvas: HTMLCanvasElement): string {
    const [[s, w], [n, e]] = this.bounds() as [[number, number], [number, number]];
    const W = 300;
    const H = Math.max(60, Math.round((W * (merc(n) - merc(s))) / (((e - w) * Math.PI) / 180)));
    canvas.width = W; canvas.height = H;
    const ctx = canvas.getContext("2d")!;
    const img = ctx.createImageData(W, H);
    const mN = merc(n), mS = merc(s);
    for (let py = 0; py < H; py++) {
      const lat = unmerc(mN - ((py + 0.5) / H) * (mN - mS));
      for (let px = 0; px < W; px++) {
        const lon = w + ((px + 0.5) / W) * (e - w);
        const [r, g, b, a] = colourOfLog(this.sample(lat, lon, h));
        // Fade out over the outer cell so the grid's edge doesn't show as a hard line.
        const edge = Math.min(lat - s, n - lat, lon - w, e - lon) / this.g.step;
        const o = (py * W + px) * 4;
        img.data[o] = r; img.data[o + 1] = g; img.data[o + 2] = b; img.data[o + 3] = a * 255 * Math.min(1, Math.max(0, edge));
      }
    }
    ctx.putImageData(img, 0, 0);
    return canvas.toDataURL();
  }
}

// ---------- train position at a time ----------

function trainAt(stops: PredictedStop[], path: [number, number, number][], t: number): { latlng: L.LatLngTuple; i: number } | null {
  const ts = stops.map((s) => parseIST(s.likely).getTime());
  if (t < ts[0] || t > ts[ts.length - 1]) return null;
  let i = 0;
  while (i < ts.length - 2 && ts[i + 1] <= t) i++;
  const f = (t - ts[i]) / Math.max(1, ts[i + 1] - ts[i]);
  const km = stops[i].km + f * (stops[i + 1].km - stops[i].km);
  let j = 0;
  while (j < path.length - 2 && path[j + 1][2] < km) j++;
  const a = path[j], b = path[j + 1] ?? a;
  const g = b[2] > a[2] ? Math.min(1, Math.max(0, (km - a[2]) / (b[2] - a[2]))) : 0;
  return { latlng: [a[0] + g * (b[0] - a[0]), a[1] + g * (b[1] - a[1])], i };
}

// Esri's dark grey basemap (free, no key; credited as its terms ask), with place names on top.
const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services";
const BASE_URL = `${ESRI}/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`;
const LABELS_URL = `${ESRI}/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}`;
const CREDIT = 'Tiles &copy; <a href="https://www.esri.com">Esri</a> &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors · Weather: Open-Meteo';

/**
 * Interactive map: base map tiles, the fog heatmap (the same corrected forecast the delay
 * prediction uses), the route with its fog stretches, live readings coloured by measured
 * visibility, and the train, all driven by a time slider over the trip.
 */
/** Grid step the server will use for an area: the finest that keeps it under 450 points. */
function mapStep(s: number, w: number, n: number, e: number): number {
  for (const step of [0.25, 0.5, 1, 2, 4]) if (((n - s) / step + 2) * ((e - w) / step + 2) <= 450) return step;
  return 4;
}

export function FogMap({ stops, path, sections }: {
  stops: PredictedStop[];
  path: [number, number, number][];
  sections: FogSection[];
}) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const layers = useRef<{ fog?: L.ImageOverlay; airports?: L.LayerGroup; trainMark?: L.Marker }>({});
  const canvas = useRef<HTMLCanvasElement | null>(null);

  const [grid, setGrid] = useState<FogGrid | null>(null);
  const [gridError, setGridError] = useState("");
  const [showFog, setShowFog] = useState(true);
  const [showAirports, setShowAirports] = useState(true);
  const [h, setH] = useState(0);
  const [playing, setPlaying] = useState(false);

  // Time window: the trip, an hour either side.
  const window_ = useMemo(() => {
    const t0 = parseIST(stops[0].likely).getTime() - 3600_000;
    const t1 = parseIST(stops[stops.length - 1].likely).getTime() + 3600_000;
    const start = new Date(Math.floor(t0 / 3600_000) * 3600_000);
    const hours = Math.min(48, Math.max(2, Math.ceil((t1 - start.getTime()) / 3600_000) + 1));
    const iso = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
      .format(start).replace(" ", "T");
    return { start: start.getTime(), iso, hours };
  }, [stops]);

  // Fog for whatever part of the map is in view: reloaded (debounced) when the map moves, if
  // the current grid doesn't cover the view or is too coarse for the zoom level.
  const gridRef = useRef<FogGrid | null>(null);
  gridRef.current = grid;
  const request = useRef(0);
  const loadView = useRef<() => void>(() => {});
  loadView.current = () => {
    const m = map.current;
    if (!m) return;
    const view = m.getBounds();
    const b = view.pad(0.15);
    const s = Math.max(-60, b.getSouth()), n = Math.min(70, b.getNorth()), w = b.getWest(), e = b.getEast();
    const g = gridRef.current;
    if (g) {
      const covers = g.lat0 <= view.getSouth() && g.lat0 + (g.ny - 1) * g.step >= view.getNorth()
        && g.lon0 <= view.getWest() && g.lon0 + (g.nx - 1) * g.step >= view.getEast();
      if (covers && g.step <= mapStep(s, w, n, e)) return;
    }
    const id = ++request.current;
    api.fogmap({ start: window_.iso, hours: window_.hours, bbox: [s, w, n, e].map((x) => x.toFixed(3)).join(",") })
      .then((fresh) => { if (id === request.current) { setGrid(fresh); setGridError(""); } })
      .catch((err: Error) => { if (id === request.current) setGridError(err.message); });
  };

  const field = useMemo(() => (grid ? new Field(grid) : null), [grid]);

  // Start the slider at "now" if the train is running, else at the first fog, else at departure. Once.
  const started = useRef(false);
  useEffect(() => {
    if (!grid || started.current) return;
    started.current = true;
    const gStart = parseIST(grid.start).getTime();
    const now = (Date.now() - gStart) / 3600_000;
    const fog = sections.find((s) => s.added_min >= 5 && s.fog_start);
    const first = fog ? (parseIST(fog.fog_start!).getTime() - gStart) / 3600_000 : (parseIST(stops[0].likely).getTime() - gStart) / 3600_000;
    setH(now >= 0 && now <= grid.hours - 1 && trainAt(stops, path, Date.now()) ? now : Math.max(0, Math.min(grid.hours - 1, first)));
  }, [grid, sections, stops, path]);

  // Build the map once.
  useEffect(() => {
    if (!el.current) return;
    const m = L.map(el.current, { zoomControl: true, scrollWheelZoom: false, attributionControl: true, zoomSnap: 0.25 });
    m.attributionControl.setPrefix(false);
    m.createPane("labels");
    m.getPane("labels")!.style.zIndex = "450"; // above the fog overlay (400), below markers (600)
    m.getPane("labels")!.style.pointerEvents = "none";
    map.current = m;
    L.tileLayer(BASE_URL, { attribution: CREDIT, maxZoom: 16 }).addTo(m);
    // Place names above the fog, so towns stay readable under it.
    L.tileLayer(LABELS_URL, { maxZoom: 16, pane: "labels" }).addTo(m);
    const coords = path.map((p) => [p[0], p[1]] as L.LatLngTuple);
    m.fitBounds(L.latLngBounds(coords).pad(0.12));

    L.polyline(coords, { color: "#0b1222", weight: 8, opacity: 0.8 }).addTo(m);
    L.polyline(coords, { color: "#8fb2e6", weight: 3.5, opacity: 0.95, className: "fm-route" }).addTo(m);
    // The stretch already covered, drawn quieter over the route.
    const startKm = stops.find((s) => !s.passed)?.km ?? 0;
    const done = path.filter((p) => p[2] <= startKm).map((p) => [p[0], p[1]] as L.LatLngTuple);
    if (done.length > 1) L.polyline(done, { color: "#5b6576", weight: 3.5, opacity: 1, dashArray: "6 6" }).addTo(m)
      .bindTooltip("Already covered", { sticky: true, className: "fm-tip" });
    const kmOf = new Map(stops.map((s) => [s.code, s.km]));
    for (const s of sections.filter((x) => x.added_min >= 5 && kmOf.has(x.from) && kmOf.has(x.to))) {
      const k0 = kmOf.get(s.from)!, k1 = kmOf.get(s.to)!;
      const seg = path.filter((p) => p[2] >= k0 && p[2] <= k1).map((p) => [p[0], p[1]] as L.LatLngTuple);
      if (seg.length > 1) {
        L.polyline(seg, { color: "#ffffff", weight: 14, opacity: 0.25, className: "fm-fogline" }).addTo(m)
          .bindTooltip(`Fog adds ${Math.round(s.added_min)} min between ${s.from} and ${s.to}`, { sticky: true, className: "fm-tip" });
        L.polyline(seg, { color: "#f4f8ff", weight: 4, opacity: 0.95 }).addTo(m);
      }
    }
    stops.forEach((s, i) => {
      const end = i === 0 || i === stops.length - 1;
      L.circleMarker([s.lat, s.lon], {
        radius: end ? 7 : 4.5, color: end ? "#0b0f18" : "#dbe5f3", weight: 2,
        fillColor: end ? "#f2c230" : "#0b1222", fillOpacity: 1,
      }).addTo(m).bindTooltip(`<b>${s.name}</b><br>${s.passed
        ? (s.actual ? `passed ${hhmm(s.actual)}` : "already passed")
        : `${hhmm(s.likely)} likely`} · timetable ${hhmm(s.scheduled)}`, { className: "fm-tip", direction: "top" });
    });

    const icon = L.divIcon({ className: "fm-train-icon", html: '<span class="fm-train"><i></i></span>', iconSize: [30, 30], iconAnchor: [15, 15] });
    layers.current.trainMark = L.marker(coords[0], { icon, interactive: false, keyboard: false, zIndexOffset: 1000 });

    let timer: number | undefined;
    m.on("moveend", () => { window.clearTimeout(timer); timer = window.setTimeout(() => loadView.current(), 350); });
    loadView.current();
    return () => { window.clearTimeout(timer); m.remove(); map.current = null; layers.current = {}; };
  }, [path, stops, sections]);

  // Fog heatmap for the chosen time.
  useEffect(() => {
    const m = map.current;
    if (!m || !field) return;
    canvas.current ??= document.createElement("canvas");
    const url = field.render(h, canvas.current);
    if (!layers.current.fog) {
      layers.current.fog = L.imageOverlay(url, field.bounds(), { opacity: 1, className: "fm-fog", interactive: false });
    } else {
      layers.current.fog.setUrl(url);
      layers.current.fog.setBounds(L.latLngBounds(field.bounds() as L.LatLngBoundsLiteral));
    }
    if (showFog) layers.current.fog.addTo(m); else layers.current.fog.remove();
  }, [field, h, showFog]);

  // Airports, coloured by what they measured.
  useEffect(() => {
    const m = map.current;
    if (!m || !grid) return;
    layers.current.airports?.remove();
    const g = L.layerGroup();
    for (const a of grid.airports ?? []) {
      if (a.lat == null || a.lon == null) continue;
      L.circleMarker([a.lat, a.lon], { radius: 7, color: "#0b0f18", weight: 2, fillColor: css(a.visibility_m), fillOpacity: 1, className: "fm-airport" })
        .bindTooltip(`<b>${place(a.name)}</b><br>${a.visibility_m >= 1000 ? `${(a.visibility_m / 1000).toFixed(1)} km` : `${a.visibility_m} m`} at ${a.time.slice(11)}`, { className: "fm-tip", direction: "top" })
        .addTo(g);
    }
    layers.current.airports = g;
    if (showAirports) g.addTo(m);
  }, [grid, showAirports]);

  // The train at the chosen time.
  const gStart = grid ? parseIST(grid.start).getTime() : window_.start;
  const t = gStart + h * 3600_000;
  const where = useMemo(() => trainAt(stops, path, t), [stops, path, t]);
  useEffect(() => {
    const m = map.current, mark = layers.current.trainMark;
    if (!m || !mark) return;
    if (where) mark.setLatLng(where.latlng).addTo(m); else mark.remove();
  }, [where]);

  // Play: an hour of the night every ~0.6 s.
  useEffect(() => {
    if (!playing || !grid) return;
    const id = setInterval(() => setH((x) => (x + 0.25 > grid.hours - 1 ? 0 : x + 0.25)), 150);
    return () => clearInterval(id);
  }, [playing, grid]);

  const visHere = field && where ? Math.round(10 ** field.sample(where.latlng[0], where.latlng[1], h)) : null;
  const iso = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(t).replace(" ", "T");
  const status = !where
    ? (t < parseIST(stops[0].likely).getTime() ? `Before departure from ${stops[0].name}` : `After arrival at ${stops[stops.length - 1].name}`)
    : `Near ${stops[where.i].name} → ${stops[where.i + 1].name}`;

  return (
    <figure className="fogmap">
      <div className="fm-toolbar">
        <div className="chips small" role="group" aria-label="Layers">
          <button type="button" aria-pressed={showFog} onClick={() => setShowFog((v) => !v)}>Fog heatmap</button>
          <button type="button" aria-pressed={showAirports} onClick={() => setShowAirports((v) => !v)}>Live readings</button>
        </div>
      </div>

      <div className="fm-wrap">
        <div ref={el} className="fm-map" role="region" aria-label="Map of the route with a fog heatmap" />
        {!grid && !gridError && <div className="fm-overlay"><span className="spinner static" aria-hidden="true" /> Loading the fog map…</div>}
        <div className="fm-readout" aria-live="polite">
          <strong>{dayLabel(iso)} {hhmm(iso)}</strong>
          <span>{status}</span>
          {visHere !== null && <span className="fm-vis"><i style={{ background: css(visHere) }} /> {visHere >= 10000 ? "Clear" : `${visibilityLabel(visHere)}, ~${visHere >= 1000 ? `${(visHere / 1000).toFixed(1)} km` : `${visHere} m`}`}</span>}
        </div>
      </div>

      <div className="fm-time">
        <button type="button" className="fm-play" onClick={() => setPlaying((p) => !p)} disabled={!grid}
          aria-label={playing ? "Pause the fog animation" : "Play the fog through the trip"}>
          {playing
            ? <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></svg>
            : <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z" /></svg>}
        </button>
        <label className="sr-only" htmlFor="fm-slider">Time</label>
        <input id="fm-slider" type="range" min={0} max={Math.max(0, (grid?.hours ?? window_.hours) - 1)} step={0.25} value={h}
          disabled={!grid} onChange={(e) => { setPlaying(false); setH(Number(e.target.value)); }}
          aria-valuetext={`${dayLabel(iso)} ${hhmm(iso)}`} />
      </div>

      <figcaption className="fm-legend">
        <span className="fm-scale" aria-hidden="true" />
        {LEGEND.map((l) => (
          <span key={l.label}><i style={{ background: css(l.m) }} />{l.label}<small>{l.sub}</small></span>
        ))}
        <span className="fm-note">{gridError ? `Fog map unavailable: ${gridError}` : "Drag the slider or press play to watch the fog through the trip."}</span>
      </figcaption>
    </figure>
  );
}
