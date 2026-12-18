// Everything is shown in IST, whatever the viewer's own time zone.
const TZ = "Asia/Kolkata";

/** API timestamps are "YYYY-MM-DDTHH:MM" in IST. */
export const parseIST = (iso: string) => new Date(`${iso.length === 16 ? `${iso}:00` : iso}+05:30`);

const fmt = (d: Date, opts: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-IN", { timeZone: TZ, ...opts }).format(d);

export const hhmm = (iso: string) => fmt(parseIST(iso), { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
export const dayLabel = (iso: string) => fmt(parseIST(iso), { weekday: "short", day: "numeric", month: "short" });
export const dayKey = (iso: string) => fmt(parseIST(iso), { year: "numeric", month: "2-digit", day: "2-digit" });

/** IST calendar date, offset by whole days from today: "YYYY-MM-DD". */
export function istDate(offsetDays = 0): string {
  const d = new Date(Date.now() + offsetDays * 86_400_000);
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" })
    .formatToParts(d).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day}`;
}

export const relativeDay = (date: string) =>
  date === istDate(0) ? "today" : date === istDate(1) ? "tomorrow" : date === istDate(-1) ? "yesterday" : dayLabel(`${date}T12:00`);

export function duration(min: number): string {
  const m = Math.round(Math.abs(min));
  const h = Math.floor(m / 60);
  const r = m % 60;
  if (!h) return `${r} min`;
  return r ? `${h} h ${r} min` : `${h} h`;
}

export function delayText(min: number): string {
  const m = Math.round(min);
  if (Math.abs(m) < 5) return "On time";
  return m < 0 ? `${duration(m)} early` : `${duration(m)} late`;
}

export const isLate = (min: number) => Math.round(min) >= 5;
