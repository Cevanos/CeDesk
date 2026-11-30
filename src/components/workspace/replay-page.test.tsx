import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ReplayChanges } from "@/components/workspace/replay-page";
import type { ReplayChange } from "@/lib/api/differentiator-types";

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
