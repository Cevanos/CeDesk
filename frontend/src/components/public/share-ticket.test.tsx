import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { ShareTicket } from "@/components/public/share-ticket";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";

describe("ShareTicket", () => {
  it("changes a person's access from the list", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.get(`${API}/portal/tickets/t1/shares`, () =>
        HttpResponse.json([{ id: "s1", email: "sam@x.com", role: "view" }]),
      ),
      http.post(`${API}/portal/tickets/t1/shares`, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({ id: "s1", email: "sam@x.com", role: "reply" });
      }),
    );
    renderWithProviders(<ShareTicket id="t1" />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Share" }));
    await user.click(await screen.findByRole("combobox", { name: "Access for sam@x.com" }));
    await user.keyboard("{ArrowDown}");
    await user.click(await screen.findByRole("option", { name: "View and reply" }));
    await waitFor(() => expect(bodies).toEqual([{ email: "sam@x.com", role: "reply" }]));
  });
});
