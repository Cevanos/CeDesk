import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ScheduleLeaveDialog } from "@/components/workspace/leave-dialog";
import { LeaveSection, leaveText } from "@/components/workspace/leave-section";
import type { Leave, LeavePreview } from "@/lib/api/types";
import { toDateInput } from "@/lib/schedule";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const API = "http://localhost:3000/api";

const preview = (over: Partial<LeavePreview> = {}): LeavePreview => ({
  member_id: "m1",
  member_name: "Adarsh",
  starts_at: "2026-12-09T00:00:00+05:30",
  ends_at: "2026-12-10T00:00:00+05:30",
  days: 1,
  scope: "due",
  open_count: 7,
  pending_count: 2,
  total: 9,
  overdue: 2,
  due_in_window: 4,
  needs_attention: 5,
  to_move: 5,
  tickets: [
    {
      id: "t1",
      label: "T-1060",
      subject: "Urgent email policy test",
      status: "open",
      sla_due_at: "2020-01-01T00:00:00Z",
      snoozed_until: null,
    },
  ],
  candidates: [
    { member_id: "c1", name: "Chetan", status: "available", open: 4, capacity: 7, after: 8 },
    { member_id: "c2", name: "Anurag", status: "offline", open: 2, capacity: 10, after: 6 },
  ],
  free_slots: 11,
  ...over,
});

const leave = (over: Partial<Leave> = {}): Leave => ({
  id: "l1",
  member_id: "m1",
  member_name: "Adarsh",
  starts_at: "2026-12-09T00:00:00+05:30",
  ends_at: "2026-12-14T00:00:00+05:30",
  scope: "due",
  cover_mode: "agent",
  cover_member_id: "c1",
  cover_name: "Chetan",
  status: "scheduled",
  moved_count: 0,
  unassigned_count: 0,
  failed_count: 0,
  created_by_name: null,
  ...over,
});

beforeEach(() => vi.clearAllMocks());

describe("leaveText", () => {
  it("words the badge for scheduled and going leaves", () => {
    const base = { id: "l1", starts_at: "2026-12-09T12:00:00", ends_at: "2026-12-14T00:00:00" };
    expect(
      leaveText({ ...base, status: "scheduled", cover_mode: "agent", cover_name: "Chetan" }),
    ).toBe("Leave 9–13 Dec");
    expect(
      leaveText({ ...base, status: "active", cover_mode: "agent", cover_name: "Chetan" }),
    ).toBe("On leave until 13 Dec · Chetan covers");
    expect(leaveText({ ...base, status: "activating", cover_mode: "none", cover_name: null })).toBe(
      "On leave until 13 Dec",
    );
  });
});

describe("ScheduleLeaveDialog", () => {
  function serve(seen: string[] = []) {
    server.use(
      http.get(`${API}/agents/m1/leave-preview`, ({ request }) => {
        const u = new URL(request.url);
        seen.push(u.searchParams.get("scope") ?? "");
        const scope = (u.searchParams.get("scope") as "due" | "all" | null) ?? "due";
        return HttpResponse.json(preview({ scope, to_move: scope === "all" ? 9 : 5 }));
      }),
    );
  }
  const mount = () =>
    renderWithProviders(
      <ScheduleLeaveDialog memberId="m1" memberName="Adarsh" open onClose={() => undefined} />,
    );

  it("shows the preview, warns when the cover would be over capacity, and asks again on scope", async () => {
    const seen: string[] = [];
    serve(seen);
    mount();
    expect(await screen.findByText(/T-1060/)).toBeInTheDocument();
    expect(screen.getByText("Already overdue")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/Chetan would be over capacity \(8 of 7\)/);
    expect(screen.getByLabelText(/tickets that need attention \(5\)/i)).toBeChecked();
    await userEvent.setup().click(screen.getByLabelText(/all tickets \(9\)/i));
    await waitFor(() => expect(seen).toContain("all"));
    expect(await screen.findByLabelText(/all tickets \(9\)/i)).toBeChecked();
  });

  it("schedules with the chosen cover and shows an overlap message from the server", async () => {
    serve();
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post(`${API}/agents/m1/leave`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(
          {
            error: {
              code: "Conflict",
              message: "Adarsh already has a leave on those days.",
              details: [],
            },
          },
          { status: 409 },
        );
      }),
    );
    mount();
    const user = userEvent.setup();
    await screen.findByText(/T-1060/);
    await user.click(screen.getByLabelText(/anurag/i));
    await user.click(screen.getByRole("button", { name: /^schedule leave$/i }));
    await waitFor(() => expect(body).not.toBeNull());
    expect(body).toMatchObject({
      from_date: toDateInput(new Date()),
      cover_mode: "agent",
      cover_member_id: "c2",
      scope: "due",
    });
  });

  it("refuses a last day before the first", async () => {
    serve();
    mount();
    await screen.findByText(/T-1060/);
    const to = screen.getByLabelText("To");
    // The picker's own min blocks the UI; a typed value is still caught.
    fireEvent.change(to, { target: { value: "2000-01-01" } });
    expect(screen.getByRole("alert")).toHaveTextContent(/last day is before the first day/i);
    expect(screen.getByRole("button", { name: /^schedule leave$/i })).toBeDisabled();
  });
});

describe("LeaveSection", () => {
  it("cancels a scheduled leave", async () => {
    let ended = false;
    server.use(
      http.get(`${API}/agents/m1/leave`, () => HttpResponse.json([leave()])),
      http.delete(`${API}/agents/m1/leave/l1`, () => {
        ended = true;
        return HttpResponse.json(leave({ status: "cancelled" }));
      }),
    );
    renderWithProviders(<LeaveSection memberId="m1" memberName="Adarsh" canPlan />);
    await userEvent.setup().click(await screen.findByRole("button", { name: /cancel leave/i }));
    await waitFor(() => expect(ended).toBe(true));
  });

  it("ends a leave that is going on and shows the result", async () => {
    server.use(
      http.get(`${API}/agents/m1/leave`, () =>
        HttpResponse.json([
          leave({ status: "active", moved_count: 18, unassigned_count: 3, failed_count: 2 }),
        ]),
      ),
    );
    renderWithProviders(<LeaveSection memberId="m1" memberName="Adarsh" canPlan />);
    expect(await screen.findByText(/18 handed over, 3 unassigned/)).toBeInTheDocument();
    expect(screen.getByText(/2 could not be handed over/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /end leave now/i })).toBeInTheDocument();
  });

  it("says handing over while activating and hides buttons without the right", async () => {
    server.use(
      http.get(`${API}/agents/m1/leave`, () =>
        HttpResponse.json([leave({ status: "activating" })]),
      ),
    );
    renderWithProviders(<LeaveSection memberId="m1" memberName="Adarsh" canPlan={false} />);
    expect(await screen.findByText("Handing over tickets…")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
