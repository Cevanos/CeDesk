import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { BriefingCard } from "@/components/ai/briefing-card";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("@/hooks/ai/feature", () => ({
  useAiFeature: () => ({ state: "available", visible: true, usable: true, loading: false }),
}));

const API = "http://localhost:3000/api";

describe("BriefingCard", () => {
  it("shows the list without a sentence and runs an action's method and path", async () => {
    let called: string | null = null;
    server.use(
      http.get(`${API}/briefing`, () =>
        HttpResponse.json({
          state: "ai_down",
          summary: null,
          since: { handled: 12 },
          needs_you: [
            {
              kind: "approval",
              id: "a1",
              ticket_id: "t9",
              title: "Refund for order 55",
              why: "Waiting for approval",
              actions: [{ label: "Approve", method: "POST", path: "/ai/actions/a1/approve" }],
            },
          ],
          next_cursor: null,
        }),
      ),
      http.post(`${API}/ai/actions/a1/approve`, () => {
        called = "approve";
        return HttpResponse.json({});
      }),
    );
    renderWithProviders(<BriefingCard />);
    const link = await screen.findByRole("link", { name: "Refund for order 55" });
    expect(link).toHaveAttribute("href", "/tickets/t9");
    expect(called).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(called).toBe("approve"));
    expect(await screen.findByText(/Done: Approve/)).toBeInTheDocument();
  });
});
