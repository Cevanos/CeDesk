import { fireEvent, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { AskPanel } from "@/components/ai/ask-box";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

describe("AskPanel", () => {
  it("a change shows a preview and nothing is confirmed until Confirm is pressed", async () => {
    let confirmed = 0;
    server.use(
      http.post("*/api/ask", () =>
        HttpResponse.json({
          id: "a1",
          type: "change",
          message: "Close the old promo tickets.",
          count: 3,
          proposal_id: "p1",
        }),
      ),
      http.post("*/api/ask/p1/confirm", () => {
        confirmed += 1;
        return HttpResponse.json({ done: 3, unchanged: 0, failed: [], action_ids: [] });
      }),
    );
    renderWithProviders(<AskPanel />);
    fireEvent.change(screen.getByLabelText("Ask or tell"), { target: { value: "close promo" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));

    expect(await screen.findByText("This will change 3 tickets")).toBeTruthy();
    expect(confirmed).toBe(0);

    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(confirmed).toBe(1));
    expect(await screen.findByText(/3 changed/)).toBeTruthy();
  });

  it("says a confirm expired on 410", async () => {
    server.use(
      http.post("*/api/ask", () =>
        HttpResponse.json({ id: "a1", type: "change", count: 1, proposal_id: "p1" }),
      ),
      http.post("*/api/ask/p1/confirm", () =>
        HttpResponse.json({ error: { code: "gone", message: "gone" } }, { status: 410 }),
      ),
    );
    renderWithProviders(<AskPanel />);
    fireEvent.change(screen.getByLabelText("Ask or tell"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/expired after 30 minutes/)).toBeTruthy();
  });
});
