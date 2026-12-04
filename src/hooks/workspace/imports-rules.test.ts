import { describe, expect, it } from "vitest";

import { normalizeRuleReport } from "@/hooks/workspace/imports";

describe("normalizeRuleReport", () => {
  it("keeps every total key and fills the ones the server left out", () => {
    const r = normalizeRuleReport({ preview: true, totals: { would_create: 3 }, items: [] });
    expect(r.totals).toEqual({
      would_create: 3,
      draft_created: 0,
      already_exists: 0,
      cannot_convert: 0,
      no_room: 0,
      report_only: 0,
    });
    expect(r.sla_note).toBeNull();
  });

  it("reads an item and treats an unknown outcome as not convertible", () => {
    const r = normalizeRuleReport({
      preview: false,
      items: [
        {
          kind: "trigger",
          source_id: "1",
          title: "Route urgent",
          outcome: "draft_created",
          name: "Route urgent (2)",
          active: false,
          reasons: [],
          notes: ["tags added"],
          can_replay: true,
        },
        { kind: "automation", source_id: "2", title: "Nightly", outcome: "weird" },
      ],
    });
    expect(r.preview).toBe(false);
    expect(r.items[0]).toMatchObject({ name: "Route urgent (2)", active: false, can_replay: true });
    expect(r.items[0]?.notes).toEqual(["tags added"]);
    expect(r.items[1]?.outcome).toBe("cannot_convert");
  });
});
