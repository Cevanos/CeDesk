import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { AiActivityView } from "@/components/ai/activity/activity-view";
import { undoError } from "@/components/ai/activity/format";
import { ApiError } from "@/lib/api/client";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const action = {
  id: "a1",
  ticket_id: "t1",
  kind: "priority",
  state: "executed",
  reversible: true,
  reason: "Customer is angry",
  before: "normal",
  after: "high",
  created_at: "2026-12-01T10:00:00Z",
};

function failUndo(status: number, code: string, details: unknown[] = []) {
  server.use(
    http.get("*/api/ai/actions", () => HttpResponse.json({ items: [action], next_cursor: null })),
    http.post("*/api/ai/actions/a1/undo", () =>
      HttpResponse.json({ error: { code, message: code, details } }, { status }),
    ),
  );
}

async function clickUndo() {
  renderWithProviders(<AiActivityView />);
  await userEvent.click(await screen.findByRole("button", { name: /^undo$/i }));
  // The confirm box has its own Undo button, rendered last.
  await userEvent.click(screen.getAllByRole("button", { name: /^undo$/i }).at(-1)!);
}

describe("undoError", () => {
  it("maps each code", () => {
    const mk = (status: number, code: string, details: ApiError["details"] = []) =>
      new ApiError({ status, code, message: "m", details });
    expect(undoError(mk(409, "not_reversible"))).toBe("Can't undo");
    expect(undoError(mk(410, "window_passed"))).toBe("Over 7 days");
    expect(undoError(mk(409, "changed_since", [{ field: "current", message: "urgent" }]))).toBe(
      "Someone changed it since. Current value: urgent",
    );
  });
});

describe("AiActivityView Undo", () => {
  it("shows the current value on 409 changed_since", async () => {
    failUndo(409, "changed_since", [{ field: "current", message: "urgent" }]);
    await clickUndo();
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Someone changed it since. Current value: urgent",
      ),
    );
  });

  it("shows Can't undo on 409 not_reversible", async () => {
    failUndo(409, "not_reversible");
    await clickUndo();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Can't undo"));
  });

  it("shows Over 7 days on 410 window_passed", async () => {
    failUndo(410, "window_passed");
    await clickUndo();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Over 7 days"));
  });
});
