import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { Thread } from "@/components/tickets/thread";
import type { Delivery, Message, Ticket } from "@/lib/api/types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";
const message = (id: string, delivery: Delivery): Message => ({
  id,
  kind: "reply",
  body: `Reply ${id}`,
  author_member_id: "m1",
  author_name: "Asha",
  delivery,
  delivery_reason: delivery === "bounced" ? "Mailbox unavailable" : null,
  email: { to: ["jane@x.com"] },
  created_at: `2026-12-01T10:0${id.slice(-1)}:00Z`,
});
const ticket = (messages: Message[]) =>
  ({ id: "t1", messages, older_messages_cursor: null, handover: null }) as Ticket;

describe("reply delivery", () => {
  it("shows a bounced badge and its reason", () => {
    renderWithProviders(<Thread ticket={ticket([message("m1", "bounced")])} myId="m1" />);
    expect(screen.getByText("Bounced")).toHaveAttribute("title", "Mailbox unavailable");
    expect(screen.getByText("Mailbox unavailable")).toBeInTheDocument();
  });

  it("offers resend for bounced and failed replies, but not sent replies", () => {
    renderWithProviders(
      <Thread
        ticket={ticket([message("m1", "bounced"), message("m2", "failed"), message("m3", "sent")])}
        myId="m1"
      />,
    );
    expect(screen.getAllByRole("button", { name: "Send again" })).toHaveLength(2);
  });

  it("only sends an address when it changed", async () => {
    const bodies: string[] = [];
    server.use(
      http.post(`${API}/tickets/t1/messages/m1/resend`, async ({ request }) => {
        bodies.push(await request.text());
        return HttpResponse.json({ to: ["jane@x.com"] }, { status: 202 });
      }),
    );
    renderWithProviders(<Thread ticket={ticket([message("m1", "bounced")])} myId="m1" />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Send again" }));
    await user.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByRole("button", { name: "Send again" });
    await user.click(screen.getByRole("button", { name: "Send again" }));
    const input = screen.getByRole("textbox", { name: "Email address" });
    await user.clear(input);
    await user.type(input, "new@x.com");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(bodies).toEqual(["", JSON.stringify({ to: "new@x.com" })]);
  });

  it("shows a resend conflict", async () => {
    server.use(
      http.post(`${API}/tickets/t1/messages/m1/resend`, () =>
        HttpResponse.json({ error: { message: "This reply did not bounce." } }, { status: 409 }),
      ),
    );
    renderWithProviders(<Thread ticket={ticket([message("m1", "bounced")])} myId="m1" />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Send again" }));
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This reply did not bounce.");
  });
});
