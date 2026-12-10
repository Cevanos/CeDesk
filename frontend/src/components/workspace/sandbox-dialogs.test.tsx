import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SandboxReplayDialog } from "@/components/workspace/sandbox-dialogs";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

beforeEach(() => push.mockClear());

describe("SandboxReplayDialog", () => {
  it("starts a sandbox replay with the ticket limit", async () => {
    let body: unknown;
    server.use(
      http.post("*/api/sandbox/replay", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ id: "replay-7" }, { status: 202 });
      }),
    );
    renderWithProviders(<SandboxReplayDialog open onClose={() => undefined} />);

    const user = userEvent.setup();
    const input = screen.getByLabelText("How many of the newest tickets");
    await user.clear(input);
    await user.type(input, "250");
    await user.click(screen.getByRole("button", { name: "Start replay" }));

    await waitFor(() => expect(body).toEqual({ ticket_limit: 250, include_resolved: false }));
    expect(push).toHaveBeenCalledWith("/settings/replays/replay-7");
  });

  it("shows the API message for a running replay", async () => {
    server.use(
      http.post("*/api/sandbox/replay", () =>
        HttpResponse.json(
          { error: { code: "ReplayBusy", message: "A sandbox replay is already running." } },
          { status: 409 },
        ),
      ),
    );
    renderWithProviders(<SandboxReplayDialog open onClose={() => undefined} />);

    await userEvent.click(screen.getByRole("button", { name: "Start replay" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A sandbox replay is already running.",
    );
  });
});
