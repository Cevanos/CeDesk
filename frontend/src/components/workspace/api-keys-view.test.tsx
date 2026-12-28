import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiKeysView } from "@/components/workspace/api-keys-view";
import type { ApiKeyRow } from "@/hooks/workspace/api-keys";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const API = "http://localhost:3000/api";
const DAY = 24 * 60 * 60 * 1000;
const inDays = (n: number) => new Date(Date.now() + n * DAY).toISOString();

const key = (over: Partial<ApiKeyRow> = {}): ApiKeyRow => ({
  id: "k1",
  name: "Billing sync",
  access: "read",
  last4: "abcd",
  created_by: "me1",
  created_at: "2026-12-01T00:00:00Z",
  expires_at: null,
  revoked_at: null,
  ...over,
});

function serve(keys: ApiKeyRow[]) {
  server.use(
    http.get(`${API}/me`, () =>
      HttpResponse.json({ id: "me1", name: "Asha", email: "a@x.io", role: "admin" }),
    ),
    http.get(`${API}/teams`, () => HttpResponse.json([])),
    http.get(`${API}/api-keys`, () => HttpResponse.json(keys)),
  );
}

beforeEach(() => vi.clearAllMocks());

describe("ApiKeysView expiry", () => {
  it("shows each expiry state, and only Revoked for a revoked key", async () => {
    serve([
      key({ id: "a", name: "Old key" }),
      key({ id: "b", name: "Soon key", expires_at: inDays(3) }),
      key({ id: "c", name: "Gone key", expires_at: inDays(-1) }),
      key({ id: "d", name: "Dead key", expires_at: inDays(-1), revoked_at: inDays(-2) }),
    ]);
    renderWithProviders(<ApiKeysView />);
    expect(await screen.findByText(/No end date/)).toBeInTheDocument();
    expect(screen.getByText("Expires in 3 days")).toBeInTheDocument();
    expect(screen.getAllByText("Expired")).toHaveLength(1);
    const dead = screen.getByText("Dead key").closest("li")!;
    expect(dead).not.toHaveTextContent(/Expire/);
  });

  it("sends no expires_in_days for Never", async () => {
    serve([]);
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post(`${API}/api-keys`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...key(), key: "ck_secret" });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ApiKeysView />);
    await user.click(await screen.findByRole("button", { name: /Make API key/ }));
    await user.type(screen.getByLabelText("Name"), "Billing sync");
    await user.click(screen.getByLabelText("Access level"));
    await user.click(await screen.findByText("Read only"));
    await user.click(screen.getByLabelText("Expires"));
    await user.click(await screen.findByText("Never"));
    await user.click(screen.getByRole("button", { name: "Make key" }));
    await waitFor(() => expect(body).not.toBeNull());
    expect(body).toEqual({ name: "Billing sync", access: "read" });
  });
});

describe("ApiKeysView rotate", () => {
  it("shows Rotate only on the member's own live keys", async () => {
    serve([
      key({ id: "a", name: "Mine" }),
      key({ id: "b", name: "Theirs", created_by: "other" }),
      key({ id: "c", name: "Revoked mine", revoked_at: inDays(-1) }),
    ]);
    renderWithProviders(<ApiKeysView />);
    await screen.findByText("Mine");
    await waitFor(() => expect(screen.getAllByRole("button", { name: /Rotate/ })).toHaveLength(1));
    expect(screen.getByText("Mine").closest("li")).toHaveTextContent("Rotate");
  });

  it("rotates and shows the new secret once", async () => {
    serve([key()]);
    let body: unknown = null;
    server.use(
      http.post(`${API}/api-keys/k1/rotate`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ ...key({ last4: "wxyz" }), key: "ck_new_secret" });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ApiKeysView />);
    await user.click(await screen.findByRole("button", { name: /Rotate/ }));
    expect(screen.getByText(/gets a new secret/)).toBeInTheDocument();
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Rotate" }));
    expect(await screen.findByText("ck_new_secret")).toBeInTheDocument();
    expect(body).toEqual({});
  });

  it("asks an expired key for a new end date and shows server errors", async () => {
    serve([key({ expires_at: inDays(-1) })]);
    let body: unknown = null;
    server.use(
      http.post(`${API}/api-keys/k1/rotate`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(
          {
            error: {
              code: "Forbidden",
              message: "Only the Admin who made this key can rotate it.",
            },
          },
          { status: 403 },
        );
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ApiKeysView />);
    await user.click(await screen.findByRole("button", { name: /Rotate/ }));
    expect(screen.queryByText("Keep the current end date")).not.toBeInTheDocument();
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Rotate" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only the Admin/);
    expect(body).toEqual({ expires_in_days: 90 });
  });
});
