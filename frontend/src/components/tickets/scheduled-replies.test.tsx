import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Composer } from "@/components/tickets/composer";
import { ScheduledReplies } from "@/components/tickets/scheduled-replies";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const API = "http://localhost:3000/api";

const item = (over: Record<string, unknown> = {}) => ({
  id: "s1",
  ticket_id: "t1",
  author_id: "me",
  author_name: "Neha",
  body: "Hi Jane, thanks for waiting",
  attachment_ids: [],
  send_at: new Date(Date.now() + 86_400_000).toISOString(),
  hold_if_replied: false,
  status: "scheduled",
  reason: null,
  ...over,
});

function serveList(items: unknown[]) {
  server.use(http.get(`${API}/tickets/t1/messages/scheduled`, () => HttpResponse.json({ items })));
}

beforeEach(() => vi.clearAllMocks());

describe("ScheduledReplies", () => {
  it("lists a scheduled reply with edit, send now and cancel", async () => {
    serveList([item()]);
    renderWithProviders(<ScheduledReplies ticketId="t1" canReply />);
    expect(await screen.findByText(/Hi Jane/)).toBeInTheDocument();
    expect(screen.getByText(/Scheduled for/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /send now/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /cancel/i })).toBeInTheDocument();
  });

  it("shows a held reply without send now, and says why", async () => {
    serveList([item({ status: "returned", reason: "The customer replied." })]);
    renderWithProviders(<ScheduledReplies ticketId="t1" canReply />);
    expect(await screen.findByText("Held: the customer replied")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /send now/i })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /edit and reschedule/i })).toBeInTheDocument();
  });

  it("reschedules a returned reply with a new time", async () => {
    serveList([
      item({
        status: "returned",
        reason: "The ticket was resolved.",
        send_at: new Date(Date.now() - 3_600_000).toISOString(),
      }),
    ]);
    let sent: Record<string, unknown> | null = null;
    server.use(
      http.patch(`${API}/tickets/t1/messages/scheduled/s1`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(item());
      }),
    );
    renderWithProviders(<ScheduledReplies ticketId="t1" canReply />);
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: /edit and reschedule/i }));
    // The old time is in the past, so rescheduling is refused until a new time is chosen.
    expect(screen.getByRole("alert")).toHaveTextContent(/at least 1 minute/i);
    const input = screen.getByLabelText("Send at");
    const d = new Date(Date.now() + 2 * 86_400_000);
    const pad = (n: number) => String(n).padStart(2, "0");
    const v = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T10:00`;
    const { fireEvent } = await import("@testing-library/react");
    fireEvent.change(input, { target: { value: v } });
    await userEvent.setup().click(screen.getByRole("button", { name: /^reschedule$/i }));
    await waitFor(() => expect(sent).not.toBeNull());
    expect(sent!.send_at).toEqual(expect.stringMatching(/Z$/));
  });

  it("cancels, and refetches after a 409", async () => {
    let lists = 0;
    server.use(
      http.get(`${API}/tickets/t1/messages/scheduled`, () => {
        lists += 1;
        return HttpResponse.json({ items: lists === 1 ? [item()] : [] });
      }),
      http.delete(`${API}/tickets/t1/messages/scheduled/s1`, () =>
        HttpResponse.json(
          { error: { code: "Conflict", message: "Already sent.", details: [] } },
          { status: 409 },
        ),
      ),
    );
    renderWithProviders(<ScheduledReplies ticketId="t1" canReply />);
    await userEvent.setup().click(await screen.findByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(lists).toBeGreaterThan(1));
    await waitFor(() => expect(screen.queryByText(/Hi Jane/)).not.toBeInTheDocument());
  });

  it("is hidden without the reply right", async () => {
    serveList([item()]);
    renderWithProviders(<ScheduledReplies ticketId="t1" canReply={false} />);
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByText(/Hi Jane/)).not.toBeInTheDocument();
  });
});

describe("Composer send later", () => {
  it("schedules from the menu with an offset and an idempotency key", async () => {
    server.use(http.get(`${API}/agents`, () => HttpResponse.json([])));
    let body: Record<string, unknown> | null = null;
    let key: string | null = null;
    server.use(
      http.post(`${API}/tickets/t1/messages/scheduled`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        key = request.headers.get("Idempotency-Key");
        return HttpResponse.json(item(), { status: 201 });
      }),
    );
    renderWithProviders(<Composer ticketId="t1" canReply />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Reply to the customer"), "See you tomorrow");
    await user.click(screen.getByRole("button", { name: /more ways to send/i }));
    await user.click(screen.getByRole("menuitem", { name: /tomorrow 9:00 am/i }));
    await user.click(screen.getByLabelText(/don't send if the customer replies first/i));
    await user.click(screen.getByRole("button", { name: /^schedule$/i }));
    await waitFor(() => expect(body).not.toBeNull());
    expect(body!.body).toBe("See you tomorrow");
    expect(body!.hold_if_replied).toBe(true);
    expect(body!.send_at).toMatch(/T09:00:00[+-]\d{2}:\d{2}$/);
    expect(key).toBeTruthy();
  });

  it("explains a time under a minute away", async () => {
    server.use(http.get(`${API}/agents`, () => HttpResponse.json([])));
    renderWithProviders(<Composer ticketId="t1" canReply />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Reply to the customer"), "Soon");
    await user.click(screen.getByRole("button", { name: /more ways to send/i }));
    await user.click(screen.getByRole("menuitem", { name: /tomorrow 9:00 am/i }));
    const { fireEvent } = await import("@testing-library/react");
    const d = new Date();
    const pad = (n: number) => String(n).padStart(2, "0");
    fireEvent.change(screen.getByLabelText("Send at"), {
      target: {
        value: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`,
      },
    });
    expect(screen.getByRole("alert")).toHaveTextContent(/at least 1 minute/i);
    expect(screen.getByRole("button", { name: /^schedule$/i })).toBeDisabled();
  });
});
