/** Date helpers for scheduled replies and leave. */

export const MIN_LEAD_MS = 60_000;
export const MAX_LEAD_MS = 30 * 24 * 3_600_000;

const pad = (n: number) => String(n).padStart(2, "0");

/** ISO instant with the local offset, e.g. 2026-12-04T09:00:00+05:30. */
export function toOffsetIso(d: Date): string {
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? "+" : "-";
  const abs = Math.abs(off);
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` +
    `T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` +
    `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`
  );
}

/** Value for an `<input type="datetime-local">`. */
export function toLocalInput(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** `YYYY-MM-DD` for an `<input type="date">`. */
export function toDateInput(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Tomorrow at 9:00 local. */
export function tomorrowNine(now = new Date()): Date {
  const d = new Date(now);
  d.setDate(d.getDate() + 1);
  d.setHours(9, 0, 0, 0);
  return d;
}

/** The next Monday at 9:00 local (a week ahead when today is Monday). */
export function nextMondayNine(now = new Date()): Date {
  const d = new Date(now);
  d.setDate(d.getDate() + ((8 - d.getDay()) % 7 || 7));
  d.setHours(9, 0, 0, 0);
  return d;
}

/** A message when the time is outside the allowed window, else null. */
export function sendAtError(at: Date, now = new Date()): string | null {
  if (Number.isNaN(at.valueOf())) return "Choose a date and time.";
  const lead = at.valueOf() - now.valueOf();
  if (lead < MIN_LEAD_MS) return "Choose a time at least 1 minute from now.";
  if (lead > MAX_LEAD_MS) return "Choose a time within the next 30 days.";
  return null;
}

/** "Tue 3 Dec, 9:00 am". */
export function formatWhen(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.valueOf())) return "";
  const day = d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
  const time = d
    .toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: true })
    .toLowerCase();
  return `${day}, ${time}`;
}

/** "9 Dec" from an instant or a plain date. */
export function formatDay(value: string): string {
  const d = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T12:00:00`) : new Date(value);
  if (Number.isNaN(d.valueOf())) return "";
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

/** The last day of a leave: `ends_at` is the start of the day after. */
export function lastDay(endsAt: string): Date {
  const d = new Date(endsAt);
  d.setDate(d.getDate() - 1);
  return d;
}
