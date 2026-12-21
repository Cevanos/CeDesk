import { describe, expect, it } from "vitest";

import { estimateText, rangeProblem } from "@/components/ai/settings/triage-backfill";
import { hasAssist } from "@/components/tickets/triage-assist";
import {
  blockersText,
  macroTip,
  nextActionLabel,
  ruleSuggestionText,
  thresholdMin,
} from "@/lib/triage";

describe("Phase 3 helpers", () => {
  it("never lets AI can resolve it go below 90%", () => {
    expect(thresholdMin("ai_resolvable")).toBe(0.9);
    expect(thresholdMin("next_action")).toBe(0.5);
  });

  it("labels next actions and blockers", () => {
    expect(nextActionLabel("ask_info")).toBe("Ask the customer for information");
    expect(blockersText(["needs_refund", "needs_investigation"])).toBe(
      "Needs a person: refund, investigation",
    );
    expect(blockersText([])).toBe("");
  });

  it("explains where a macro suggestion came from", () => {
    expect(macroTip({ source: "history", uses: 7 })).toBe("Used 7 times for this kind of ticket");
    expect(macroTip({ source: "ai", reason: "refund asked" })).toBe(
      "Suggested by AI: refund asked",
    );
  });

  it("writes a suggested rule as a sentence", () => {
    const t = ruleSuggestionText(
      { field: "team", label: "Billing", share: 0.84, tickets: 37 },
      "Refund request",
    );
    expect(t.when).toBe("When AI Triage says Refund request, set team to Billing.");
    expect(t.evidence).toBe("People did this on 84% of 37 tickets.");
  });

  it("shows nothing for an empty assist", () => {
    expect(hasAssist({ next_action: null, macros: [], articles: [], ai_resolvable: null })).toBe(
      false,
    );
    expect(
      hasAssist({
        next_action: null,
        macros: [],
        articles: [],
        ai_resolvable: { value: false, eligible: false, blockers: ["needs_refund"] },
      }),
    ).toBe(true);
  });
});

describe("Backfill", () => {
  const now = new Date("2026-12-21T12:00:00").getTime();
  it("checks the range", () => {
    expect(rangeProblem("2026-12-01", "2026-12-20", now)).toBeNull();
    expect(rangeProblem("2026-12-20", "2026-12-01", now)).toMatch(/after the start/);
    expect(rangeProblem("2025-01-01", "2026-12-20", now)).toMatch(/at most 365/);
    expect(rangeProblem("2026-12-01", "2027-02-01", now)).toMatch(/future/);
  });
  it("accepts today as the end but not tomorrow", () => {
    expect(rangeProblem("2026-12-01", "2026-12-21", now)).toBeNull();
    expect(rangeProblem("2026-12-01", "2026-12-22", now)).toMatch(/future/);
  });

  it("always says about", () => {
    expect(
      estimateText({ tickets: 1240, credits: 310, hours: 3.4, is_estimate: true, too_many: false }),
    ).toBe("1,240 tickets · about 310 credits · about 3.4 hours");
    expect(estimateText({ tickets: 5, credits: null, is_estimate: true, too_many: false })).toBe(
      "5 tickets · Cost not known yet",
    );
  });
});
