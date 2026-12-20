import { createContext, useContext, useEffect, useId, useMemo, useState } from "react";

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
const TRAIN_SCALE = 1.5; // big enough to read what's written on it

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

// ---------- trains, by livery ----------

export type TrainKind = "vande" | "amrit" | "rajdhani" | "shatabdi" | "duronto" | "tejas" | "garib" | "humsafar" | "general";

/** Which rake to draw, from the train's name. Everything else is a red LHB rake behind a locomotive. */
export function trainKind(name = ""): TrainKind {
  const n = name.toLowerCase();
  if (/vande\s*bharat/.test(n)) return "vande";
  if (/amrit\s*bharat/.test(n)) return "amrit";
  if (n.includes("rajdhani")) return "rajdhani";
  if (n.includes("shatabdi")) return "shatabdi";
  if (n.includes("duronto")) return "duronto";
  if (n.includes("tejas")) return "tejas";
  if (n.includes("garib")) return "garib";
  if (n.includes("humsafar")) return "humsafar";
  return "general";
}

interface Livery {
  body: string;
  band?: string; // a second colour: round the windows, or the upper half ("upper: true")
  upper?: boolean;
  stripe: string;
  stripe2?: string;
  roof: string;
  ink: string; // lettering on the body
  coaches: string[]; // coach codes, back to front
  front: "loco" | "vande" | "amrit";
  loco: { body: string; band: string; stripe: string; ink: string; bandInk: string };
}

const WAP7 = { body: "#d5d9de", band: "#b3202a", stripe: "#22407a", ink: "#1c2433", bandInk: "#ffffff" }; // the usual electric loco
const LIVERY: Record<TrainKind, Livery> = {
  vande: { body: "#f2f4f7", band: "#1a2333", stripe: "#2458b8", stripe2: "#2458b8", roof: "#c5cad2", ink: "#1d3d7a",
    coaches: ["C5", "C4", "C3", "C2", "E1"], front: "vande", loco: WAP7 },
  amrit: { body: "#e8702a", band: "#80868f", upper: true, stripe: "#ffffff", roof: "#565c66", ink: "#ffffff",
    coaches: ["GS", "S3", "S2", "S1", "GS"], front: "amrit",
    loco: { body: "#e8702a", band: "#80868f", stripe: "#ffffff", ink: "#ffffff", bandInk: "#ffffff" } },
  rajdhani: { body: "#a5141d", band: "#efe2bf", stripe: "#e2b44a", roof: "#5f636c", ink: "#f6e7c1",
    coaches: ["B3", "B2", "B1", "A1", "H1"], front: "loco", loco: WAP7 },
  shatabdi: { body: "#29508f", band: "#d3d8df", stripe: "#f2c230", roof: "#5f636c", ink: "#ffffff",
    coaches: ["C4", "C3", "C2", "C1", "E1"], front: "loco", loco: WAP7 },
  duronto: { body: "#e6d544", band: "#4f9f45", stripe: "#2c7436", roof: "#5f636c", ink: "#1f4d22",
    coaches: ["B3", "B2", "B1", "A1", "H1"], front: "loco", loco: WAP7 },
  tejas: { body: "#d8891f", band: "#3b2a1b", stripe: "#f5d27a", roof: "#5f636c", ink: "#2b1d10",
    coaches: ["C3", "C2", "C1", "E1", "E2"], front: "loco", loco: WAP7 },
  garib: { body: "#3d9850", band: "#f0d64a", stripe: "#1d5c2e", roof: "#5f636c", ink: "#ffffff",
    coaches: ["G4", "G3", "G2", "G1", "J1"], front: "loco", loco: WAP7 },
  humsafar: { body: "#2a4e9c", band: "#e8742c", upper: true, stripe: "#f3f3f3", roof: "#5f636c", ink: "#ffffff",
    coaches: ["B4", "B3", "B2", "B1", "B5"], front: "loco", loco: WAP7 },
  general: { body: "#a3222a", stripe: "#e2e4e7", stripe2: "#e2e4e7", roof: "#5f636c", ink: "#ffffff",
    coaches: ["S4", "S3", "B1", "A1", "GS"], front: "loco", loco: WAP7 },
};

type Paint = (hex: string) => string;

/** Prefix for this scene's SVG ids, so two scenes on one page don't share gradients. */
const SceneId = createContext("s");

/** What's written on the train: its number, name and ends, as on the coach boards. */
export interface TrainLabel { number: string; name: string; from: string; to: string }

const upper = (t: string) => t.toUpperCase()
  .replace(/\bEXPRESS\b/g, "EXP").replace(/\bSUPERFAST\b/g, "SF").replace(/\bJUNCTION\b/g, "JN")
  .replace(/\s*-\s*/g, " – ").replace(/\s{2,}/g, " ").trim();

/** Text squeezed to fit `w` if it would run longer (Barlow Condensed is about 0.44 em a letter). */
function Fit({ x, y, w, size, fill, text, anchor = "middle", hindi }: {
  x: number; y: number; w: number; size: number; fill: string; text: string; anchor?: "start" | "middle"; hindi?: boolean;
}) {
  const long = text.length * size * (hindi ? 0.6 : 0.44) > w;
  return (
    <text x={x} y={y} fontSize={size} fill={fill} textAnchor={anchor} className={hindi ? "sc-hi" : "sc-text"}
      {...(long ? { textLength: w, lengthAdjust: "spacingAndGlyphs" } : {})}>{text}</text>
  );
}

function Coach({ x, l, paint, vande, code, board }: { x: number; l: Livery; paint: Paint; vande?: boolean; code: string; board?: string }) {
  return (
    <g transform={`translate(${x}, 0)`}>
      <rect x="2" y="283" width="94" height="5" rx="2.5" fill={paint(l.roof)} />
      <rect x="0" y="286" width="98" height="34" rx="5" fill={paint(l.body)} className="sc-body" />
      {l.band && (l.upper
        ? <rect x="0" y="286" width="98" height="13" rx="5" fill={paint(l.band)} />
        : <rect x="0" y="294.5" width="98" height="11" fill={paint(l.band)} />)}
      {vande
        ? <><rect x="11" y="296" width="76" height="8" rx="2" className="sc-glass" /><rect x="11" y="296" width="76" height="8" rx="2" className="sc-window" /></>
        : [14, 33, 52, 71].map((wx) => (
          <g key={wx}><rect x={wx} y="296" width="13" height="8" rx="2" className="sc-glass" /><rect x={wx} y="296" width="13" height="8" rx="2" className="sc-window" /></g>
        ))}
      {/* doors at both ends */}
      <rect x="2.5" y="291" width="6" height="24" rx="1" className="sc-door" />
      <rect x="89.5" y="291" width="6" height="24" rx="1" className="sc-door" />
      {/* the destination board above the windows */}
      {board && <>
        <rect x="11" y="287.6" width="76" height="6.6" rx="1" fill={paint("#f4efdc")} />
        <Fit x={49} y={292.8} w={72} size={5.4} fill={paint("#141414")} text={board} />
      </>}
      <Fit x={11} y={308.4} w={14} size={4.4} fill={paint(l.ink)} text={code} anchor="start" />
      <rect x="0" y="309.5" width="98" height="2.5" fill={paint(l.stripe)} />
      {l.stripe2 && <rect x="0" y="314" width="98" height="2" fill={paint(l.stripe2)} />}
      <Bogies />
    </g>
  );
}

/** Underframe and wheels. `from`/`to`: where the frame runs, so it never sticks out past the body. */
function Bogies({ at = [14, 26, 72, 84], from = 6, to = 92 }: { at?: number[]; from?: number; to?: number }) {
  return (
    <g className="sc-under">
      <rect x={from} y="320" width={to - from} height="4" />
      {at.map((wx) => <circle key={wx} cx={wx} cy="326" r="4" />)}
    </g>
  );
}

/**
 * A locomotive facing right (or left with `flip`), boxy (WAP-7) or with a sloping nose (WAP-5,
 * Amrit Bharat), lettered भारतीय रेल / INDIAN RAILWAYS, with the train number on the front.
 */
function Loco({ x, c, paint, sleek, flip, number, title = "INDIAN RAILWAYS" }: {
  x: number; c: Livery["loco"]; paint: Paint; sleek?: boolean; flip?: boolean; number?: string; title?: string;
}) {
  const id = `${useContext(SceneId)}loco${flip ? "r" : "f"}`;
  // Rounded at the back, the nose sloping back above a vertical buffer beam (no forward lean).
  const body = sleek
    ? "M0 289 q0 -3 3 -3 h55 q19 0 24 18 v16 h-82 z"
    : "M0 289 q0 -3 3 -3 h67 q10 0 12 8 v26 h-82 z";
  // The lettering is drawn unflipped, centred on the body, so it reads the right way on either end.
  const mid = flip ? 44 : 38;
  return (
    <>
      <g transform={flip ? `translate(${x + 82}, 0) scale(-1, 1)` : `translate(${x}, 0)`}>
        <clipPath id={id}><path d={body} /></clipPath>
        <rect x="5" y="282" width="60" height="5" rx="2" fill={paint("#4a4f58")} />
        <path d={body} fill={paint(c.body)} className="sc-body" />
        {/* bands and stripes follow the body's outline instead of poking out past the nose */}
        <g clipPath={`url(#${id})`}>
          <rect x="0" y="297" width="82" height="8" fill={paint(c.band)} />
          <rect x="0" y="312" width="82" height="3" fill={paint(c.stripe)} />
        </g>
        <path d={sleek ? "M60 290 h9 q7 2 10 11 h-19 z" : "M66 290 h11 q3 0 3 3 v8 h-14 z"} className="sc-glass" />
        {number && <>
          {/* train number board on the nose */}
          <rect x="61" y="306" width="19" height="5.6" rx="1" fill={paint("#11151c")} />
          <text x="70.5" y="310.4" fontSize="4.6" textAnchor="middle" className="sc-led"
            transform={flip ? "translate(141, 0) scale(-1, 1)" : undefined}>{number}</text>
        </>}
        <Bogies at={[12, 26, 56, 70]} from={5} to={77} />
      </g>
      <g transform={`translate(${x}, 0)`}>
        <Fit x={mid} y={295} w={50} size={6.4} fill={paint(c.ink)} text="भारतीय रेल" hindi />
        <Fit x={mid} y={303.2} w={54} size={5.6} fill={paint(c.bandInk)} text={title} />
      </g>
    </>
  );
}

/** The Vande Bharat driving car: one long aerodynamic nose, no locomotive. */
function VandeNose({ x, l, paint, number }: { x: number; l: Livery; paint: Paint; number?: string }) {
  return (
    <g transform={`translate(${x}, 0)`}>
      <path d="M2 283 h50 q10 0 18 3 h-68 z" fill={paint(l.roof)} />
      <path d="M0 286 h52 q30 0 44 22 q3 6 2 12 h-98 z" fill={paint(l.body)} className="sc-body" />
      <path d="M58 289 q22 3 32 16 h-14 q-8 -10 -18 -12 z" className="sc-glass" />
      {number && <text x="72" y="295.6" fontSize="4.4" textAnchor="middle" className="sc-led">{number}</text>}
      <rect x="9" y="296" width="42" height="8" rx="2" className="sc-glass" />
      <rect x="9" y="296" width="42" height="8" rx="2" className="sc-window" />
      <Fit x={30} y={294.4} w={40} size={5.6} fill={paint(l.ink)} text="VANDE BHARAT" />
      <Fit x={30} y={308.8} w={40} size={5} fill={paint(l.ink)} text="भारतीय रेल" hindi />
      <path d="M0 309.5 h80 q8 0 14 -6 l2 3 q-6 7 -16 8 h-80 z" fill={paint(l.stripe)} />
      <Bogies at={[14, 26, 66, 78]} />
    </g>
  );
}

function Train({ kind, paint, label }: { kind: TrainKind; paint: Paint; label?: TrainLabel }) {
  const id = useContext(SceneId);
  const l = LIVERY[kind];
  const lamp = l.front === "vande" ? { x: 614, y: 313 } : l.front === "amrit" ? { x: 601, y: 308 } : { x: 601, y: 306 };
  // Boards alternate, as you'd read them walking along the platform: number and ends, then the name.
  const ends = label && `${label.number} ${upper(label.from)} – ${upper(label.to)}`;
  const name = label && upper(label.name);
  return (
    <g className="sc-train">
      <g transform={`translate(0 ${TRACK_Y}) scale(${TRAIN_SCALE}) translate(0 ${-TRACK_Y})`}>
        {/* headlight beam, pointing the way the train travels */}
        <polygon className="sc-beam" points={`${lamp.x},${lamp.y - 6} 1010,${lamp.y - 44} 1010,${lamp.y + 32}`} fill={`url(#${id}beam)`}
          style={{ transformOrigin: `${lamp.x}px ${lamp.y}px` }} />
        {l.front === "amrit" && <Loco x={-88} c={l.loco} paint={paint} sleek flip number={label?.number} title="AMRIT BHARAT" />}
        {l.coaches.map((code, c) => (
          <Coach key={c} x={c * 104} l={l} paint={paint} vande={l.front === "vande"} code={code}
            board={label && (c % 2 ? name : ends)} />
        ))}
        {l.front === "vande" ? <VandeNose x={520} l={l} paint={paint} number={label?.number} />
          : <Loco x={520} c={l.loco} paint={paint} sleek={l.front === "amrit"} number={label?.number}
            title={l.front === "amrit" ? "AMRIT BHARAT" : "INDIAN RAILWAYS"} />}
        <circle cx={lamp.x} cy={lamp.y} r="3.5" className="sc-headlamp" />
      </g>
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
export function FogScene({ density = 0.55, when, lat, lon, visibility, kind = "general", label }: {
  density?: number;
  kind?: TrainKind;
  label?: TrainLabel;
  when?: Date;
  lat?: number;
  lon?: number;
  visibility?: number | null;
}) {
  const now = useNow(when);
  const id = useId().replace(/:/g, "");
  const d = visibility != null
    ? clamp01((Math.log10(10000) - Math.log10(Math.max(visibility, 20))) / (Math.log10(10000) - Math.log10(20)))
    : clamp01(density);
  const sun = sunPosition(now, lat ?? DEFAULT_PLACE.lat, lon ?? DEFAULT_PLACE.lon);
  const el = sun.elevation;
  const day = clamp01((el + 6) / 14); // 0 at night, 1 in full daylight
  const fogColor = mix(hex("#283244"), hex("#c9d1da"), day);
  const sky = skyAt(el).map((c) => mix(c, fogColor, d * 0.85));
  const tone = (night: string, noon: string) => css(mix(mix(hex(night), hex(noon), day), fogColor, d * 0.45));
  // A livery colour as it looks now: darker at night, washed out in fog.
  const paint: Paint = (h) => css(mix(mix(hex(h), hex("#0a1020"), (1 - day) * 0.6), fogColor, d * 0.45));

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
    <SceneId.Provider value={id}>
    <svg className="scene" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false" style={vars}>
      <defs>
        <linearGradient id={`${id}sky`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={css(sky[0])} />
          <stop offset="0.55" stopColor={css(sky[1])} />
          <stop offset="1" stopColor={css(sky[2])} />
        </linearGradient>
        <radialGradient id={`${id}moonGlow`}>
          <stop offset="0" stopColor="#fdf3c8" stopOpacity="0.55" />
          <stop offset="1" stopColor="#fdf3c8" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}sunGlow`}>
          <stop offset="0" stopColor={el < 6 ? "#ffc078" : "#fff4d6"} stopOpacity="0.8" />
          <stop offset="1" stopColor={el < 6 ? "#ffc078" : "#fff4d6"} stopOpacity="0" />
        </radialGradient>
        <linearGradient id={`${id}beam`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#ffe9a3" stopOpacity="0.85" />
          <stop offset="1" stopColor="#ffe9a3" stopOpacity="0" />
        </linearGradient>
        <linearGradient id={`${id}scrim`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#050a16" stopOpacity="0.6" />
          <stop offset="0.42" stopColor="#050a16" stopOpacity="0" />
        </linearGradient>
        <filter id={`${id}blur`} x="-20%" y="-50%" width="140%" height="200%">
          <feGaussianBlur stdDeviation="18" />
        </filter>
      </defs>

      <rect width={W} height={H} fill={`url(#${id}sky)`} />
      <g className="sc-stars">
        {stars.map((s, i) => <circle key={i} cx={s.x} cy={s.y} r={s.r} style={{ animationDelay: `${-s.t}s` }} />)}
      </g>
      {el > -8 && (
        // In fog the sun is a pale, flat disc you can look straight at.
        <g opacity={clamp01((el + 8) / 8) * (1 - d * 0.55)}>
          <circle cx={sunX} cy={sunY} r={120 - d * 40} fill={`url(#${id}sunGlow)`} opacity={1 - d * 0.6} />
          <circle cx={sunX} cy={sunY} r="28" fill={d > 0.6 ? "#f3efe4" : el < 6 ? "#ffd08a" : "#fffaf0"} />
        </g>
      )}
      <g opacity={(1 - day) * (1 - d * 0.75)}>
        <circle cx="960" cy="90" r="110" fill={`url(#${id}moonGlow)`} />
        <circle cx="960" cy="90" r="30" className="sc-moon" />
      </g>

      {/* distant tree line */}
      <path className="sc-hills" d="M0 300 C120 270 200 285 300 276 S500 262 620 280 S860 268 980 282 S1140 270 1200 278 V420 H0 Z" />

      <g className="sc-fog sc-fog-back" filter={`url(#${id}blur)`}><Puffs puffs={layers.back} /></g>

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

      <Train kind={kind} paint={paint} label={label} />

      {/* track */}
      <rect x="0" y={TRACK_Y} width={W} height="4" className="sc-rail" />
      <rect x="0" y={TRACK_Y + 6} width={W} height="90" className="sc-ground" />

      <g className="sc-fog sc-fog-mid" filter={`url(#${id}blur)`}><Puffs puffs={layers.mid} /></g>
      <g className="sc-fog sc-fog-front" filter={`url(#${id}blur)`}><Puffs puffs={layers.front} /></g>
      {/* keep the headline readable on a bright sky */}
      <rect width={W} height={H} fill={`url(#${id}scrim)`} opacity={Math.max(day, d * 0.6)} />
    </svg>
    </SceneId.Provider>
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
