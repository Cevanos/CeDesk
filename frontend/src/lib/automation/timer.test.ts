import { describe, expect, it } from "vitest";

import { describeTimer, timerMinutes, timerWait, validateWait } from "@/lib/automation/timer";

describe("timer conversion", () => {
  it("turns the wait and unit into minutes", () => {
    expect(timerMinutes(3, "minutes")).toBe(3);
    expect(timerMinutes(2, "hours")).toBe(120);
    expect(timerMinutes(2, "days")).toBe(2880);
  });
  it("turns saved minutes back into the wait", () => {
    expect(timerWait({ minutes: 2880, unit: "days" })).toBe(2);
    expect(timerWait({ minutes: 120, unit: "hours" })).toBe(2);
    expect(timerWait({ minutes: 3, unit: "minutes" })).toBe(3);
  });
});

describe("describeTimer", () => {
  it("matches the backend wording", () => {
    expect(describeTimer({ since: "our_reply", minutes: 3, unit: "minutes" })).toBe(
      "3 minutes after our last reply",
    );
    expect(describeTimer({ since: "customer_message", minutes: 1440, unit: "days" })).toBe(
      "1 day after the customer's unanswered message",
    );
    expect(describeTimer({ since: "created", minutes: 2880, unit: "days" })).toBe(
      "2 days since the ticket was created",
    );
  });
});

describe("validateWait", () => {
  it("accepts whole numbers up to a year", () => {
    expect(validateWait("1", "minutes")).toBeNull();
    expect(validateWait("365", "days")).toBeNull();
  });
  it("rejects empty, zero, fractions and too long", () => {
    expect(validateWait("", "days")).not.toBeNull();
    expect(validateWait("0", "days")).not.toBeNull();
    expect(validateWait("1.5", "hours")).not.toBeNull();
    expect(validateWait("366", "days")).not.toBeNull();
  });
});
