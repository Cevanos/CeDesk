import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { checksSummary, ProofWarning } from "@/components/workspace/email-checks";
import type { EmailAddress } from "@/lib/api/types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const API = "http://localhost:3000/api";
const addr = (over: Partial<EmailAddress> = {}): EmailAddress => ({
  id: "a1",
  address: "support@acme.in",
  name: "Acme",
  signature: "",
  is_default: true,
  ...over,
});

describe("ProofWarning", () => {
  it("warns and sends the check", async () => {
    const sent = vi.fn();
    server.use(
      http.post(`${API}/email-addresses/a1/forwarding-check`, () => {
        sent();
        return HttpResponse.json({}, { status: 202 });
      }),
    );
    renderWithProviders(
      <ProofWarning address={addr({ needs_proof: true, forward_to: "in@cedesk.test" })} />,
    );
    expect(screen.getByRole("note")).toHaveTextContent("does not receive email yet");
    expect(screen.getByText("in@cedesk.test")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /send check/i }));
    await waitFor(() => expect(sent).toHaveBeenCalled());
  });

  it.each([false, undefined])("shows nothing when needs_proof is %s", (needs_proof) => {
    renderWithProviders(<ProofWarning address={addr({ needs_proof })} />);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("does not say all checks pass while email is not taken in", () => {
    const pass = { status: "pass" };
    const a = addr({
      needs_proof: true,
      forwarding: { status: "verified" },
      dns: { spf: pass, dkim: pass, dmarc: pass },
    } as Partial<EmailAddress>);
    expect(checksSummary(a).text).toBe("Not receiving email");
  });
});
