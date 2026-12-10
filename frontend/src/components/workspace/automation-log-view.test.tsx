import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { RuleChecksCard } from "@/components/workspace/automation-log-view";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const renderCard = () =>
  renderWithProviders(
    <RuleChecksCard
      ticketId="ticket-1"
      triggerLabel={(event) => (event === "created" ? "Ticket created" : event)}
      conditionLabel={(kind) => (kind === "text_contains_any" ? "Message words" : kind)}
    />,
  );

describe("RuleChecksCard", () => {
  it("shows rule outcomes, failures, and changed rule names", async () => {
    server.use(
      http.get("*/api/tickets/ticket-1/rule-checks", () =>
        HttpResponse.json([
          {
            id: "check-1",
            event: "created",
            checked_at: "2026-11-30T10:00:00Z",
            entries: [
              {
                rule_id: "rule-1",
                name: "Welcome",
                current_name: "Welcome",
                order: 1,
                outcome: "ran",
                reason: null,
                failed: [],
              },
              {
                rule_id: "rule-2",
                name: "Old routing",
                current_name: "New routing",
                order: 2,
                outcome: "no_change",
                reason: null,
                failed: [],
              },
              {
                rule_id: "rule-3",
                name: "Limited hours",
                current_name: "Limited hours",
                order: 3,
                outcome: "blocked",
                reason: "The hourly limit was reached.",
                failed: [],
              },
              {
                rule_id: "rule-4",
                name: "Refund words",
                current_name: null,
                order: 4,
                outcome: "no_match",
                reason: null,
                failed: [{ condition: "text_contains_any", why: "No listed words were found." }],
              },
            ],
          },
        ]),
      ),
    );
    renderCard();

    expect(await screen.findByText("Ran")).toBeInTheDocument();
    expect(screen.getByText("No change")).toBeInTheDocument();
    expect(screen.getByText("Blocked")).toBeInTheDocument();
    expect(screen.getByText("Didn't match")).toBeInTheDocument();
    expect(screen.getByText("The hourly limit was reached.")).toBeInTheDocument();
    expect(screen.getByText("Message words: No listed words were found.")).toBeInTheDocument();
    expect(screen.getByText("New routing (was Old routing)")).toBeInTheDocument();
    expect(screen.getByText("Refund words")).toBeInTheDocument();
    expect(screen.getByText("deleted")).toBeInTheDocument();
  });

  it("shows the empty state", async () => {
    server.use(http.get("*/api/tickets/ticket-1/rule-checks", () => HttpResponse.json([])));
    renderCard();

    expect(
      await screen.findByText(
        "No rule checks for this ticket yet. They're kept for 30 days and recorded each time rules run.",
      ),
    ).toBeInTheDocument();
  });
});
