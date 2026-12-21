import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { AiTriageCard } from "@/components/tickets/ai-triage-card";
import type { TicketTriage, TriageRun } from "@/lib/api/triage-types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";

const me = (state = "available") => ({
  id: "m1",
  member_id: "m1",
  name: "Asha",
  email: "a@x.com",
  role: "agent",
  workspace: "acme",
  ai: true,
  ai_state: "ok",
  ai_features: { triage: { state } },
});

const run: TriageRun = {
  id: "r1",
  seq: 1,
  trigger: "created",
  status: "applied",
  mode: "suggest",
  intent: "refund_request",
  urgency: "high",
  emotion: "angry",
  emotion_intensity: 0.8,
  sentiment: "negative",
  category: "billing",
  confidences: { intent: 0.91, urgency: 0.86 },
  reasons: { urgency: "Customer says the money is overdue." },
  evidence: { urgency: ["I need this today"] },
  dropped: ["category"],
  applied: { kept: {} },
  created_at: new Date().toISOString(),
};

const base: TicketTriage = {
  state: "done",
  mode: "suggest",
  visible: true,
  feature: "available",
  latest: run,
  runs: [run],
  proposals: [],
  feedback: [],
  set_by: {},
};

function mount(triage: Partial<TicketTriage> = {}, featureState = "available") {
  const posted: { url: string; body: unknown }[] = [];
  server.use(
    http.get(`${API}/me`, () => HttpResponse.json(me(featureState))),
    http.get(`${API}/tickets/t1/triage`, () => HttpResponse.json({ ...base, ...triage })),
    http.get(`${API}/triage/intents`, () =>
      HttpResponse.json({
        items: [{ id: "i1", key: "refund_request", label: "Refund request", active: true }],
      }),
    ),
    http.get(`${API}/ticket-types`, () => HttpResponse.json([])),
    http.get(`${API}/teams`, () => HttpResponse.json([])),
    http.post(`${API}/tickets/t1/triage/feedback`, async ({ request }) => {
      posted.push({ url: "feedback", body: await request.json() });
      return HttpResponse.json({}, { status: 201 });
    }),
    http.post(`${API}/ai/actions/:id/approve`, async ({ params }) => {
      posted.push({ url: `approve ${String(params.id)}`, body: null });
      return HttpResponse.json({ id: params.id });
    }),
    http.post(`${API}/tickets/t1/triage`, () =>
      HttpResponse.json({ error: { code: "rate", message: "Slow down" } }, { status: 429 }),
    ),
  );
  renderWithProviders(<AiTriageCard ticketId="t1" />);
  return posted;
}

describe("AI Triage card", () => {
  it("shows predictions with confidence, the intent label, and hides dropped fields", async () => {
    mount();
    expect(await screen.findByText("Refund request")).toBeInTheDocument();
    expect(screen.getByText("91%")).toBeInTheDocument();
    expect(screen.getByText(/Angry · 80% strong/)).toBeInTheDocument();
    expect(screen.queryByText("billing")).not.toBeInTheDocument();
  });

  it("opens Why? with the reason and the customer's own words", async () => {
    mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Why Urgency?" }));
    expect(screen.getByText("Customer says the money is overdue.")).toBeInTheDocument();
    expect(screen.getByText(/I need this today/)).toBeInTheDocument();
  });

  it("shows Kept on the row whose column a person had set", async () => {
    const kept = { ...run, applied: { kept: { ai_urgency: "set by a person" } } };
    mount({ latest: kept, runs: [kept] });
    expect(await screen.findByText("Kept: set by a person or rule")).toBeInTheDocument();
    const urgency = screen.getByRole("button", { name: "Why Urgency?" }).closest("li")!;
    expect(urgency).toHaveTextContent("Kept: set by a person or rule");
  });

  it("sends feedback for a field", async () => {
    const posted = mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Urgency is right" }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]!.body).toEqual({ field: "urgency", verdict: "accept" });
  });

  it("approves a proposal that is waiting", async () => {
    const posted = mount({
      proposals: [
        {
          id: "p1",
          kind: "ai_triage",
          state: "awaiting_approval",
          confidence: 0.9,
          proposed: { changes: { priority: "high" } },
          created_at: run.created_at,
        },
      ],
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(posted.map((p) => p.url)).toContain("approve p1"));
  });

  it("offers Retry when it failed, and rests the button after a 429", async () => {
    mount({ state: "failed", latest: { ...run, status: "failed", error: null } });
    const user = userEvent.setup();
    expect(await screen.findByText(/couldn.t run/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Retry/ }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Retry/ })).toBeDisabled());
  });

  it("shows a spinner line while pending", async () => {
    mount({ state: "pending", latest: null, runs: [] });
    expect(await screen.findByRole("status")).toHaveTextContent("Triaging…");
  });

  it.each([
    ["Observe and not for this person", { visible: false }, "available"],
    ["the feature is locked", {}, "locked"],
    [
      "triage is off and nothing ran",
      { state: "none", mode: "off", latest: null, runs: [] },
      "available",
    ],
  ] as const)("is hidden when %s", async (_n, triage, feature) => {
    mount(triage as Partial<TicketTriage>, feature);
    await new Promise((r) => setTimeout(r, 60));
    expect(screen.queryByRole("region", { name: "AI Triage" })).not.toBeInTheDocument();
  });
});
