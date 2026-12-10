import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { summaryNumbers, WeeklySummaryCard } from "@/components/ai/weekly-summary-card";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("@/hooks/ai/feature", () => ({
  useAiFeature: () => ({ state: "available", visible: true, usable: true, loading: false }),
}));

const API = "http://localhost:3000/api";

const REAL = {
  csat: { average: null, ratings: 0, happy_percent: null },
  teams: [{ name: "Support", open: 1, created: 2, resolved: 1, first_reply_minutes: 5 }],
  period: { from: "2026-11-23", to: "2026-11-29" },
  topics: [{ topic: "billing", created: 3 }],
  tickets: { created: 18, open_now: 4, resolved: 14 },
  ai_actions: {},
  one_touch_percent: 50,
  first_reply_sla_met_percent: 27.8,
};

function serve(numbers: unknown) {
  server.use(
    http.get(`${API}/reports/ai-summary`, () =>
      HttpResponse.json({
        state: "ready",
        text: "A quiet week.",
        suggestion: "Add a billing article.",
        period: { from: "2026-11-23", to: "2026-11-29" },
        numbers,
      }),
    ),
  );
}

describe("WeeklySummaryCard", () => {
  it("renders the real nested payload without crashing", async () => {
    serve(REAL);
    renderWithProviders(<WeeklySummaryCard />);
    expect(await screen.findByText("A quiet week.")).toBeInTheDocument();
    expect(screen.getByText("Add a billing article.")).toBeInTheDocument();
    expect(screen.getByText("27.8%")).toBeInTheDocument();
    expect(screen.getByText("18")).toBeInTheDocument();
    expect(screen.getByText(/2026-11-23 – 2026-11-29/)).toBeInTheDocument();
  });

  it("ignores objects, arrays and empty objects", async () => {
    serve({ a: { x: 1 }, b: [1, 2], c: {}, d: { deep: { y: 2 } }, e: 7 });
    renderWithProviders(<WeeklySummaryCard />);
    expect(await screen.findByText("A quiet week.")).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument();
  });

  it("renders no numbers list for null or {}", async () => {
    for (const n of [null, {}]) {
      serve(n);
      const { unmount } = renderWithProviders(<WeeklySummaryCard />);
      expect(await screen.findByText("A quiet week.")).toBeInTheDocument();
      expect(screen.queryByRole("list")).toBeNull();
      unmount();
    }
  });
});

describe("summaryNumbers", () => {
  it("flattens one level and drops everything non-scalar", () => {
    expect(summaryNumbers(REAL).map(([k, v]) => [k.split("\u0000")[0], v])).toEqual([
      ["ratings", 0],
      ["created", 18],
      ["open now", 4],
      ["resolved", 14],
      ["one touch percent", 50],
      ["first reply sla met percent", 27.8],
    ]);
    expect(summaryNumbers(null)).toEqual([]);
  });
});
