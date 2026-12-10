import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it, vi } from "vitest";

import { NotificationBell } from "@/components/layout/notification-bell";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

it("renders bounced reply notifications", async () => {
  server.use(
    http.get("http://localhost:3000/api/notifications", () =>
      HttpResponse.json({
        unread: 1,
        items: [
          {
            id: "n1",
            kind: "reply_bounced",
            text: "Your reply on T-1042 didn't reach jane@x.com: Refund",
            ticket_id: "t1",
            read: false,
            created_at: "2026-12-01T10:00:00Z",
          },
        ],
      }),
    ),
  );
  renderWithProviders(<NotificationBell />);
  await userEvent.setup().click(screen.getByRole("button", { name: /Notifications/ }));
  expect(await screen.findByLabelText("Reply bounced")).toBeInTheDocument();
  expect(screen.getByText(/didn't reach jane@x.com/)).toBeInTheDocument();
});
