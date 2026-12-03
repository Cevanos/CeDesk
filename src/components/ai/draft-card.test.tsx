import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { Composer } from "@/components/tickets/composer";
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
  ai_features: {
    drafts_ahead: { state, reason: state === "available" ? null : "Cevanos is down" },
  },
});

const draft = {
  id: "d1",
  body: "Hi, your refund is on its way.",
  confidence: 0.9,
  confidence_band: "high",
  sources: [{ title: "Refund policy", url: "https://help.x.com/refunds" }],
  examples_used: 3,
};

function mount(opts: { state?: string; messages?: unknown[]; rejects?: unknown[] } = {}) {
  const sent: unknown[] = [];
  const rejected: unknown[] = [];
  server.use(
    http.get(`${API}/me`, () => HttpResponse.json(me(opts.state))),
    http.get(`${API}/agents`, () => HttpResponse.json([])),
    http.get(`${API}/tickets/t1/ai-draft`, () => HttpResponse.json({ draft, state: "ready" })),
    http.post(`${API}/tickets/t1/messages`, async ({ request }) => {
      sent.push(await request.json());
      return HttpResponse.json({ id: "x" }, { status: 201 });
    }),
    http.post(`${API}/tickets/t1/ai-draft/d1/reject`, async ({ request }) => {
      rejected.push(await request.json());
      return new HttpResponse(null, { status: 204 });
    }),
  );
  renderWithProviders(<Composer ticketId="t1" canReply channel="email" />);
  return { sent, rejected };
}

describe("AI draft card", () => {
  it("shows body, confidence, sources and learned-from text", async () => {
    mount();
    expect(await screen.findByText(draft.body)).toBeInTheDocument();
    expect(screen.getByText(/high confidence/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /refund policy/i })).toHaveAttribute(
      "href",
      "https://help.x.com/refunds",
    );
    expect(screen.getByText(/learned from 3 past edits/i)).toBeInTheDocument();
  });

  it("Use puts the body in the reply box and sends ai_draft_id once", async () => {
    const { sent } = mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Use" }));
    const box = screen.getByLabelText("Reply to the customer");
    expect(box).toHaveValue(draft.body);
    await user.click(screen.getByRole("button", { name: "Send reply" }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toMatchObject({ kind: "reply", body: draft.body, ai_draft_id: "d1" });
    // The same draft can't be used again.
    await waitFor(() => expect(screen.getByRole("button", { name: "Use" })).toBeDisabled());
  });

  it("drops the draft id when the box is cleared", async () => {
    const { sent } = mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    const box = screen.getByLabelText("Reply to the customer");
    await user.clear(box);
    await user.type(box, "Something else");
    await user.click(screen.getByRole("button", { name: "Send reply" }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).not.toHaveProperty("ai_draft_id");
  });

  it.each([
    ["Wrong facts", "wrong_facts"],
    ["Wrong tone", "tone"],
    ["Not needed", "not_needed"],
    ["Other", "other"],
  ])("rejects with reason %s", async (label, value) => {
    const { rejected } = mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Reject" }));
    await user.click(screen.getByLabelText(label));
    await user.type(screen.getByLabelText("Note (optional)"), "because");
    await user.click(screen.getAllByRole("button", { name: "Reject" }).at(-1)!);
    await waitFor(() => expect(rejected).toEqual([{ reason: value, note: "because" }]));
  });

  it("shows the reason when the feature is paused", async () => {
    server.use(
      http.get(`${API}/me`, () => HttpResponse.json(me("paused"))),
      http.get(`${API}/agents`, () => HttpResponse.json([])),
      http.get(`${API}/tickets/t1/ai-draft`, () => HttpResponse.json({ draft: null })),
    );
    renderWithProviders(<Composer ticketId="t1" canReply channel="email" />);
    expect(await screen.findByText("Cevanos is down")).toBeInTheDocument();
  });
});
