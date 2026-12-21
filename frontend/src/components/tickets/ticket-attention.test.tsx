import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { attentionChips } from "@/components/tickets/list/ticket-row";
import { TicketAttention } from "@/components/tickets/ticket-attention";
import type { Ticket, TicketSummary } from "@/lib/api/types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";

const ticket = {
  id: "t1",
  label: "T-1",
  subject: "Hi",
  status: "open",
  priority: "high",
  updated_at: "now",
  escalated_at: "2026-12-18T10:00:00Z",
  escalation_reasons: ["legal"],
  spam_state: "none",
  messages: [],
} as unknown as Ticket;

function mount(role = "supervisor", triage: unknown = null) {
  const calls: string[] = [];
  server.use(
    http.get(`${API}/me`, () =>
      HttpResponse.json({
        id: "m1",
        member_id: "m1",
        name: "Asha",
        email: "a@x.com",
        role,
        workspace: "acme",
        ai: false,
        ai_state: "not_connected",
      }),
    ),
    http.get(`${API}/tickets/t1/triage`, () =>
      triage ? HttpResponse.json(triage) : HttpResponse.json({}, { status: 404 }),
    ),
    http.post(`${API}/tickets/t1/escalation/clear`, () => {
      calls.push("clear");
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${API}/messages/m9/redact`, async ({ request }) => {
      calls.push(`redact ${JSON.stringify(await request.json())}`);
      return HttpResponse.json({ replaced: 1 });
    }),
  );
  renderWithProviders(<TicketAttention ticket={ticket} />);
  return calls;
}

describe("TicketAttention", () => {
  it("shows the escalation banner from the ticket and clears it after a confirm", async () => {
    const calls = mount("supervisor");
    expect(await screen.findByText("Legal threat")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Clear escalation" }));
    // The confirm box has its own button with the same name: it is the last one.
    await user.click(screen.getAllByRole("button", { name: "Clear escalation" }).at(-1)!);
    await waitFor(() => expect(calls).toEqual(["clear"]));
  });

  it("hides Clear escalation from an agent", async () => {
    mount("agent");
    expect(await screen.findByText("Legal threat")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear escalation" })).toBeNull();
  });

  it("offers Remove it for a pattern find and never shows the words", async () => {
    const calls = mount("agent", {
      state: "done",
      mode: "suggest",
      visible: true,
      feature: "available",
      latest: {
        id: "r1",
        seq: 1,
        trigger: "created",
        status: "applied",
        mode: "suggest",
        created_at: "now",
        sensitive: [
          { kind: "password", message_id: "m9", confidence: 1, source: "pattern" },
          { kind: "health", message_id: "m8", confidence: 0.8, source: "ai" },
        ],
      },
      runs: [],
      proposals: [],
      feedback: [],
      set_by: {},
    });
    expect(await screen.findByText(/contains password/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Remove it" })).toHaveLength(1);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    const confirm = screen.getAllByRole("button", { name: "Remove it" }).at(-1)!;
    await user.click(confirm);
    await waitFor(() => expect(calls).toEqual([`redact {"kind":"password"}`]));
  });
});

describe("attentionChips", () => {
  const base = { id: "1", label: "T-1" } as TicketSummary;
  it("lists escalation, spam and SLA risk, and Complex only with AI", () => {
    const t = {
      ...base,
      escalated_at: "x",
      escalation_reasons: ["chargeback"],
      spam_state: "suspected",
      sla_risk: "high",
      complexity: "complex",
    } as TicketSummary;
    expect(attentionChips(t).map((c) => c.key)).toEqual([
      "escalated",
      "spam_suspected",
      "sla_risk",
    ]);
    expect(attentionChips(t, true).map((c) => c.key)).toContain("complex");
    expect(attentionChips({ ...base, sla_risk: "low" } as TicketSummary)).toEqual([]);
  });
});
