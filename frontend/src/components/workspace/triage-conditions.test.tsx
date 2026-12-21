import { fireEvent, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import {
  ItemBuilder,
  TRIAGE2_CONDITION_KINDS,
  TRIAGE_CONDITION_KINDS,
  automationActionKinds,
  ruleActionKinds,
  ruleConditionKinds,
  summarize,
  type Item,
} from "@/components/workspace/item-builder";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const kinds = (event: string, on = true, current: Item[] = []) =>
  ruleConditionKinds(event, on, current).map((k) => k.kind);

describe("Phase 2 rule conditions and actions", () => {
  it("has the 9 conditions", () => {
    expect(TRIAGE2_CONDITION_KINDS.map((k) => k.kind).sort()).toEqual(
      [
        "ai_complexity_in",
        "ai_escalation",
        "ai_missing_info",
        "ai_reopened",
        "ai_sensitive_data",
        "ai_spam",
        "ai_triage_changed",
        "ai_resolvable",
        "sla_risk_in",
      ].sort(),
    );
  });

  it("offers the AI ones only on ai_triaged, and SLA risk everywhere, even without AI", () => {
    expect(kinds("customer_replied")).not.toContain("ai_spam");
    expect(kinds("ai_triaged")).toContain("ai_spam");
    expect(kinds("customer_replied")).toContain("sla_risk_in");
    expect(kinds("created", false)).toContain("sla_risk_in");
    expect(kinds("ai_triaged", false)).not.toContain("ai_spam");
  });

  it("adds the two rule actions", () => {
    expect(ruleActionKinds(true).map((k) => k.kind)).toEqual(
      expect.arrayContaining(["notify_supervisors", "mark_escalated"]),
    );
    expect(automationActionKinds(true).map((k) => k.kind)).not.toContain("mark_escalated");
  });
});

describe("rule conditions for AI Triage", () => {
  it("has the 12 new conditions", () => {
    expect(TRIAGE_CONDITION_KINDS.map((k) => k.kind).sort()).toEqual(
      [
        "ai_category_in",
        "ai_confidence",
        "ai_emotion_in",
        "ai_intent_in",
        "ai_no_reply_needed",
        "ai_urgency_in",
        "language_in",
        "priority_in",
        "tag_in",
        "team_in",
        "topic_in",
        "type_in",
      ].sort(),
    );
  });

  it("hides the AI ones on `created`, keeps the others", () => {
    const k = kinds("created");
    expect(k).not.toContain("ai_intent_in");
    expect(k).not.toContain("ai_confidence");
    expect(k).toContain("topic_in");
    expect(k).toContain("tag_in");
    expect(kinds("ai_triaged")).toContain("ai_intent_in");
  });

  it("offers none of them when AI Triage is not available, unless the rule already has one", () => {
    expect(kinds("customer_replied", false)).not.toContain("topic_in");
    expect(kinds("customer_replied", false, [{ kind: "ai_emotion_in" }])).toContain(
      "ai_emotion_in",
    );
  });

  it("summarizes them", () => {
    expect(
      summarize(
        { kind: "ai_confidence", field: "intent", op: "more_than", value: 0.9 },
        TRIAGE_CONDITION_KINDS,
      ),
    ).toBe("Confidence in intent is more than 90%");
    expect(
      summarize({ kind: "ai_urgency_in", urgencies: ["high", "urgent"] }, TRIAGE_CONDITION_KINDS),
    ).toBe("AI urgency is: High, Urgent");
    expect(
      summarize({ kind: "topic_in", topics: ["billing"], negate: true }, TRIAGE_CONDITION_KINDS),
    ).toBe("Topic is (not): billing");
  });
});

function Harness({ start }: { start: Item[] }) {
  const [items, setItems] = useState<Item[]>(start);
  return (
    <>
      <ItemBuilder
        title="Conditions"
        addLabel="Add condition"
        kinds={TRIAGE_CONDITION_KINDS}
        items={items}
        onChange={setItems}
      />
      <output data-testid="out">{JSON.stringify(items)}</output>
    </>
  );
}

describe("percent fields", () => {
  it("show a percent and send a fraction", () => {
    server.use(
      http.get("*/api/triage/intents", () => HttpResponse.json({ items: [] })),
      http.get("*/api/ticket-types", () => HttpResponse.json([])),
      http.get("*/api/teams", () => HttpResponse.json([])),
    );
    renderWithProviders(
      <Harness start={[{ kind: "ai_emotion_in", emotions: ["angry"], min_intensity: 0.6 }]} />,
    );
    const box = screen.getByLabelText("At least this strong (%, optional)");
    expect(box).toHaveValue(60);
    fireEvent.change(box, { target: { value: "75" } });
    expect(JSON.parse(screen.getByTestId("out").textContent!)[0].min_intensity).toBe(0.75);
    // Emptying an optional box takes the key out.
    fireEvent.change(box, { target: { value: "" } });
    expect(JSON.parse(screen.getByTestId("out").textContent!)[0]).not.toHaveProperty(
      "min_intensity",
    );
  });
});
