import { screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { ArchivedTickets } from "@/components/tickets/sidebar";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";

function renderArchive(contactId?: string) {
  return renderWithProviders(
    <dl>
      <dt>Other tickets</dt>
      <dd>3</dd>
      <ArchivedTickets contactId={contactId} />
    </dl>,
  );
}

describe("ticket sidebar archive", () => {
  it("shows five of seven archived tickets and links to the full customer history", async () => {
    const tickets = Array.from({ length: 7 }, (_, index) => ({
      id: `archived-${index + 1}`,
      label: `T-${1042 + index}`,
      subject: `Archived subject ${index + 1}`,
      resolved_at: `2026-11-${String(index + 1).padStart(2, "0")}T12:00:00Z`,
    }));
    server.use(
      http.get(`${API}/archive/tickets`, ({ request }) => {
        expect(new URL(request.url).searchParams.get("contact_id")).toBe("contact-1");
        return HttpResponse.json({ items: tickets });
      }),
    );

    renderArchive("contact-1");

    expect(await screen.findByText("Archived")).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument();
    const links = screen
      .getAllByRole("link")
      .filter((link) => link.getAttribute("href")?.startsWith("/archive/"));
    expect(links).toHaveLength(5);
    links.forEach((link, index) =>
      expect(link).toHaveAttribute("href", `/archive/archived-${index + 1}`),
    );
    expect(screen.getByRole("link", { name: "See all" })).toHaveAttribute(
      "href",
      "/customers/contact-1",
    );
  });

  it("hides the archived row when there are no archived tickets", async () => {
    let requests = 0;
    server.use(
      http.get(`${API}/archive/tickets`, () => {
        requests += 1;
        return HttpResponse.json({ items: [] });
      }),
    );

    renderArchive("contact-1");

    await waitFor(() => expect(requests).toBe(1));
    expect(screen.queryByText("Archived")).not.toBeInTheDocument();
  });

  it("hides an archive error while leaving the customer panel content rendered", async () => {
    let requests = 0;
    server.use(
      http.get(`${API}/archive/tickets`, () => {
        requests += 1;
        return HttpResponse.json({ detail: "Forbidden" }, { status: 403 });
      }),
    );

    renderArchive("contact-1");

    await waitFor(() => expect(requests).toBe(1));
    expect(screen.queryByText("Archived")).not.toBeInTheDocument();
    expect(screen.getByText("Other tickets")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
  });

  it("does not request the archive without a contact", async () => {
    let requests = 0;
    server.use(
      http.get(`${API}/archive/tickets`, () => {
        requests += 1;
        return HttpResponse.json({ items: [] });
      }),
    );

    renderArchive();
    await Promise.resolve();

    expect(requests).toBe(0);
    expect(screen.queryByText("Archived")).not.toBeInTheDocument();
  });
});
