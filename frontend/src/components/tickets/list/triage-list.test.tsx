import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  FilterBar,
  activeChips,
  type TriageFilterData,
} from "@/components/tickets/list/filter-bar";
import { TicketRow, triageChips } from "@/components/tickets/list/ticket-row";
import { filtersFromParams, type TicketFilters } from "@/lib/api/ticket-filters";
import { makeSummary } from "@/test/fixtures";

const intents = [
  {
    id: "i1",
    key: "refund_request",
    label: "Refund request",
    description: "",
    category: null,
    team_id: null,
    active: true,
    position: 0,
    created_at: "",
    updated_at: "",
  },
];

describe("triage chips on a ticket row", () => {
  it("shows the intent label, a strong emotion, and an urgency the AI sees higher", () => {
    const t = makeSummary({
      priority: "medium",
      ai_intent: "refund_request",
      ai_urgency: "urgent",
      emotion: "angry",
      emotion_intensity: 0.7,
    });
    expect(triageChips(t, intents).map((c) => c.label)).toEqual([
      "Refund request",
      "Angry",
      "AI urgent",
    ]);
  });

  it("leaves out a weak emotion and an urgency that matches the priority", () => {
    const t = makeSummary({
      priority: "urgent",
      ai_urgency: "urgent",
      emotion: "calm",
      emotion_intensity: 0.59,
    });
    expect(triageChips(t, intents)).toEqual([]);
  });

  it("draws the chips only when AI Triage is passed to the row", () => {
    const t = makeSummary({ ai_intent: "refund_request" });
    const { rerender } = render(<TicketRow t={t} showStatus={false} />);
    expect(screen.queryByText("Refund request")).not.toBeInTheDocument();
    rerender(<TicketRow t={t} showStatus={false} triage={{ intents }} />);
    expect(screen.getByText("Refund request")).toBeInTheDocument();
  });
});

describe("triage list filters", () => {
  it("reads them from the URL, one value each, and ignores unknown values", () => {
    const f = filtersFromParams(
      new URLSearchParams("ai_intent=refund_request&emotion=angry&ai_urgency=bogus&language=pt-BR"),
    );
    expect(f).toMatchObject({ ai_intent: "refund_request", emotion: "angry", language: "pt-BR" });
    expect(f.ai_urgency).toBeUndefined();
  });

  const base: TicketFilters = { status: "open", scope: "everyone", sort: "priority" };
  const data: TriageFilterData = { intents, types: [] };

  it("makes a chip for each and clears just that one", () => {
    const chips = activeChips(
      { ...base, ai_intent: "refund_request", emotion: "angry" },
      undefined,
      undefined,
      data,
    );
    expect(chips.map((c) => c.label)).toEqual(["Intent: Refund request", "Emotion: Angry"]);
    expect(chips[0]!.clear).toEqual({ ai_intent: null });
  });

  it("shows the AI filters only when AI Triage data is passed", async () => {
    const set = vi.fn();
    const props = {
      filters: base,
      chips: [],
      text: "",
      onSearch: vi.fn(),
      onClearSearch: vi.fn(),
      onClearAll: vi.fn(),
      set,
    };
    const { rerender } = render(<FilterBar {...props} />);
    expect(screen.queryByRole("button", { name: "AI Triage filters" })).not.toBeInTheDocument();
    rerender(<FilterBar {...props} triage={data} />);
    const user = userEvent.setup();
    await user.click(screen.getAllByRole("button", { name: "AI Triage filters" })[0]!);
    expect(await screen.findByLabelText("Intent")).toBeInTheDocument();
  });
});
