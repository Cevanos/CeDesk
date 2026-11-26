import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { TicketRow, waitingText } from "@/components/tickets/list/ticket-row";
import { makeSummary } from "@/test/fixtures";

describe("TicketRow", () => {
  it("links to the ticket and shows its key facts", () => {
    render(
      <TicketRow
        t={makeSummary({ id: "abc", label: "T-77", subject: "Refund please", priority: "urgent" })}
        showStatus={false}
      />,
    );
    expect(screen.getByRole("link")).toHaveAttribute("href", "/tickets/abc");
    expect(screen.getByText("T-77")).toBeInTheDocument();
    expect(screen.getByText("Refund please")).toBeInTheDocument();
    expect(screen.getByText("Urgent")).toBeInTheDocument();
  });

  it("marks unassigned tickets and VIP customers", () => {
    render(
      <TicketRow
        t={makeSummary({
          assignee_name: null,
          contact: { name: "Bo", email: "b@x.io", vip: true },
        })}
        showStatus={false}
      />,
    );
    expect(screen.getByTitle("Unassigned")).toBeInTheDocument();
    expect(screen.getByText("VIP")).toBeInTheDocument();
  });

  it("shows the assignee when there is one", () => {
    render(<TicketRow t={makeSummary({ assignee_name: "Grace Hopper" })} showStatus={false} />);
    expect(screen.getByTitle("Assigned to Grace Hopper")).toBeInTheDocument();
  });

  it("shows the status badge only when it differs from the active tab", () => {
    const { rerender } = render(<TicketRow t={makeSummary({ status: "pending" })} showStatus />);
    expect(screen.getByText("Pending")).toBeInTheDocument();
    rerender(<TicketRow t={makeSummary({ status: "pending" })} showStatus={false} />);
    expect(screen.queryByText("Pending")).not.toBeInTheDocument();
  });

  it("collapses extra tags into a count", () => {
    render(<TicketRow t={makeSummary({ tags: ["a", "b", "c", "d"] })} showStatus={false} />);
    expect(screen.getByText("+2")).toBeInTheDocument();
  });

  it("shows the topic, the language by name and a waiting-to-accept chip", () => {
    render(
      <TicketRow
        t={makeSummary({ topic: "General question", language: "hi", accepted: false })}
        showStatus={false}
      />,
    );
    expect(screen.getByText("General question")).toBeInTheDocument();
    expect(screen.getByText("Hindi")).toBeInTheDocument();
    expect(screen.getByText("Waiting to accept")).toBeInTheDocument();
  });

  it("shows no waiting chip once the chat is accepted", () => {
    render(<TicketRow t={makeSummary({ accepted: true })} showStatus={false} />);
    expect(screen.queryByText("Waiting to accept")).not.toBeInTheDocument();
  });

  it("shows how long the customer has waited on us", () => {
    const since = new Date(Date.now() - 3 * 3600_000).toISOString();
    render(<TicketRow t={makeSummary({ waiting_since: since })} showStatus={false} />);
    expect(screen.getByText("Waiting 3h")).toBeInTheDocument();
  });

  it("shows no customer-waiting chip when we wrote last or it is resolved", () => {
    const since = new Date(Date.now() - 3 * 3600_000).toISOString();
    const { rerender } = render(
      <TicketRow t={makeSummary({ waiting_since: null })} showStatus={false} />,
    );
    expect(screen.queryByText(/^Waiting \d/)).not.toBeInTheDocument();
    rerender(
      <TicketRow
        t={makeSummary({ waiting_since: since, status: "resolved" })}
        showStatus={false}
      />,
    );
    expect(screen.queryByText("Waiting 3h")).not.toBeInTheDocument();
  });
});

describe("waitingText", () => {
  const ago = (ms: number) => new Date(Date.now() - ms).toISOString();

  it("reads short", () => {
    expect(waitingText(ago(10_000))).toBe("Just replied");
    expect(waitingText(ago(25 * 60_000))).toBe("Waiting 25m");
    expect(waitingText(ago(2 * 86_400_000))).toBe("Waiting 2d");
  });

  it("gives a date when it is long ago", () => {
    expect(waitingText(ago(60 * 86_400_000))).toMatch(/^Waiting since /);
  });
});
