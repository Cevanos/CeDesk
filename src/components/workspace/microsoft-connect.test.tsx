import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { MICROSOFT_RESULTS, MicrosoftSection } from "@/components/workspace/microsoft-connect";
import type { EmailAddress } from "@/lib/api/types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("next/navigation", () => ({
  usePathname: () => "/settings/email",
  useRouter: () => ({ replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const API = "http://localhost:3000/api";
const addr = (over: Partial<EmailAddress> = {}): EmailAddress => ({
  id: "a1",
  address: "support@acme.in",
  name: "Acme",
  signature: "",
  is_default: true,
  ...over,
});
const available = (body: { available: boolean; reason?: string }) =>
  server.use(http.get(`${API}/email/microsoft`, () => HttpResponse.json(body)));

describe("MicrosoftSection", () => {
  it("offers Connect when Microsoft is available", async () => {
    available({ available: true });
    renderWithProviders(<MicrosoftSection address={addr()} />);
    expect(await screen.findByRole("button", { name: /connect microsoft 365/i })).toBeTruthy();
  });

  it("explains when Microsoft is not available", async () => {
    available({ available: false, reason: "Not set up on this server." });
    renderWithProviders(<MicrosoftSection address={addr()} />);
    expect(await screen.findByText(/not set up on this server/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /connect/i })).toBeNull();
  });

  it("shows a connected address with times and Disconnect", () => {
    renderWithProviders(
      <MicrosoftSection
        address={addr({
          microsoft: {
            status: "connected",
            connected_since: "2026-12-01T00:00:00Z",
            last_polled_at: null,
            last_received_at: null,
          },
        })}
      />,
    );
    expect(screen.getByText("Connected", { selector: "span" })).toBeTruthy();
    expect(screen.getByText(/older mail isn.t imported/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Disconnect" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reconnect" })).toBeNull();
  });

  it.each(["needs_reconnect", "error"])("warns and offers Reconnect for %s", (status) => {
    renderWithProviders(
      <MicrosoftSection
        address={addr({ microsoft: { status, status_detail: "The sign-in expired." } })}
      />,
    );
    expect(screen.getByRole("alert").textContent).toContain("The sign-in expired.");
    expect(screen.getByRole("button", { name: "Reconnect" })).toBeTruthy();
  });
});

describe("MICROSOFT_RESULTS", () => {
  it("covers every result code", () => {
    expect(Object.keys(MICROSOFT_RESULTS).sort()).toEqual(
      [
        "campaigns",
        "connected",
        "denied",
        "expired",
        "no_access",
        "tenant_taken",
        "try_again",
        "unavailable",
        "wrong_tenant",
      ].sort(),
    );
  });
});
