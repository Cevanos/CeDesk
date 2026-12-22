import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { AiTriageCard } from "@/components/tickets/ai-triage-card";
import type {
  TicketTriage,
  TriageFeedback,
  TriageFeedbackInput,
  TriageRun,
} from "@/lib/api/triage-types";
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

const SAVED = { accept: "accepted", reject: "rejected", correct: "corrected" } as const;

function mount(
  triage: Partial<TicketTriage> = {},
  featureState = "available",
  teams: { id: string; name: string }[] = [],
) {
  const posted: { url: string; body: unknown }[] = [];
  // Saved feedback, newest first, as the API returns it. A POST adds to it like the server does.
  const feedback: TriageFeedback[] = [...(triage.feedback ?? [])];
  server.use(
    http.get(`${API}/me`, () => HttpResponse.json(me(featureState))),
    http.get(`${API}/tickets/t1/triage`, () => HttpResponse.json({ ...base, ...triage, feedback })),
    http.get(`${API}/triage/intents`, () =>
      HttpResponse.json({
        items: [
          { id: "i1", key: "refund_request", label: "Refund request", active: true },
          { id: "i2", key: "late_delivery", label: "Late delivery", active: true },
        ],
      }),
    ),
    http.get(`${API}/ticket-types`, () => HttpResponse.json([])),
    http.get(`${API}/teams`, () => HttpResponse.json(teams)),
    http.post(`${API}/tickets/t1/triage/feedback`, async ({ request }) => {
      const body = (await request.json()) as TriageFeedbackInput;
      posted.push({ url: "feedback", body });
      feedback.unshift({
        field: body.field,
        verdict: SAVED[body.verdict],
        run_id: (triage.latest ?? run).id,
        correct_value: body.verdict === "correct" ? String(body.value) : null,
      });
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

  it.each([
    ["Urgency is right", "Confirmed"],
    ["Urgency is wrong", "Marked wrong"],
  ])("clicking %s shows %s", async (button, badge) => {
    mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: button }));
    const urgency = screen.getByRole("button", { name: "Why Urgency?" }).closest("li")!;
    await waitFor(() => expect(urgency).toHaveTextContent(badge));
    expect(urgency).not.toHaveTextContent("Corrected");
  });

  it("shows a correction on the row without reloading, and reopens from it", async () => {
    const posted = mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Correct Urgency" }));
    await user.click(screen.getByRole("combobox", { name: "Correct Urgency" }));
    await user.keyboard("{ArrowDown}");
    await user.click(await screen.findByRole("option", { name: "Medium" }));
    await user.click(screen.getByRole("button", { name: "Save correction" }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]!.body).toEqual({ field: "urgency", verdict: "correct", value: "medium" });

    const urgency = screen.getByRole("button", { name: "Why Urgency?" }).closest("li")!;
    await waitFor(() => expect(urgency).toHaveTextContent("Corrected"));
    expect(urgency).toHaveTextContent("Medium");
    expect(urgency).not.toHaveTextContent("High");

    // Opening ✎ again starts from the corrected value, so saving as-is sends it again.
    await user.click(screen.getByRole("button", { name: "Correct Urgency" }));
    await user.click(screen.getByRole("button", { name: "Save correction" }));
    await waitFor(() => expect(posted).toHaveLength(2));
    expect(posted[1]!.body).toEqual({ field: "urgency", verdict: "correct", value: "medium" });
  });

  it("shows corrected intent and team by name, not by key or id", async () => {
    const withTeam = { ...run, suggested_team_id: "tm1" };
    mount(
      {
        latest: withTeam,
        runs: [withTeam],
        feedback: [
          { field: "intent", verdict: "corrected", run_id: "r1", correct_value: "late_delivery" },
          { field: "team", verdict: "corrected", run_id: "r1", correct_value: "tm2" },
        ],
      },
      "available",
      [
        { id: "tm1", name: "Billing" },
        { id: "tm2", name: "Shipping" },
      ],
    );
    expect(await screen.findByText("Late delivery")).toBeInTheDocument();
    expect(await screen.findByText("Shipping")).toBeInTheDocument();
    expect(screen.queryByText("late_delivery")).not.toBeInTheDocument();
    expect(screen.queryByText("tm2")).not.toBeInTheDocument();
  });

  it("shows the latest of two verdicts on one field", async () => {
    mount({
      feedback: [
        { field: "urgency", verdict: "corrected", run_id: "r1", correct_value: "low" },
        { field: "urgency", verdict: "accepted", run_id: "r1" },
      ],
    });
    await screen.findByText("Refund request");
    const urgency = screen.getByRole("button", { name: "Why Urgency?" }).closest("li")!;
    expect(urgency).toHaveTextContent("Corrected");
    expect(urgency).toHaveTextContent("Low");
    expect(urgency).not.toHaveTextContent("Confirmed");
  });

  it("does not carry badges from an earlier run onto a new one", async () => {
    const r2 = { ...run, id: "r2", seq: 2, trigger: "reply" as const };
    mount({
      latest: r2,
      runs: [r2, run],
      feedback: [
        { field: "urgency", verdict: "corrected", run_id: "r1", correct_value: "low" },
        { field: "intent", verdict: "accepted", run_id: "r1" },
      ],
    });
    await screen.findByText("Refund request");
    expect(screen.queryByText("Corrected")).not.toBeInTheDocument();
    expect(screen.queryByText("Confirmed")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Why Urgency?" }).closest("li")).toHaveTextContent(
      "High",
    );
  });

  it("says what started the latest run, and when", async () => {
    const reopened = {
      ...run,
      trigger: "reopen" as const,
      created_at: new Date(Date.now() - 2 * 60_000).toISOString(),
    };
    mount({ latest: reopened, runs: [reopened] });
    expect(await screen.findByText(/Reopened ·/)).toHaveTextContent("Reopened · 2m ago");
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
