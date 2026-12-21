import type { RuleTimer, TimerSince, TimerUnit } from "@/lib/api/types";

export const UNIT_MINUTES: Record<TimerUnit, number> = { minutes: 1, hours: 60, days: 1440 };
export const MAX_TIMER_MINUTES = 525_600;

export const SINCE_OPTIONS: { value: TimerSince; label: string }[] = [
  { value: "our_reply", label: "Our last reply (customer hasn't answered)" },
  { value: "customer_message", label: "Customer's message we haven't answered" },
  { value: "created", label: "When the ticket was created" },
];

export const UNIT_OPTIONS: { value: TimerUnit; label: string }[] = [
  { value: "minutes", label: "minutes" },
  { value: "hours", label: "hours" },
  { value: "days", label: "days" },
];

/** What a new timer starts as, when the event is switched to "time passed". */
export const DEFAULT_TIMER: RuleTimer = { since: "our_reply", minutes: 1440, unit: "days" };

export const timerMinutes = (wait: number, unit: TimerUnit) => wait * UNIT_MINUTES[unit];

/** The wait the admin typed, from the saved minutes. */
export const timerWait = (t: Pick<RuleTimer, "minutes" | "unit">) =>
  t.minutes / UNIT_MINUTES[t.unit];

/** A whole number from 1 up to a year (in minutes), or an error message. */
export function validateWait(text: string, unit: TimerUnit): string | null {
  const n = Number(text);
  if (text.trim() === "" || !Number.isInteger(n) || n < 1) return "Use a whole number, at least 1";
  if (timerMinutes(n, unit) > MAX_TIMER_MINUTES) return "The longest wait is 1 year";
  return null;
}

/** Same words the backend uses, with the singular when the amount is 1. */
export function describeTimer(t: { since: TimerSince; minutes: number; unit: TimerUnit }): string {
  const wait = timerWait(t);
  const word = wait === 1 ? t.unit.slice(0, -1) : t.unit;
  const amount = `${wait} ${word}`;
  switch (t.since) {
    case "our_reply":
      return `${amount} after our last reply`;
    case "customer_message":
      return `${amount} after the customer's unanswered message`;
    case "created":
      return `${amount} since the ticket was created`;
  }
}
