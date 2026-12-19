import { useEffect, useMemo, useState } from "react";

/** Deterministic pseudo-random numbers, so the scene looks the same on every render. */
function rng(seed: number) {
  let s = seed;
  return () => {
    s = (s * 16807) % 2147483647;
    return (s - 1) / 2147483646;
  };
}

const W = 1200;
const H = 420;
const TRACK_Y = 330;

/** Soft fog puffs for one layer, laid out over one screen width and drawn twice so it loops. */
function fogLayer(seed: number, y: number, spread: number, n: number, r: number) {
  const rand = rng(seed);
  return Array.from({ length: n }, () => ({
    cx: rand() * W,
    cy: y + (rand() - 0.5) * spread,
    rx: r * (0.7 + rand() * 0.8),
    ry: r * (0.18 + rand() * 0.14),
    o: 0.35 + rand() * 0.5,
  }));
}

function Puffs({ puffs }: { puffs: ReturnType<typeof fogLayer> }) {
  return (
    <>
      {[0, W].map((dx) => puffs.map((p, i) => (
        <ellipse key={`${dx}-${i}`} cx={p.cx + dx} cy={p.cy} rx={p.rx} ry={p.ry} opacity={p.o} />
      )))}
    </>
  );
}

function Train() {
  const coaches = [0, 1, 2, 3, 4];
  return (
    <g className="sc-train">
      {/* headlight beam, pointing the way the train travels */}
      <polygon className="sc-beam" points="602,300 1000,262 1000,338" fill="url(#beam)" />
      {coaches.map((c) => (
        <g key={c} transform={`translate(${c * 104}, 0)`}>
          <rect x="0" y="286" width="98" height="34" rx="5" className="sc-coach" />
          {[10, 30, 50, 70].map((x) => <rect key={x} x={x} y="294" width="13" height="9" rx="2" className="sc-window" />)}
          <rect x="0" y="312" width="98" height="3" className="sc-stripe" />
        </g>
      ))}
      {/* locomotive */}
      <path d="M520 286 h58 q20 0 24 18 l2 16 h-84 z" className="sc-coach" />
      <rect x="560" y="292" width="22" height="10" rx="2" className="sc-window" />
      <circle cx="600" cy="308" r="4" className="sc-headlamp" />
      <rect x="520" y="312" width="84" height="3" className="sc-stripe" />
    </g>
  );
}

// ---------- sky and light from the real sun ----------

const RAD = Math.PI / 180;

/** Sun elevation (degrees) and hour angle (radians, negative in the morning) at a place and time. */
export function sunPosition(when: Date, lat: number, lon: number) {
  const days = when.getTime() / 86_400_000 - 10957.5; // since J2000.0
  const g = (357.529 + 0.98560028 * days) * RAD;
  const q = 280.459 + 0.98564736 * days;
  const L = (q + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)) * RAD;
  const e = (23.439 - 0.00000036 * days) * RAD;
  const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L));
  const dec = Math.asin(Math.sin(e) * Math.sin(L));
  const gmst = (((18.697374558 + 24.06570982441908 * days) % 24) + 24) % 24;
  let ha = (gmst * 15 + lon) * RAD - ra;
  ha = Math.atan2(Math.sin(ha), Math.cos(ha));
  const el = Math.asin(Math.sin(lat * RAD) * Math.sin(dec) + Math.cos(lat * RAD) * Math.cos(dec) * Math.cos(ha));
  return { elevation: el / RAD, hourAngle: ha };
}

type RGB = [number, number, number];
const hex = (h: string): RGB => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)) as RGB;
const mix = (a: RGB, b: RGB, t: number): RGB => a.map((v, i) => v + (b[i] - v) * t) as RGB;
const css = (c: RGB) => `rgb(${c.map(Math.round).join(",")})`;

/** Sky colours (top, middle, horizon) by sun elevation: night, twilight, golden hour, day. */
const SKY: [number, string[]][] = [
  [-12, ["#060b18", "#0f1b33", "#24324d"]],
  [-4, ["#121a38", "#33305a", "#7d4c60"]],
  [2, ["#2a4270", "#a4677a", "#f2a35e"]],
  [12, ["#4a7cb8", "#8db2da", "#cfe0ee"]],
];

function skyAt(el: number): RGB[] {
  if (el <= SKY[0][0]) return SKY[0][1].map(hex);
  for (let i = 1; i < SKY.length; i++) {
    if (el <= SKY[i][0]) {
      const t = (el - SKY[i - 1][0]) / (SKY[i][0] - SKY[i - 1][0]);
      return SKY[i][1].map((c, k) => mix(hex(SKY[i - 1][1][k]), hex(c), t));
    }
  }
  return SKY[SKY.length - 1][1].map(hex);
}

const clamp01 = (x: number) => Math.max(0, Math.min(1, x));
const DEFAULT_PLACE = { lat: 26.45, lon: 80.33 }; // the Indo-Gangetic plain, where the fog is

/** "Now", ticking once a minute, so the sky follows the clock while the page is open. */
function useNow(fixed?: Date) {
  const [now, setNow] = useState(() => fixed ?? new Date());
  useEffect(() => {
    if (fixed) { setNow(fixed); return; }
    const id = window.setInterval(() => setNow(new Date()), 60_000);
    return () => window.clearInterval(id);
  }, [fixed?.getTime()]); // eslint-disable-line react-hooks/exhaustive-deps
  return now;
}

/**
 * The train on the line, lit for the moment it's in: the sky, sun or moon and stars follow the
 * real sun position at `when` (default: now) over `lat`/`lon`, and the fog follows `visibility`
 * in metres (or `density`, 0..1, when there's no reading). The headlight shortens in thick fog.
 */
export function FogScene({ density = 0.55, when, lat, lon, visibility }: {
  density?: number;
  when?: Date;
  lat?: number;
  lon?: number;
  visibility?: number | null;
}) {
  const now = useNow(when);
  const d = visibility != null
    ? clamp01((Math.log10(10000) - Math.log10(Math.max(visibility, 20))) / (Math.log10(10000) - Math.log10(20)))
    : clamp01(density);
  const sun = sunPosition(now, lat ?? DEFAULT_PLACE.lat, lon ?? DEFAULT_PLACE.lon);
  const el = sun.elevation;
  const day = clamp01((el + 6) / 14); // 0 at night, 1 in full daylight
  const fogColor = mix(hex("#283244"), hex("#c9d1da"), day);
  const sky = skyAt(el).map((c) => mix(c, fogColor, d * 0.85));
  const tone = (night: string, noon: string) => css(mix(mix(hex(night), hex(noon), day), fogColor, d * 0.45));

  // The sun crosses the sky with the hour angle: rising on the left, setting on the right.
  const sunX = 600 + Math.max(-1.25, Math.min(1.25, sun.hourAngle / (Math.PI / 2))) * 440;
  const sunY = 300 - Math.max(-6, el) * 5.2;

  const stars = useMemo(() => {
    const rand = rng(7);
    return Array.from({ length: 70 }, () => ({ x: rand() * W, y: rand() * 210, r: 0.6 + rand() * 1.3, t: rand() * 6 }));
  }, []);
  const layers = useMemo(() => ({
    back: fogLayer(11, 250, 90, 14, 170),
    mid: fogLayer(23, 300, 60, 16, 150),
    front: fogLayer(37, 350, 50, 14, 190),
  }), []);

  const vars = {
    "--fog": String(0.04 + d * 0.96),
    "--beam": String((1 - d * 0.55) * (1 - day * 0.8)),
    "--stars": String((1 - day) * (1 - d) ** 1.5),
    "--lit": String(1 - day * 0.75),
    "--fogc": css(mix(fogColor, hex("#ffffff"), 0.35 + day * 0.3)),
    "--hills": tone("#0a1426", "#55665e"),
    "--masts": tone("#0d1830", "#3d4858"),
    "--wire": tone("#2a3c5e", "#4d5868"),
    "--ground": tone("#060b17", "#46503f"),
    "--rail": tone("#2b3d60", "#5d6470"),
    "--coach": tone("#1a2945", "#2d4f86"),
    "--coach-edge": tone("#2c4069", "#1c3560"),
  } as Record<string, string>;

  return (
    <svg className="scene" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false" style={vars}>
      <defs>
        <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={css(sky[0])} />
          <stop offset="0.55" stopColor={css(sky[1])} />
          <stop offset="1" stopColor={css(sky[2])} />
        </linearGradient>
        <radialGradient id="moonGlow">
          <stop offset="0" stopColor="#fdf3c8" stopOpacity="0.55" />
          <stop offset="1" stopColor="#fdf3c8" stopOpacity="0" />
        </radialGradient>
        <radialGradient id="sunGlow">
          <stop offset="0" stopColor={el < 6 ? "#ffc078" : "#fff4d6"} stopOpacity="0.8" />
          <stop offset="1" stopColor={el < 6 ? "#ffc078" : "#fff4d6"} stopOpacity="0" />
        </radialGradient>
        <linearGradient id="beam" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#ffe9a3" stopOpacity="0.85" />
          <stop offset="1" stopColor="#ffe9a3" stopOpacity="0" />
        </linearGradient>
        <linearGradient id="scrim" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#050a16" stopOpacity="0.6" />
          <stop offset="0.7" stopColor="#050a16" stopOpacity="0" />
        </linearGradient>
        <filter id="blur" x="-20%" y="-50%" width="140%" height="200%">
          <feGaussianBlur stdDeviation="18" />
        </filter>
      </defs>

      <rect width={W} height={H} fill="url(#sky)" />
      <g className="sc-stars">
        {stars.map((s, i) => <circle key={i} cx={s.x} cy={s.y} r={s.r} style={{ animationDelay: `${-s.t}s` }} />)}
      </g>
      {el > -8 && (
        // In fog the sun is a pale, flat disc you can look straight at.
        <g opacity={clamp01((el + 8) / 8) * (1 - d * 0.55)}>
          <circle cx={sunX} cy={sunY} r={120 - d * 40} fill="url(#sunGlow)" opacity={1 - d * 0.6} />
          <circle cx={sunX} cy={sunY} r="28" fill={d > 0.6 ? "#f3efe4" : el < 6 ? "#ffd08a" : "#fffaf0"} />
        </g>
      )}
      <g opacity={(1 - day) * (1 - d * 0.75)}>
        <circle cx="960" cy="90" r="110" fill="url(#moonGlow)" />
        <circle cx="960" cy="90" r="30" className="sc-moon" />
      </g>

      {/* distant tree line */}
      <path className="sc-hills" d="M0 300 C120 270 200 285 300 276 S500 262 620 280 S860 268 980 282 S1140 270 1200 278 V420 H0 Z" />

      <g className="sc-fog sc-fog-back" filter="url(#blur)"><Puffs puffs={layers.back} /></g>

      {/* catenary masts and wire */}
      <g className="sc-masts">
        {Array.from({ length: 9 }, (_, i) => i * 150 + 40).map((x) => (
          <g key={x}>
            <rect x={x} y="238" width="4" height="92" />
            <rect x={x - 10} y="244" width="30" height="3" />
          </g>
        ))}
        <path d="M0 262 Q75 268 150 262 T300 262 T450 262 T600 262 T750 262 T900 262 T1050 262 T1200 262" fill="none" />
      </g>
      {/* thick fog swallows everything beyond a few masts */}
      <rect width={W} height={H} fill={css(fogColor)} opacity={d * 0.5} />

      <Train />

      {/* track */}
      <rect x="0" y={TRACK_Y} width={W} height="4" className="sc-rail" />
      <rect x="0" y={TRACK_Y + 6} width={W} height="90" className="sc-ground" />

      <g className="sc-fog sc-fog-mid" filter="url(#blur)"><Puffs puffs={layers.mid} /></g>
      <g className="sc-fog sc-fog-front" filter="url(#blur)"><Puffs puffs={layers.front} /></g>
      {/* keep the headline readable on a bright sky */}
      <rect width={W} height={H} fill="url(#scrim)" opacity={Math.max(day, d * 0.6)} />
    </svg>
  );
}

/** Small animated train in fog, for loading states. */
export function TrainLoader({ label }: { label: string }) {
  return (
    <div className="loader" role="status">
      <svg viewBox="0 0 240 60" aria-hidden="true" focusable="false">
        <g className="ld-train">
          <polygon points="122,32 200,22 200,44" fill="url(#ldbeam)" />
          {[0, 34, 68].map((x) => <rect key={x} x={x} y="24" width="30" height="16" rx="3" />)}
          <path d="M102 24 h14 q6 0 7 8 v8 h-21 z" />
          <circle cx="121" cy="33" r="2" className="ld-lamp" />
        </g>
        <rect x="0" y="42" width="240" height="2" className="ld-rail" />
        <defs>
          <linearGradient id="ldbeam" x1="0" x2="1">
            <stop offset="0" stopColor="#ffe9a3" stopOpacity="0.8" />
            <stop offset="1" stopColor="#ffe9a3" stopOpacity="0" />
          </linearGradient>
        </defs>
        <g className="ld-fog">
          <ellipse cx="40" cy="36" rx="40" ry="9" />
          <ellipse cx="150" cy="38" rx="50" ry="10" />
          <ellipse cx="260" cy="36" rx="40" ry="9" />
          <ellipse cx="370" cy="38" rx="50" ry="10" />
        </g>
      </svg>
      <span>{label}</span>
    </div>
  );
}

/** The FogETA mark: a headlamp shining through fog lines. */
export function Logo() {
  return (
    <svg className="logo" viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <rect width="32" height="32" rx="8" fill="#f2c230" />
      <circle cx="12" cy="13" r="5" fill="#0b1222" />
      <circle cx="12" cy="13" r="2.2" fill="#fff6d0" />
      <path d="M17 11 L28 8 M17 15 L28 18" stroke="#0b1222" strokeWidth="2" strokeLinecap="round" />
      <path d="M5 23 H27 M9 27 H23" stroke="#0b1222" strokeWidth="2.2" strokeLinecap="round" opacity="0.55" />
    </svg>
  );
}
