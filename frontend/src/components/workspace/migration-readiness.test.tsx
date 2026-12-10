import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { CutoverDialog } from "@/components/workspace/migration-readiness";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";
const run = {
  id: "r1",
  source: "zendesk",
  state: "done",
  kinds: ["tickets"],
  counts: {},
  sync_on: false,
  last_sync_at: null,
  last_error: null,
  open_checks: 1,
  signed_off_at: null,
  signed_off_by_id: null,
  signed_off_by: null,
  sign_off_note: null,
  accepted_exceptions: null,
  report: { open_failures: 1, losses: [], warnings: [], reconciliation: {} },
};

function mount(overrides: Record<string, unknown> = {}, defaultChecks = true) {
  server.use(
    http.get(`${API}/imports/runs/r1/cutover`, () =>
      HttpResponse.json({ run_id: "r1", source: "zendesk", ready: false, checks: [] }),
    ),
    http.get(`${API}/imports/runs/r1`, () => HttpResponse.json({ ...run, ...overrides })),
  );
  if (defaultChecks)
    server.use(
      http.get(`${API}/imports/runs/r1/checks`, () =>
        HttpResponse.json({ checks: [], next_cursor: null }),
      ),
    );
  renderWithProviders(<CutoverDialog runId="r1" onClose={vi.fn()} />);
}

describe("migration sign-off", () => {
  it("renders check problems and changes made in CeDesk", async () => {
    server.use(
      http.get(`${API}/imports/runs/r1/checks`, () =>
        HttpResponse.json({
          checks: [
            {
              id: "c1",
              ticket_id: "t1",
              ticket_number: 1042,
              ticket_subject: "Missing message",
              external_id: "z1",
              state: "open",
              checked_at: "2026-12-01T10:00:00Z",
              problems: [
                {
                  kind: "messages",
                  expected: 12,
                  saved: 11,
                  changed_since_import: true,
                  note: null,
                },
              ],
            },
          ],
          next_cursor: null,
        }),
      ),
    );
    mount({}, false);
    expect(await screen.findByText("Messages: source 12 · saved 11")).toBeInTheDocument();
    expect(screen.getByText("Changed in CeDesk since import")).toBeInTheDocument();
  });

  it("rechecks and shows the result", async () => {
    const posted = vi.fn();
    server.use(
      http.post(`${API}/imports/runs/r1/checks/recheck`, () => {
        posted();
        return HttpResponse.json({
          run_id: "r1",
          checked: 8,
          with_problems: 2,
          open: 2,
          changed_since_import: 1,
        });
      }),
    );
    mount();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Recheck" }));
    expect(await screen.findByText("Checked 8 tickets: 2 with problems")).toBeInTheDocument();
    expect(posted).toHaveBeenCalledOnce();
  });

  it("posts the note and accepted exceptions, then shows a conflict", async () => {
    let body: unknown;
    server.use(
      http.post(`${API}/imports/runs/r1/sign-off`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(
          { error: { message: "This import is already signed off." } },
          { status: 409 },
        );
      }),
    );
    mount();
    await userEvent.setup().type(await screen.findByLabelText("Sign-off note"), "Checked totals");
    await userEvent.click(screen.getByRole("checkbox", { name: "Accept 2 open exceptions" }));
    await userEvent.click(screen.getByRole("button", { name: "Sign off" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This import is already signed off.",
    );
    expect(body).toEqual({ note: "Checked totals", accept_exceptions: true });
  });

  it("shows who verified a signed-off import", async () => {
    mount({
      open_checks: 0,
      signed_off_at: "2026-12-01T10:00:00Z",
      signed_off_by: "Asha Rao",
      sign_off_note: "Ready",
      accepted_exceptions: 2,
    });
    expect(await screen.findByText(/Verified by Asha Rao on/)).toBeInTheDocument();
    expect(screen.getByText("2 exceptions accepted")).toBeInTheDocument();
  });

  it("only shows the accept checkbox when exceptions are open", async () => {
    mount({ open_checks: 0, report: { ...run.report, open_failures: 0 } });
    await screen.findByLabelText("Sign-off note");
    await waitFor(() => expect(screen.queryByRole("checkbox")).not.toBeInTheDocument());
  });
});
