import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { NewTicketForm } from "@/components/tickets/new-ticket-form";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

const API = "http://localhost:3000/api";

const asha = {
  id: "c1",
  name: "Asha Verma",
  email: "asha@example.com",
  other_emails: ["asha.v@home.example"],
  company: null,
};

function mount(customers: unknown[] = [asha]) {
  const sent: Record<string, unknown>[] = [];
  server.use(
    http.get(`${API}/me`, () =>
      HttpResponse.json({
        id: "m1",
        member_id: "m1",
        name: "Agent",
        email: "agent@x.com",
        role: "agent",
        workspace: "acme",
      }),
    ),
    http.get(`${API}/ticket-types`, () => HttpResponse.json([])),
    http.get(`${API}/teams`, () => HttpResponse.json([])),
    http.get(`${API}/agents`, () => HttpResponse.json([])),
    http.get(`${API}/contacts`, () => HttpResponse.json({ contacts: customers })),
    http.get(`${API}/companies`, () => {
      return HttpResponse.json({ items: [] });
    }),
    http.post(`${API}/companies`, async ({ request }) => {
      const body = (await request.json()) as { name: string };
      return HttpResponse.json({ id: "co1", name: body.name, member_count: 0 }, { status: 201 });
    }),
    http.post(`${API}/tickets`, async ({ request }) => {
      sent.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ id: "t1", label: "T-1" }, { status: 201 });
    }),
  );
  renderWithProviders(<NewTicketForm />);
  return sent;
}

describe("new ticket customer step", () => {
  it("creates the ticket for a picked customer", async () => {
    const sent = mount();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Subject"), "Refund");
    await user.type(screen.getByLabelText("Search customers"), "asha");
    await user.click(await screen.findByRole("button", { name: /Asha Verma/ }));
    await user.click(screen.getAllByRole("button", { name: "Create ticket" }).at(-1)!);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]!.contact).toEqual({ name: "Asha Verma", email: "asha@example.com" });
  });

  it("sends company_id for a new customer with a company created on the spot", async () => {
    const sent = mount([]);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Subject"), "Hello");
    await user.type(screen.getByLabelText("Search customers"), "Ravi Nair");
    await user.click(screen.getByRole("button", { name: /Add new customer/ }));
    expect(screen.getByLabelText("Name", { selector: "#name" })).toHaveValue("Ravi Nair");
    await user.type(screen.getByLabelText("Email", { selector: "#email" }), "ravi@example.com");
    await user.type(screen.getByLabelText("Search companies"), "Acme");
    await user.click(await screen.findByRole("button", { name: /Create “Acme”/ }));
    await user.click(screen.getAllByRole("button", { name: "Create ticket" }).at(-1)!);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]!.contact).toEqual({
      name: "Ravi Nair",
      email: "ravi@example.com",
      company_id: "co1",
    });
  });

  it("offers the existing customer when the typed email is theirs", async () => {
    mount();
    const user = userEvent.setup();
    await screen.findByLabelText("Subject");
    await user.click(screen.getByRole("button", { name: /Add new customer/ }));
    await user.type(screen.getByLabelText("Email", { selector: "#email" }), "asha.v@home.example");
    await user.click(await screen.findByRole("button", { name: "Use this customer" }));
    expect(screen.getByText("Asha Verma")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
  });

  it("asks for a customer when nothing is chosen", async () => {
    mount();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Subject"), "Hello");
    await user.click(screen.getAllByRole("button", { name: "Create ticket" }).at(-1)!);
    expect(await screen.findByText("Choose a customer or add a new one.")).toBeInTheDocument();
  });
});
