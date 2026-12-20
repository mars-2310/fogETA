import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, type Pace, type Trip as TripData, type TripChange, type TripLeg, type Watch } from "../api";
import { Delay, ErrorNote, Loading, Page, StationField, useStations } from "../components/ui";
import { dayKey, dayLabel, delayText, duration, hhmm, istDate, isLate, parseIST } from "../time";

/** A train you could take on one stretch of the trip. */
type Option = { number: string; name: string; dep: string; arr: string; from: string; to: string };

const MAX_STOPS = 6; // five trains
const CHANGE_MIN = 15;
const ms = (iso: string) => parseIST(iso).getTime();
const legKey = (o: Option) => `${o.number}.${o.from}.${o.to}.${o.dep}`;
/** Same train on the same run: lists give arrival or departure time at the station, a few minutes apart. */
const sameLeg = (o: Option, leg: string) => {
  const [number, a, b, dep] = leg.split(".");
  return o.number === number && o.from === a && o.to === b && !!dep && Math.abs(ms(o.dep) - ms(dep)) <= 30 * 60_000;
};
const nextDay = (d: string) => istDateFrom(d, 1);
/** A stop is "CNB", or "CNB>CPA": arrive at Kanpur Central, next train from Kanpur Anwarganj. */
const arrOf = (stop: string) => stop.split(">")[0];
const depOf = (stop: string) => (stop.includes(">") ? stop.split(">")[1] : stop.split(">")[0]);
/** Rough minutes to cross town between two stations, on top of the usual change (as the server reckons it). */
const acrossTown = (km: number | null | undefined) => Math.round(8 + 4 * (km ?? 6));
type Near = { code: string; name: string; km: number | null };

function istDateFrom(d: string, add: number) {
  const t = new Date(`${d}T12:00:00+05:30`).getTime() + add * 86_400_000;
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(t);
}

/**
 * Plan a trip on several trains, like adding stops in a map app: pick a train for each stretch,
 * then see the chance of making every change if fog makes the first train late, and which later
 * trains you could still catch if you don't.
 */
export default function Trip() {
  const [params, setParams] = useSearchParams();
  const date = params.get("date") ?? istDate(0);
  const pace = (["quick", "normal", "luggage"].includes(params.get("pace") ?? "") ? params.get("pace") : "normal") as Pace;
  const watchId = params.get("watch");
  const stops = useMemo(() => {
    const s = (params.get("stops") ?? "").split(",").map((x) => x.trim().toUpperCase());
    // Only change stations can have a second station.
    s.forEach((x, i) => { if (x.includes(">") && (i === 0 || i === s.length - 1)) s[i] = arrOf(x); });
    while (s.length < 2) s.push("");
    return s.slice(0, MAX_STOPS);
  }, [params]);
  const legs = useMemo(() => {
    const l = (params.get("legs") ?? "").split("~");
    return stops.slice(1).map((_, i) => l[i] ?? "");
  }, [params, stops]);
  const [arrivals, setArrivals] = useState<Record<number, string>>({});
  const [nearKm, setNearKm] = useState<Record<string, number | null>>({}); // "CNB>CPA" -> km
  const stations = useStations();

  const update = (next: { stops?: string[]; legs?: string[]; date?: string; pace?: Pace; watch?: string | null }) => {
    const p = new URLSearchParams(params);
    if (next.stops) p.set("stops", next.stops.join(","));
    if (next.legs) p.set("legs", next.legs.join("~"));
    if (next.date) p.set("date", next.date);
    if (next.pace) p.set("pace", next.pace);
    if (next.watch !== undefined) { if (next.watch) p.set("watch", next.watch); else p.delete("watch"); }
    // A changed trip is a different trip: stop showing the old watch.
    else if (next.stops || next.legs || next.date || next.pace) p.delete("watch");
    setParams(p, { replace: true });
  };
  const setStop = (i: number, code: string) => {
    if (code === stops[i] || code === arrOf(stops[i])) return;
    const s = [...stops]; s[i] = code; // a new arrival station drops the other station too
    // Trains on the stretches either side of this stop no longer fit.
    update({ stops: s, legs: legs.map((l, k) => (k === i - 1 || k >= i ? "" : l)) });
  };
  /** The next train leaves from `code` instead ("" = choosing; null = the same station). */
  const setLeaveFrom = (i: number, code: string | null) => {
    const s = [...stops]; s[i] = code === null ? arrOf(stops[i]) : `${arrOf(stops[i])}>${code}`;
    if (s[i] === stops[i]) return;
    update({ stops: s, legs: legs.map((l, k) => (k >= i ? "" : l)) });
  };
  const addStop = () => update({ stops: [...stops.slice(0, -1), "", stops[stops.length - 1]], legs: [...legs.slice(0, -1), "", ""] });
  // Dropping a change station joins the two stretches around it into one, with no train chosen yet.
  const removeStop = (i: number) => update({ stops: stops.filter((_, k) => k !== i), legs: [...legs.slice(0, i - 1), "", ...legs.slice(i + 1)] });
  const pickLeg = (i: number, leg: string) => {
    if (leg === legs[i]) return;
    // Later trains were chosen to fit the old one: choose them again.
    update({ legs: legs.map((l, k) => (k === i ? leg : k > i ? "" : l)) });
  };

  const ready = stops.every((x) => arrOf(x) && depOf(x)) && legs.every(Boolean);
  const [trip, setTrip] = useState<TripData | null>(null);
  const [error, setError] = useState("");
  const legText = legs.join("~");
  useEffect(() => {
    if (!ready) { setTrip(null); return; }
    let live = true;
    setTrip(null); setError("");
    api.trip(legText, pace).then((t) => live && setTrip(t)).catch((e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [ready, legText, pace]);

  // A watched trip: its latest check replaces the one-off forecast above.
  const watch = useWatch(watchId);
  const shown = watch?.trip ?? trip;

  useEffect(() => { document.title = "Plan a trip with changes: FogETA"; }, []);

  const worst = shown?.changes.reduce((w, c) => Math.min(w, c.chance), 1) ?? 1;
  return (
    <Page density={shown ? 0.35 + (1 - worst) * 0.6 : 0.55} hero={<>
      <Link className="back" to="/?tab=journey"><span aria-hidden="true">←</span> Journeys</Link>
      <h1 className="hero-title small">Will I make my connection?</h1>
      <p className="hero-sub">Add the stations where you change trains and pick your trains. FogETA works out the chance of making each change if fog makes the first train late, and what you can still catch if you don't.</p>
    </>}>
      <div className="panel rise">
        <ol className="trip-stops">
          {stops.map((code, i) => (
            <li key={i} className="trip-stop">
              <span className={i === 0 ? "ts-dot start" : i === stops.length - 1 ? "ts-dot end" : "ts-dot"} aria-hidden="true" />
              <div className="ts-fields">
                <StationField id={`stop-${i}`} labelText={i === 0 ? "From" : i === stops.length - 1 ? "To" : `Change at (stop ${i})`}
                  value={arrOf(code)} onChange={(c) => c && setStop(i, c)} stations={stations} />
                {i > 0 && i < stops.length - 1 && arrOf(code) && (
                  code.includes(">")
                    ? <NearbyPicker id={`near-${i}`} at={arrOf(code)} value={depOf(code)} onChange={(c, km) => { setNearKm((m) => ({ ...m, [`${arrOf(code)}>${c}`]: km })); setLeaveFrom(i, c); }}
                        onCancel={() => setLeaveFrom(i, null)} />
                    : <button type="button" className="text-btn ts-near" onClick={() => setLeaveFrom(i, "")}>Next train leaves from another station nearby?</button>
                )}
              </div>
              {i > 0 && i < stops.length - 1 && (
                <button type="button" className="ts-remove" onClick={() => removeStop(i)} aria-label={`Remove stop ${i}`}>×</button>
              )}
            </li>
          ))}
        </ol>
        <div className="trip-tools">
          {stops.length < MAX_STOPS && (
            <button type="button" className="btn ghost" onClick={addStop}><span aria-hidden="true">＋</span> Add stop</button>
          )}
          <fieldset className="chips">
            <legend>First train leaves</legend>
            {[["Today", istDate(0)], ["Tomorrow", istDate(1)]].map(([l, d]) => (
              <button key={d} type="button" aria-pressed={date === d} onClick={() => update({ date: d, legs: legs.map(() => "") })}>{l}</button>
            ))}
          </fieldset>
          <fieldset className="chips">
            <legend>Changing trains takes you</legend>
            {([["quick", "Little time", "light bag"], ["normal", "Usual time", ""], ["luggage", "Longer", "luggage, kids"]] as const).map(([v, l, sub]) => (
              <button key={v} type="button" aria-pressed={pace === v} onClick={() => update({ pace: v })}>{l}{sub && <small> {sub}</small>}</button>
            ))}
          </fieldset>
        </div>

        <h2 className="section-h">Your trains</h2>
        <ol className="trip-legs">
          {legs.map((leg, i) => {
            const a = depOf(stops[i]), b = arrOf(stops[i + 1]);
            // Crossing town to another station: the next train has to leave that much later.
            const cross = i > 0 && stops[i].includes(">") ? acrossTown(nearKm[stops[i]]) : 0;
            const after = i > 0 && arrivals[i - 1] ? new Date(ms(arrivals[i - 1]) + cross * 60_000).toLocaleString("sv-SE", { timeZone: "Asia/Kolkata" }).replace(" ", "T").slice(0, 16) : undefined;
            const blocked = i > 0 && !legs[i - 1];
            return (
              <li key={`${i}-${a}-${b}`} className="trip-leg">
                <span className="tl-n">{i + 1}</span>
                {!a || !b ? <p className="muted">Choose both stations first.</p>
                  : blocked ? <p className="muted">{a} → {b}: choose the train before this one first.</p>
                  : <LegPicker from={a} to={b} date={after ? after.slice(0, 10) : leg ? leg.split(".")[3].slice(0, 10) : date} after={after} value={leg}
                      onPick={(l, arr) => { setArrivals((x) => ({ ...x, [i]: arr })); pickLeg(i, l); }} />}
              </li>
            );
          })}
        </ol>

        {!ready && <p className="muted">Pick a train for every stretch to check your connections.</p>}
        {error && <ErrorNote>{error}</ErrorNote>}
        {ready && !shown && !error && <Loading>Checking the fog on every train…</Loading>}
        {shown && <TripResult trip={shown} onSwap={(i, leg) => pickLeg(i, leg)} />}
        {ready && shown && shown.changes.length > 0 && (
          <WatchPanel watch={watch} legs={legText} pace={pace} onStart={(id) => update({ watch: id })} onStop={() => update({ watch: null })} />
        )}
      </div>
    </Page>
  );
}

/** Choose another station in the same town for the next train, e.g. Kanpur Anwarganj after arriving at Kanpur Central. */
function NearbyPicker({ id, at, value, onChange, onCancel }: {
  id: string; at: string; value: string; onChange: (code: string, km: number | null) => void; onCancel: () => void;
}) {
  const [near, setNear] = useState<Near[] | null>(null);
  useEffect(() => {
    let live = true;
    setNear(null);
    api.nearby(at).then((n) => live && setNear(n)).catch(() => live && setNear([]));
    return () => { live = false; };
  }, [at]);
  const kmText = (n: Near) => (n.km !== null ? ` · ${n.km} km` : "");
  return (
    <div className="field ts-near-pick">
      <label htmlFor={id}>Next train leaves from</label>
      <div className="ts-near-row">
        <select id={id} value={value} disabled={!near} onChange={(e) => { const n = near?.find((x) => x.code === e.target.value); if (n) onChange(n.code, n.km); }}>
          <option value="">{!near ? "Finding stations nearby…" : near.length ? "Choose a station in the same town" : "No other station found nearby"}</option>
          {near?.map((n) => <option key={n.code} value={n.code}>{n.name} ({n.code}){kmText(n)}</option>)}
        </select>
        <button type="button" className="text-btn" onClick={onCancel}>Same station</button>
      </div>
    </div>
  );
}

/** The trains running on one stretch, to choose from; only ones you can still catch after the train before. */
function LegPicker({ from, to, date, after, value, onPick }: {
  from: string; to: string; date: string; after?: string; value: string; onPick: (leg: string, arrival: string) => void;
}) {
  const [options, setOptions] = useState<Option[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    setOptions(null); setError("");
    const load = (d: string) => api.journey({ from, to, date: d }).then((j) => [
      ...j.trains.map((t) => ({ number: t.number, name: t.name, dep: t.from.scheduled, arr: t.to.scheduled, from: t.from.code, to: t.to.code })),
      ...(j.others ?? []).map((t) => ({ number: t.number, name: t.name, dep: t.from.scheduled, arr: t.to.scheduled, from: t.from.code, to: t.to.code })),
    ]);
    const earliest = after ? ms(after) + CHANGE_MIN * 60_000 : 0;
    (async () => {
      let found = (await load(date)).filter((o) => ms(o.dep) >= earliest);
      // Arriving late in the evening: the next train may well be tomorrow's.
      if (after && found.length < 3) found = found.concat((await load(nextDay(date)).catch(() => [])).filter((o) => ms(o.dep) >= earliest));
      const seen = new Set<string>();
      found = found.filter((o) => !seen.has(legKey(o)) && seen.add(legKey(o))).sort((x, y) => ms(x.dep) - ms(y.dep));
      if (live) setOptions(found);
    })().catch((e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [from, to, date, after]);

  // A train swapped in from "you could catch instead" may not be in the list yet.
  const list = useMemo(() => {
    if (!options) return null;
    if (!value || options.some((o) => sameLeg(o, value))) return options;
    const [number, a, b, dep] = value.split(".");
    return [...options, { number, name: `Train ${number}`, dep, arr: dep, from: a, to: b }].sort((x, y) => ms(x.dep) - ms(y.dep));
  }, [options, value]);

  useEffect(() => {
    if (!list?.length) return;
    const chosen = list.find((o) => sameLeg(o, value));
    if (chosen) { onPick(value, chosen.arr); return; }
    const upcoming = list.find((o) => ms(o.dep) > Date.now()) ?? list[0];
    onPick(legKey(upcoming), upcoming.arr);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list, value]);

  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!list) return <p className="muted">Finding trains from {from} to {to}…</p>;
  if (!list.length) return <p className="muted">No direct train from {from} to {to}{after ? " after the train before arrives" : ""}. Try another change station.</p>;
  return (
    <div className="field tl-pick">
      <label htmlFor={`leg-${from}-${to}`}>{from} → {to}{after ? `, after ${hhmm(after)} ${dayLabel(after)}` : ""}</label>
      <select id={`leg-${from}-${to}`} value={list.find((o) => sameLeg(o, value)) ? legKey(list.find((o) => sameLeg(o, value))!) : value} onChange={(e) => { const o = list.find((x) => legKey(x) === e.target.value); if (o) onPick(legKey(o), o.arr); }}>
        {list.map((o) => (
          <option key={legKey(o)} value={legKey(o)}>
            {o.number} {o.name} · {hhmm(o.dep)}{o.dep.slice(0, 10) !== date ? ` ${dayLabel(o.dep)}` : ""} → {hhmm(o.arr)}
            {after ? ` · ${duration((ms(o.dep) - ms(after)) / 60000)} to change` : ""}
          </option>
        ))}
      </select>
    </div>
  );
}

/** Where the arrival time came from, and how far to trust it. */
const SOURCE: Record<TripChange["confidence"], (c: TripChange) => string> = {
  observed: () => "Based on your train's live position, reported in the last 15 min.",
  patchy: (c) => `Your train last reported its position ${c.silent_min} min ago. It may have been held since, so FogETA allows for it being later still.`,
  forecast: () => "Your train isn't sending live positions yet, so this is from the fog forecast.",
  arrived: () => "Your train has reached the station.",
};

const pct = (p: number) => `${Math.round(Math.min(0.97, Math.max(0.03, p)) * 100)}%`;

function TripResult({ trip, onSwap }: { trip: TripData; onSwap: (leg: number, value: string) => void }) {
  return (
    <section aria-labelledby="trip-h" className="trip-result">
      <h2 id="trip-h" className="section-h">Your trip with today's fog</h2>
      <ol className="tr-list">
        {trip.legs.map((l, i) => (
          <li key={i}>
            <LegCard leg={l} />
            {trip.changes[i] && <ChangeCard c={trip.changes[i]} onSwap={(v) => onSwap(i + 1, v)} />}
          </li>
        ))}
      </ol>
      <p className="others-sub">
        Chances come from the range of the fog forecast for both trains, a running train's live position (allowing for it being
        later if that position is old), and a range of times to change platforms that depends on the station and your pace.
        Delays that aren't caused by fog aren't counted.
      </p>
    </section>
  );
}

function LegCard({ leg }: { leg: TripLeg }) {
  const late = leg.to.delay_min.likely;
  return (
    <Link className="tr-leg" to={`/train/${leg.number}?date=${leg.date}&from=${leg.from.code}&to=${leg.to.code}`}>
      <span className="plate small">{leg.number}</span>
      <span className="tr-name">{leg.name}{leg.live && <span className="tr-live"><span className="live-dot" aria-hidden="true" /> live</span>}</span>
      <span className="tr-times">
        <span><b>{leg.from.code}</b> {hhmm(leg.from.likely)}{leg.from.passed ? " (left)" : ""}</span>
        <span aria-hidden="true">→</span>
        <span><b>{leg.to.code}</b> <span className={isLate(late) ? "late" : ""}>{hhmm(leg.to.likely)}</span> {dayKey(leg.to.likely) !== dayKey(leg.from.likely) ? dayLabel(leg.to.likely) : ""}</span>
      </span>
      <span className="tr-sub">Timetable {hhmm(leg.to.scheduled)} · <Delay min={late} />{leg.to.earliest !== leg.to.latest && `, could be ${hhmm(leg.to.earliest)} to ${hhmm(leg.to.latest)}`}</span>
    </Link>
  );
}

function ChangeCard({ c, onSwap }: { c: TripChange; onSwap: (leg: string) => void }) {
  const verdict = c.status === "safe" ? "You should make it" : c.status === "tight" ? "It could go either way" : "You'll probably miss it";
  const spare = (m: number) => (m >= 0 ? `${duration(m)} to spare` : `it leaves ${duration(-m)} before you get there`);
  return (
    <div className={`tr-change ${c.status}`}>
      <div className="tc-head">
        <span className="tc-at">{c.leave_from
          ? <>Change from {c.at.name} to {c.leave_from.name} <small>{c.leave_from.km} km across town</small></>
          : <>Change at {c.at.name}</>}</span>
        <span className="tc-verdict">{verdict}</span>
      </div>
      <div className="tc-meter" role="img" aria-label={`About ${pct(c.chance)} chance of making this connection`}>
        <span style={{ ["--p" as string]: String(Math.min(0.97, Math.max(0.03, c.chance))) }} />
        <b>{pct(c.chance)}</b>
      </div>
      <p className="tc-detail">
        The timetable gives you {duration(c.planned_min)}. With the fog and a usual change: likely {spare(c.likely_min - c.change_min[1])}
        {c.status !== "safe" && <> (if your train is as late as it could be and the change slow, {spare(c.worst_min - c.change_min[2])})</>}.
        You arrive {hhmm(c.arrive.likely)} ({delayText(c.arrive.delay_min.likely).toLowerCase()}); the next train leaves {hhmm(c.depart.likely)}.
        {" "}{c.leave_from
          ? `Getting out, across town to ${c.leave_from.name} and onto the train takes about ${c.change_min[1]} min (${c.change_min[0]} to ${c.change_min[2]}).`
          : `Changing platforms at ${c.at.name} takes about ${c.change_min[1]} min (${c.change_min[0]} to ${c.change_min[2]}).`}
      </p>
      <p className={`tc-source ${c.confidence}`}>{SOURCE[c.confidence](c)}</p>
      {!!c.alternatives.length && (
        <div className="tc-alts">
          <p className="tc-alts-h">If you miss it, you could still catch:</p>
          <ul>
            {c.alternatives.map((a) => (
              <li key={a.leg}>
                <span className="plate small">{a.number}</span>
                <span className="tc-alt-name">{a.name}</span>
                <span className="tc-alt-time"><b>{hhmm(a.from.scheduled)}</b>{dayKey(a.from.scheduled) !== dayKey(c.arrive.likely) ? ` ${dayLabel(a.from.scheduled)}` : ""} → {a.to.code} {hhmm(a.to.scheduled)}</span>
                <span className={a.safe ? "tc-safe" : "tc-maybe"}>{a.safe ? "Even if very late" : "If not too late"}</span>
                <button type="button" className="text-btn" onClick={() => onSwap(a.leg)}>Switch to this train</button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {c.status !== "safe" && !c.alternatives.length && <p className="tc-detail">No later direct train found on this stretch today or tomorrow.</p>}
    </div>
  );
}

const POLL_MS = 60_000;

/** A watched trip, refreshed every minute (the server rechecks it at most every 10), with a
 *  browser notification for each new alert while the page is open. */
function useWatch(id: string | null) {
  const [watch, setWatch] = useState<Watch | null>(null);
  const seen = useRef<number | null>(null);
  useEffect(() => {
    setWatch(null); seen.current = null;
    if (!id) return;
    let live = true;
    const load = () => api.watch(id, true).then((w) => {
      if (!live) return;
      if (seen.current !== null && w.alerts.length > seen.current) w.alerts.slice(seen.current).forEach(notify);
      seen.current = w.alerts.length;
      setWatch(w);
    }).catch(() => {});
    load();
    const t = setInterval(load, POLL_MS);
    return () => { live = false; clearInterval(t); };
  }, [id]);
  return watch;
}

function notify(a: Watch["alerts"][number]) {
  try {
    if ("Notification" in window && Notification.permission === "granted") new Notification(a.title, { body: a.body, tag: `${a.change}-${a.kind}` });
  } catch { /* not allowed here */ }
}

const KIND = { at_risk: "At risk", likely_miss: "Likely miss", recovered: "Back on track" } as const;

function WatchPanel({ watch, legs, pace, onStart, onStop }: {
  watch: Watch | null; legs: string; pace: Pace; onStart: (id: string) => void; onStop: () => void;
}) {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const start = async () => {
    setBusy(true); setError("");
    try {
      if ("Notification" in window && Notification.permission === "default") await Notification.requestPermission().catch(() => {});
      const w = await api.startWatch(legs, pace, email.trim());
      onStart(w.id);
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const stop = async () => {
    if (watch) await api.stopWatch(watch.id).catch(() => {});
    onStop();
  };

  if (!watch) {
    return (
      <section className="watch panel-inset" aria-labelledby="watch-h">
        <h2 id="watch-h" className="section-h">Warn me if a connection is at risk</h2>
        <p className="muted">
          FogETA rechecks this trip every 10 minutes from your trains' live positions and the latest fog, and alerts you
          only when the risk is real: it waits for a second reading if the train's position is old, and never repeats itself.
        </p>
        <div className="watch-form">
          <div className="field">
            <label htmlFor="watch-email">Email (optional)</label>
            <input id="watch-email" type="email" autoComplete="email" placeholder="you@example.com" value={email} onChange={(e) => setEmail(e.target.value)} />
          </div>
          <button type="button" className="btn" onClick={start} disabled={busy}>{busy ? "Starting…" : "Watch this trip"}</button>
        </div>
        <p className="others-sub">Keep this page open for browser notifications. Email alerts start once you confirm the address in the first email.</p>
        {error && <ErrorNote>{error}</ErrorNote>}
      </section>
    );
  }

  const history = watch.readings.slice(-24);
  return (
    <section className="watch panel-inset on" aria-labelledby="watch-h">
      <div className="watch-head">
        <h2 id="watch-h" className="section-h"><span className="live-dot" aria-hidden="true" /> Watching this trip</h2>
        <button type="button" className="text-btn" onClick={stop}>Stop watching</button>
      </div>
      <p className="muted">
        {watch.done ? "Your trip is over; FogETA has stopped checking." : `Last checked ${hhmm(watch.last_check ?? watch.created)}. Rechecked every 10 minutes`}
        {!watch.done && (watch.email ? ", with alerts by email too." : ".")}
      </p>
      {history.length > 1 && (
        <div className="watch-spark" role="img" aria-label={`Chance of making your first connection over the last ${history.length} checks`}>
          {history.map((r, i) => (
            <span key={i} title={`${hhmm(r.at)}: ${pct(r.chances[0])}`} className={r.chances[0] >= 0.9 ? "ok" : r.chances[0] >= 0.5 ? "mid" : "bad"}
              style={{ ["--h" as string]: String(Math.max(0.06, r.chances[0])) }} />
          ))}
        </div>
      )}
      <h3 className="watch-sub">Alerts</h3>
      {!watch.alerts.length ? <p className="muted">None so far: your connections look fine. You'll hear from FogETA if that changes.</p> : (
        <ol className="watch-alerts">
          {[...watch.alerts].reverse().map((a, i) => (
            <li key={i} className={a.kind}>
              <span className="wa-kind">{KIND[a.kind]}</span>
              <span className="wa-time">{hhmm(a.at)} {dayLabel(a.at)}</span>
              <strong className="wa-title">{a.title}</strong>
              <p className="wa-body">{a.body}</p>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
