import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { trackSegments } from "@/components/ai/settings/autonomy-parts";
import { AutonomyTab } from "@/components/ai/settings/autonomy-tab";
import type { AutonomyRow } from "@/lib/api/ai-types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const API = "http://localhost:3000/api";

const row = (over: Partial<AutonomyRow> = {}): AutonomyRow => ({
  kind: "reply",
  level: "suggest",
  effective_level: "suggest",
  max_level: "automatic",
  limits: { min_confidence: 0.8 },
  etag: '"v1"',
  track_record: { proposed: 10, unchanged: 5, edited: 3, rejected: 2 },
  ...over,
});

function serve(opts: {
  manage: boolean;
  rows?: AutonomyRow[];
  onPut?: (r: Request, b: unknown) => void;
}) {
  server.use(
    http.get(`${API}/me`, () =>
      HttpResponse.json({
        id: "u1",
        name: "Ada",
        email: "a@x.io",
        role: opts.manage ? "admin" : "supervisor",
        access: { actions: opts.manage ? ["manage_ai"] : [] },
        ai_state: "ok",
        ai_features: {
          autonomy: { state: "available" },
          simulation: { state: "available" },
        },
      }),
    ),
    http.get(`${API}/ai/autonomy`, () => HttpResponse.json({ items: opts.rows ?? [row()] })),
    http.get(`${API}/ai/outcomes`, () => HttpResponse.json({ items: [] })),
    http.put(`${API}/ai/autonomy/:kind`, async ({ request }) => {
      opts.onPut?.(request, await request.json());
      return HttpResponse.json(row({ level: "ask_first", etag: '"v2"' }));
    }),
  );
}

beforeEach(() => vi.clearAllMocks());

describe("AutonomyTab", () => {
  it("saves a level with the row etag in If-Match", async () => {
    let ifMatch: string | null = null;
    let body: unknown;
    serve({
      manage: true,
      onPut: (r, b) => {
        ifMatch = r.headers.get("if-match");
        body = b;
      },
    });
    renderWithProviders(<AutonomyTab />);
    const select = await screen.findByLabelText("Level for Send replies");
    await waitFor(() => expect(select).toBeEnabled());
    await userEvent.click(select);
    await userEvent.click(await screen.findByText("Ask first"));
    await waitFor(() => expect(ifMatch).toBe('"v1"'));
    expect(body).toEqual({ level: "ask_first", limits: { min_confidence: 0.8 } });
  });

  it("disables the controls that need manage_ai when the person lacks it", async () => {
    serve({ manage: false });
    renderWithProviders(<AutonomyTab />);
    expect(await screen.findAllByText(/need the Manage AI right/i)).not.toHaveLength(0);
    expect(await screen.findByRole("button", { name: "Test these settings" })).toBeDisabled();
  });

  it("says 'Changed elsewhere, reloaded' on a 409", async () => {
    serve({ manage: true });
    server.use(
      http.put(`${API}/ai/autonomy/:kind`, () =>
        HttpResponse.json({ error: { code: "conflict", message: "stale" } }, { status: 409 }),
      ),
    );
    renderWithProviders(<AutonomyTab />);
    const select = await screen.findByLabelText("Level for Send replies");
    await userEvent.click(select);
    await userEvent.click(await screen.findByText("Ask first"));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Changed elsewhere")),
    );
  });
});

describe("trackSegments", () => {
  it("turns counts into percentages and drops empty segments", () => {
    const s = trackSegments({ proposed: 10, unchanged: 5, edited: 3, rejected: 2 });
    expect(s.map((x) => [x.key, x.pct])).toEqual([
      ["unchanged", 50],
      ["edited", 30],
      ["rejected", 20],
    ]);
  });
});
