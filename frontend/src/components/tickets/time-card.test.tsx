import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { TimeCard } from "@/components/tickets/time-card";
import { queryKeys } from "@/lib/api/query-keys";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const auth = vi.hoisted(() => ({ perms: { reply: true } }));
vi.mock("@/hooks/use-auth", () => ({
  useCurrentUser: () => ({ user: { id: "me", role: "agent" }, perms: auth.perms }),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const API = "http://localhost:3000/api";

function timer(ticketId: string, label: string, elapsed = 125) {
  return {
    ticket_id: ticketId,
    ticket_label: label,
    ticket_subject: "Subject",
    started_at: "2026-12-02T10:00:00Z",
    elapsed_seconds: elapsed,
    stale: false,
  };
}

function entry(over: Record<string, unknown> = {}) {
  return {
    id: "e1",
    ticket_id: "t1",
    member_id: "me",
    member_name: "Me",
    minutes: 12,
    note: null,
    billable: false,
    logged_at: "2026-12-02T10:00:00Z",
    ...over,
  };
}

function serve(opts: { running?: unknown; mine?: unknown } = {}) {
  server.use(
    http.get(`${API}/tickets/t1/time`, () =>
      HttpResponse.json({
        total_minutes: 0,
        billable_minutes: 0,
        entries: [],
        running: opts.running ?? null,
      }),
    ),
    http.get(`${API}/me/timer`, () => HttpResponse.json(opts.mine ?? null)),
  );
}

describe("TimeCard timer", () => {
  beforeEach(() => {
    auth.perms = { reply: true };
    toast.success.mockClear();
    toast.error.mockClear();
  });

  it("starts a timer and shows the server's elapsed time on the clock", async () => {
    serve();
    let started = false;
    server.use(
      http.get(`${API}/tickets/t1/time`, () =>
        HttpResponse.json({
          total_minutes: 0,
          billable_minutes: 0,
          entries: [],
          running: started ? timer("t1", "T-1042", 125) : null,
        }),
      ),
      http.post(`${API}/tickets/t1/time/timer`, () => {
        started = true;
        return HttpResponse.json(
          { running: timer("t1", "T-1042", 125), stopped: null },
          { status: 201 },
        );
      }),
    );
    renderWithProviders(<TimeCard ticketId="t1" canEdit />);

    await userEvent.click(await screen.findByRole("button", { name: "Start timer" }));

    const clock = await screen.findByRole("timer");
    expect(clock).toHaveTextContent(/^00:0[23]:\d{2}$/); // 2m05s, plus a slow machine
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
  });

  it("tells you when another ticket's timer was stopped and logged", async () => {
    serve({ mine: timer("t2", "T-1060") });
    server.use(
      http.post(`${API}/tickets/t1/time/timer`, () =>
        HttpResponse.json(
          {
            running: timer("t1", "T-1042", 0),
            stopped: entry({ id: "e9", ticket_id: "t2", minutes: 12, ticket_label: "T-1060" }),
          },
          { status: 201 },
        ),
      ),
    );
    renderWithProviders(<TimeCard ticketId="t1" canEdit />);

    expect(await screen.findByText(/Starting here stops it/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "T-1060" })).toHaveAttribute("href", "/tickets/t2");
    await userEvent.click(screen.getByRole("button", { name: "Start timer" }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Logged 12m on T-1060"));
  });

  it("clears the running timer from the replaced ticket's cached log", async () => {
    serve({ mine: timer("t2", "T-1060") });
    server.use(
      http.post(`${API}/tickets/t1/time/timer`, () =>
        HttpResponse.json(
          {
            running: timer("t1", "T-1042", 0),
            stopped: entry({ id: "e9", ticket_id: "t2", minutes: 12, ticket_label: "T-1060" }),
          },
          { status: 201 },
        ),
      ),
    );
    const { client } = renderWithProviders(<TimeCard ticketId="t1" canEdit />);
    client.setQueryData(queryKeys.tickets.time("t2"), {
      total_minutes: 0,
      billable_minutes: 0,
      entries: [],
      running: timer("t2", "T-1060"),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Start timer" }));

    await waitFor(() =>
      expect(
        (client.getQueryData(queryKeys.tickets.time("t2")) as { running: unknown }).running,
      ).toBeNull(),
    );
  });

  it("asks for the real minutes when a forgotten timer is stopped, capped at a day", async () => {
    serve({ running: timer("t1", "T-1042", 3 * 24 * 3600) });
    let stopBody: unknown = null;
    server.use(
      http.post(`${API}/tickets/t1/time/timer/stop`, async ({ request }) => {
        const body = (await request.json()) as { minutes?: number };
        if (body.minutes === undefined) {
          return HttpResponse.json(
            {
              error: {
                code: "TimerStale",
                message: "Your timer on T-1042 has been running for 72 hours.",
                details: [{ ticket_id: "t1", elapsed_minutes: "4320" }],
              },
            },
            { status: 409 },
          );
        }
        stopBody = body;
        return HttpResponse.json(entry({ minutes: body.minutes }), { status: 201 });
      }),
    );
    renderWithProviders(<TimeCard ticketId="t1" canEdit />);

    await userEvent.click(await screen.findByRole("button", { name: "Stop" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("72 hours");
    const minutes = screen.getByLabelText("Minutes to log");
    expect(minutes).toHaveValue(1440);
    await userEvent.clear(minutes);
    await userEvent.type(minutes, "90");
    const prompt = within(screen.getByRole("alert").parentElement as HTMLElement);
    await userEvent.click(prompt.getByRole("button", { name: "Log time" }));

    await waitFor(() => expect(stopBody).toEqual({ minutes: 90 }));
  });

  it("shows no timer to someone who cannot reply", async () => {
    auth.perms = { reply: false };
    serve();
    renderWithProviders(<TimeCard ticketId="t1" canEdit />);

    expect(await screen.findByText("0m total")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start timer" })).not.toBeInTheDocument();
  });

  it("shows no timer when the ticket cannot be edited", async () => {
    serve();
    renderWithProviders(<TimeCard ticketId="t1" canEdit={false} />);

    expect(await screen.findByText("0m total")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start timer" })).not.toBeInTheDocument();
  });
});
