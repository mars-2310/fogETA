import { useEffect, useMemo, useRef, useState } from "react";
import type { FogSection, PredictedStop } from "../api";
import { parseIST } from "../time";

const reducedMotion = () =>
  typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** A number that counts up to its value when it first appears. */
export function CountUp({ value, format = (n) => String(Math.round(n)), ms = 1100 }: {
  value: number;
  format?: (n: number) => string;
  ms?: number;
}) {
  const [shown, setShown] = useState(reducedMotion() ? value : 0);
  const from = useRef(0);
  useEffect(() => {
    if (reducedMotion()) { setShown(value); return; }
    const start = performance.now();
    const a = from.current;
    let raf = 0;
    const tick = (t: number) => {
      const k = Math.min(1, (t - start) / ms);
      const eased = 1 - Math.pow(1 - k, 3);
      setShown(a + (value - a) * eased);
      if (k < 1) raf = requestAnimationFrame(tick);
      else from.current = value;
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [value, ms]);
  return <>{format(shown)}</>;
}

// ---------- visibility ----------

export function visibilityLabel(m: number): string {
  if (m < 50) return "Very dense fog";
  if (m < 200) return "Dense fog";
  if (m < 500) return "Fog";
  if (m < 1000) return "Shallow fog";
  if (m < 2000) return "Mist";
  if (m < 4000) return "Haze";
  if (m < 8000) return "Light haze";
  if (m < 10000) return "Faint haze";
  return "Clear";
}

const LO = Math.log10(20);
const HI = Math.log10(10000);
export const visFraction = (m: number) => Math.max(0, Math.min(1, (Math.log10(Math.max(m, 20)) - LO) / (HI - LO)));

/** How far you can see: a bar from "can't see the next signal" to "clear", log scale. */
export function VisibilityMeter({ meters }: { meters: number }) {
  const f = visFraction(meters);
  return (
    <div className="vis-meter" role="img" aria-label={`Visibility down to ${meters} metres: ${visibilityLabel(meters).toLowerCase()}`}>
      <div className="vis-track">
        <span className="vis-fill" style={{ ["--f" as string]: String(f) }} />
        <span className="vis-pin" style={{ left: `${f * 100}%` }} />
      </div>
      <div className="vis-scale" aria-hidden="true"><span>20 m</span><span>200 m</span><span>1 km</span><span>10 km</span></div>
    </div>
  );
}

// ---------- route map ----------

/** Where the train probably is, as km along the track, from the likely times. null if not running. */
export function positionKm(stops: PredictedStop[], now = Date.now()): number | null {
  const t = stops.map((s) => parseIST(s.likely).getTime());
  if (now < t[0] || now >= t[t.length - 1]) return null;
  let i = 0;
  while (i < t.length - 1 && t[i + 1] <= now) i++;
  const f = (now - t[i]) / Math.max(1, t[i + 1] - t[i]);
  return stops[i].km + f * (stops[i + 1].km - stops[i].km);
}

type XY = [number, number];

/**
 * The route as a map: the track, fog stretches glowing over it, stops, and where the train
 * probably is. No base map: the shape of the line and the fog on it are the picture.
 */
export function RouteMap({ path, stops, sections, from, to }: {
  path: [number, number, number][];
  stops: PredictedStop[];
  sections: FogSection[];
  from?: string;
  to?: string;
}) {
  const W = 640;
  const geo = useMemo(() => {
    const lats = path.map((p) => p[0]);
    const lons = path.map((p) => p[1]);
    const k = Math.cos(((Math.min(...lats) + Math.max(...lats)) / 2) * Math.PI / 180);
    const x0 = Math.min(...lons) * k, x1 = Math.max(...lons) * k;
    const y0 = -Math.max(...lats), y1 = -Math.min(...lats);
    const pad = 46;
    const spanX = Math.max(x1 - x0, 0.01), spanY = Math.max(y1 - y0, 0.01);
    const scale = Math.min((W - 2 * pad) / spanX, 340 / spanY);
    const H = Math.max(200, Math.min(420, spanY * scale + 2 * pad));
    const ox = (W - spanX * scale) / 2, oy = (H - spanY * scale) / 2;
    const proj = (lat: number, lon: number): XY => [ox + (lon * k - x0) * scale, oy + (-lat - y0) * scale];
    const pts = path.map((p) => ({ xy: proj(p[0], p[1]), km: p[2] }));
    return { H, proj, pts };
  }, [path]);

  const line = (xy: XY[]) => xy.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join("");
  const at = (km: number): XY => {
    const ps = geo.pts;
    let i = 0;
    while (i < ps.length - 2 && ps[i + 1].km < km) i++;
    const a = ps[i], b = ps[i + 1] ?? a;
    const f = b.km > a.km ? Math.max(0, Math.min(1, (km - a.km) / (b.km - a.km))) : 0;
    return [a.xy[0] + f * (b.xy[0] - a.xy[0]), a.xy[1] + f * (b.xy[1] - a.xy[1])];
  };
  const between = (k0: number, k1: number): XY[] => [at(k0), ...geo.pts.filter((p) => p.km > k0 && p.km < k1).map((p) => p.xy), at(k1)];

  const kmOf = new Map(stops.map((s) => [s.code, s.km]));
  const fog = sections.filter((s) => s.added_min >= 5 && kmOf.has(s.from) && kmOf.has(s.to));
  const pos = positionKm(stops);
  const ends = new Set([stops[0].code, stops[stops.length - 1].code, from, to]);
  const labelEvery = stops.length > 14 ? 3 : stops.length > 9 ? 2 : 1;

  return (
    <figure className="route-map">
      <svg viewBox={`0 0 ${W} ${geo.H}`} role="img" aria-label={`Map of the route from ${stops[0].name} to ${stops[stops.length - 1].name}${fog.length ? `, with fog on ${fog.length} stretch${fog.length > 1 ? "es" : ""}` : ""}`}>
        <defs>
          <filter id="glow" x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur stdDeviation="7" />
          </filter>
          <pattern id="grid" width="32" height="32" patternUnits="userSpaceOnUse">
            <circle cx="1" cy="1" r="1" className="rm-dot" />
          </pattern>
        </defs>
        <rect width={W} height={geo.H} fill="url(#grid)" />
        <path d={line(geo.pts.map((p) => p.xy))} className="rm-bed" />
        <path d={line(geo.pts.map((p) => p.xy))} className="rm-route" pathLength={1} />
        {fog.map((s) => {
          const d = line(between(kmOf.get(s.from)!, kmOf.get(s.to)!));
          const heavy = s.added_min >= 20;
          return (
            <g key={`${s.from}-${s.to}`} className={heavy ? "rm-fog heavy" : "rm-fog"}>
              <path d={d} filter="url(#glow)" />
              <path d={d} className="rm-fog-core" />
            </g>
          );
        })}
        {stops.map((s, i) => {
          const [x, y] = at(s.km);
          const big = ends.has(s.code);
          const show = big || i % labelEvery === 0;
          const right = x < W * 0.72;
          return (
            <g key={s.code} className={big ? "rm-stop big" : "rm-stop"} style={{ animationDelay: `${0.6 + i * 0.06}s` }}>
              <circle cx={x} cy={y} r={big ? 6 : 4} />
              {show && (
                <text x={x + (right ? 10 : -10)} y={y + 4} textAnchor={right ? "start" : "end"}>
                  {big ? s.name : s.code}
                </text>
              )}
            </g>
          );
        })}
        {pos !== null && (() => {
          const [x, y] = at(pos);
          return (
            <g className="rm-train">
              <circle cx={x} cy={y} r="16" className="rm-train-pulse" />
              <circle cx={x} cy={y} r="8" className="rm-train-dot" />
            </g>
          );
        })()}
      </svg>
      <figcaption>
        <span className="key key-route" /> Route
        {fog.length > 0 && <><span className="key key-fog" /> Fog slows the train</>}
        {pos !== null && <><span className="key key-train" /> Probably here now</>}
      </figcaption>
    </figure>
  );
}
