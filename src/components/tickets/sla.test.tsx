import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { formatMinutes, SlaPanel, SlaPill } from "@/components/tickets/sla";
import type { SlaClock, SlaClockExplained, SlaExplanation, TicketSla } from "@/lib/api/types";

const mocked = vi.hoisted(() => ({ reports: false, explanation: null as SlaExplanation | null }));
vi.mock("@/hooks/use-auth", () => ({
  useCurrentUser: () => ({
    user: { access: { actions: mocked.reports ? ["reports"] : [] } },
    perms: { viewReports: false },
  }),
}));
vi.mock("@/hooks/use-inbox-tools", () => ({
  useSlaExplanation: () => ({
    data: mocked.explanation,
    isPending: false,
    isError: false,
    error: null,
  }),
}));

const clock = (minutes_left: number): SlaClock => ({
  target_minutes: 240,
  due_at: "2026-11-11T12:00:00Z",
  stopped_at: null,
  state: "on_track",
  minutes_left,
});
const sla = (over: Partial<TicketSla> & { left?: number } = {}): TicketSla => ({
  policy: null,
  current: "first_reply",
  state: "on_track",
  paused: false,
  first_reply: clock(over.left ?? 130),
  resolve: clock(900),
  ...over,
});

const explained = (over: Partial<SlaClockExplained> = {}): SlaClockExplained => ({
  state: "breached",
  source: "recorded",
  policy: "Urgent support",
  target_minutes: 240,
  started_at: "2026-11-11T08:00:00Z",
  due_at: "2026-11-11T12:00:00Z",
  stopped_at: "2026-11-11T12:30:00Z",
  used_minutes: 270,
  paused_minutes: 30,
  calendar: {
    timezone: "Europe/London",
    days: [1, 2, 3, 4, 5],
    opens: "09:00",
    closes: "17:00",
    always_open: false,
    holidays: [{ day: "2026-11-11", name: "Armistice Day" }],
  },
  owner: {
    assignee_id: "agent-1",
    assignee_name: "Ada",
    team_id: "team-1",
    team_name: "Support",
  },
  reply: { kind: "agent", author: "Grace", at: "2026-11-11T11:30:00Z" },
  recorded_at: "2026-11-11T12:30:00Z",
  ...over,
});

beforeEach(() => {
  mocked.reports = false;
  mocked.explanation = null;
});

describe("formatMinutes", () => {
  it("reads naturally", () => {
    expect(formatMinutes(35)).toBe("35m");
    expect(formatMinutes(130)).toBe("2h 10m");
    expect(formatMinutes(-60)).toBe("1h");
    expect(formatMinutes(60 * 28)).toBe("1d 4h");
  });
});

describe("SlaPill", () => {
  it("shows time left for the current clock", () => {
    render(<SlaPill sla={sla()} />);
    expect(screen.getByText(/First reply: 2h 10m left/)).toBeInTheDocument();
  });

  it("shows Overdue for a breached timer", () => {
    render(<SlaPill sla={sla({ state: "breached", left: -35 })} />);
    expect(screen.getByText(/Overdue 35m/)).toBeInTheDocument();
  });

  it("shows Paused outside business hours", () => {
    render(<SlaPill sla={sla({ paused: true })} />);
    expect(screen.getByText("Paused")).toBeInTheDocument();
  });

  it("hides a met timer in the compact list view and renders nothing without sla", () => {
    const { container, rerender } = render(<SlaPill sla={sla({ state: "met" })} compact />);
    expect(container).toBeEmptyDOMElement();
    rerender(<SlaPill sla={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows Why only with the reports right", () => {
    const { rerender } = render(<SlaPill sla={sla()} ticketId="ticket-1" />);
    expect(screen.queryByRole("button", { name: "Why?" })).not.toBeInTheDocument();
    mocked.reports = true;
    rerender(<SlaPill sla={sla()} ticketId="ticket-1" />);
    expect(screen.getByRole("button", { name: "Why?" })).toBeInTheDocument();
  });

  it("explains a recorded breached clock", async () => {
    mocked.reports = true;
    mocked.explanation = { first_reply: explained(), resolve: explained({ state: "met" }) };
    render(<SlaPill sla={sla()} ticketId="ticket-1" />);
    await userEvent.click(screen.getByRole("button", { name: "Why?" }));
    expect(screen.getByRole("dialog", { name: "Why this SLA?" })).toBeInTheDocument();
    expect(screen.getByText(/Owner at the deadline/)).toBeInTheDocument();
    expect(screen.getAllByText(/Armistice Day/)).toHaveLength(2);
    expect(screen.getAllByText(/outside business hours 09:00–17:00 Europe\/London/)).toHaveLength(
      2,
    );
    expect(screen.getAllByText(/Replied by Grace at/)).toHaveLength(2);
  });

  it("shows live and no-reply wording", async () => {
    mocked.reports = true;
    mocked.explanation = {
      first_reply: explained({ state: "no_reply", source: "live" }),
      resolve: explained({ state: "met" }),
    };
    render(<SlaPill sla={sla()} ticketId="ticket-1" />);
    await userEvent.click(screen.getByRole("button", { name: "Why?" }));
    expect(screen.getByText("Closed without reply")).toBeInTheDocument();
    expect(screen.getByText("Worked out with today's SLA settings.")).toBeInTheDocument();
  });
});

describe("SlaPanel", () => {
  it("shows a first reply resolved without any reply as 'Closed without reply', not met or overdue", () => {
    const quiet: SlaClock = {
      ...clock(-20),
      state: "no_reply",
      stopped_at: "2026-11-11T11:00:00Z",
    };
    const met: SlaClock = { ...clock(30), state: "met", stopped_at: "2026-11-11T11:00:00Z" };
    render(
      <SlaPanel
        sla={sla({ current: "resolve", state: "met", first_reply: quiet, resolve: met })}
      />,
    );
    expect(screen.getByText("Closed without reply")).toBeInTheDocument();
    expect(screen.queryByText(/Overdue/)).not.toBeInTheDocument();
    expect(screen.getByText("Met")).toBeInTheDocument();
  });
});

describe("SLA handover line", () => {
  it("shows the handover and the inherited-late label", async () => {
    const base = explained();
    mocked.reports = true;
    mocked.explanation = {
      first_reply: base,
      resolve: {
        ...base,
        handover: {
          reason: "leave cover",
          from_name: "Neha",
          to_name: "Ravi",
          at: "2026-12-09T09:00:00Z",
          minutes_left: 90,
          inherited_late: true,
        },
      },
    };
    render(<SlaPill sla={sla()} ticketId="t1" />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Why?" }));
    expect(screen.getByTestId("sla-handover")).toHaveTextContent(
      /Handed over from Neha to Ravi for leave cover/,
    );
    expect(screen.getByText("Inherited late")).toBeInTheDocument();
  });
});
