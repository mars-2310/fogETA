import { useMemo } from "react";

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

/**
 * Night scene on the line: sky, moon, stars, catenary masts, a train with its headlight
 * cutting through drifting fog. `density` (0..1) thickens the fog and shortens the beam.
 */
export function FogScene({ density = 0.55 }: { density?: number }) {
  const d = Math.max(0, Math.min(1, density));
  const stars = useMemo(() => {
    const rand = rng(7);
    return Array.from({ length: 70 }, () => ({ x: rand() * W, y: rand() * 210, r: 0.6 + rand() * 1.3, t: rand() * 6 }));
  }, []);
  const layers = useMemo(() => ({
    back: fogLayer(11, 250, 90, 14, 170),
    mid: fogLayer(23, 300, 60, 16, 150),
    front: fogLayer(37, 350, 50, 14, 190),
  }), []);

  return (
    <svg className="scene" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false"
      style={{ ["--fog" as string]: String(0.25 + d * 0.75), ["--beam" as string]: String(1 - d * 0.55) }}>
      <defs>
        <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#060b18" />
          <stop offset="0.55" stopColor="#0f1b33" />
          <stop offset="1" stopColor="#24324d" />
        </linearGradient>
        <radialGradient id="moonGlow">
          <stop offset="0" stopColor="#fdf3c8" stopOpacity="0.55" />
          <stop offset="1" stopColor="#fdf3c8" stopOpacity="0" />
        </radialGradient>
        <linearGradient id="beam" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#ffe9a3" stopOpacity="0.85" />
          <stop offset="1" stopColor="#ffe9a3" stopOpacity="0" />
        </linearGradient>
        <filter id="blur" x="-20%" y="-50%" width="140%" height="200%">
          <feGaussianBlur stdDeviation="18" />
        </filter>
      </defs>

      <rect width={W} height={H} fill="url(#sky)" />
      <g className="sc-stars">
        {stars.map((s, i) => <circle key={i} cx={s.x} cy={s.y} r={s.r} style={{ animationDelay: `${-s.t}s` }} />)}
      </g>
      <circle cx="960" cy="90" r="110" fill="url(#moonGlow)" />
      <circle cx="960" cy="90" r="30" className="sc-moon" />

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

      <Train />

      {/* track */}
      <rect x="0" y={TRACK_Y} width={W} height="4" className="sc-rail" />
      <rect x="0" y={TRACK_Y + 6} width={W} height="90" className="sc-ground" />

      <g className="sc-fog sc-fog-mid" filter="url(#blur)"><Puffs puffs={layers.mid} /></g>
      <g className="sc-fog sc-fog-front" filter="url(#blur)"><Puffs puffs={layers.front} /></g>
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
