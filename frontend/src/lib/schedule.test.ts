import { describe, expect, it } from "vitest";

import { lastDay, nextMondayNine, sendAtError, toOffsetIso, tomorrowNine } from "@/lib/schedule";

describe("schedule helpers", () => {
  it("writes an ISO instant with an offset", () => {
    expect(toOffsetIso(new Date(2026, 11, 4, 9, 0, 0))).toMatch(
      /^2026-12-04T09:00:00[+-]\d{2}:\d{2}$/,
    );
  });
  it("picks tomorrow and the next Monday at 9", () => {
    const wed = new Date(2026, 11, 2, 15, 0); // Wednesday
    expect(tomorrowNine(wed).getDate()).toBe(3);
    const mon = nextMondayNine(wed);
    expect([mon.getDay(), mon.getDate(), mon.getHours()]).toEqual([1, 7, 9]);
    // On a Monday it means next week.
    expect(nextMondayNine(new Date(2026, 11, 7, 8, 0)).getDate()).toBe(14);
  });
  it("refuses under 1 minute and over 30 days", () => {
    const now = new Date(2026, 11, 2, 12, 0, 0);
    expect(sendAtError(new Date(now.valueOf() + 30_000), now)).toMatch(/1 minute/);
    expect(sendAtError(new Date(now.valueOf() + 31 * 86_400_000), now)).toMatch(/30 days/);
    expect(sendAtError(new Date(now.valueOf() + 3_600_000), now)).toBeNull();
  });
  it("finds the last day of a leave", () => {
    expect(lastDay(new Date(2026, 11, 14).toISOString()).getDate()).toBe(13);
  });
});
