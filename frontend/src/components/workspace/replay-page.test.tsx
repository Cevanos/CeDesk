import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ReplayBody, ReplayChanges } from "@/components/workspace/replay-page";
import type { Replay, ReplayChange } from "@/lib/api/differentiator-types";
import { renderWithProviders } from "@/test/render";

function renderChanges(changes?: ReplayChange[] | null) {
  return render(
    <table>
      <tbody>
        <tr>
          <td>
            <ReplayChanges changes={changes} />
          </td>
        </tr>
      </tbody>
    </table>,
  );
}

describe("ReplayChanges", () => {
  it("renders replay changes from the API list", () => {
    renderChanges([
      { field: "type", before: null, after: "Refund" },
      { field: "team", before: "Shipping", after: "Billing" },
      { field: "tags", before: null, after: "vip, refund" },
    ]);

    expect(screen.getByText("Type:").parentElement).toHaveTextContent("Type: – → Refund");
    expect(screen.getByText("Team:").parentElement).toHaveTextContent("Team: Shipping → Billing");
    expect(screen.getByText("Tags added:").parentElement).toHaveTextContent(
      "Tags added: vip, refund",
    );
    expect(screen.queryByText(/0:/)).not.toBeInTheDocument();
  });

  it("renders a dash for an empty changes list", () => {
    renderChanges([]);

    expect(screen.getByRole("cell")).toHaveTextContent("–");
  });
});

const replay = (overrides: Partial<Replay>): Replay => ({
  id: "replay-1",
  name: "Route refunds",
  kind: "rule",
  event: "created",
  team_counts: {},
  state: "done",
  checked: 4,
  matched: 3,
  would_change: 2,
  conflicts: 0,
  samples: [],
  ...overrides,
});

describe("ReplayBody", () => {
  it("shows a sandbox comparison", () => {
    renderWithProviders(
      <ReplayBody
        r={replay({
          kind: "sandbox",
          summary: "Would end differently on 2 of 4 tickets.",
          team_counts: {
            live: { Billing: 3, "No team": 1 },
            draft: { Billing: 1, "No team": 2 },
          },
          samples: [
            {
              ticket_id: "ticket-1",
              number: 10,
              subject: "Refund",
              changes: [{ field: "tags", before: "live-tag", after: "sandbox-tag" }],
            },
            { ticket_id: "ticket-2", number: 11, subject: "Email only", changes: [] },
          ],
        })}
      />,
    );

    expect(screen.getByRole("heading", { name: "Sandbox vs live" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Live → Sandbox" })).toBeInTheDocument();
    expect(
      within(screen.getByRole("row", { name: "Billing 3 1" })).getAllByRole("cell"),
    ).toHaveLength(3);
    expect(screen.getByRole("row", { name: "No team 1 2" })).toBeInTheDocument();
    expect(screen.getByText("Tags added:").parentElement).toHaveTextContent(
      "Tags added: live-tag → sandbox-tag",
    );
    expect(screen.getByText("Only actions differ")).toBeInTheDocument();
    expect(screen.queryByText("Conflicts")).not.toBeInTheDocument();
  });

  it("treats flow as a workflow", () => {
    renderWithProviders(
      <ReplayBody r={replay({ kind: "flow", would_wait: 2, team_counts: {} })} />,
    );

    expect(screen.getByRole("heading", { name: /Replay of workflow/ })).toBeInTheDocument();
    expect(screen.getByText("Would wait")).toBeInTheDocument();
  });
});
