import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { undoSummary, useUndoBulk } from "@/hooks/use-inbox-tools";
import { server } from "@/test/server";

const toasts = vi.hoisted(() => ({ success: vi.fn(), warning: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast: toasts }));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  toasts.success.mockClear();
  toasts.warning.mockClear();
});

describe("useUndoBulk", () => {
  it("posts to the batch undo URL and shows the result itself", async () => {
    let called = false;
    server.use(
      http.post("*/api/tickets/bulk/batch-1/undo", () => {
        called = true;
        return HttpResponse.json({ results: [], restored: 1, skipped: 0, failed: 0 });
      }),
    );
    const { result } = renderHook(() => useUndoBulk(), { wrapper });

    await act(() => result.current.mutateAsync({ batchId: "batch-1" }));
    expect(called).toBe(true);
    expect(toasts.success).toHaveBeenCalledWith("1 restored", expect.any(Object));
  });

  it("lists skipped and failed tickets with their reasons", async () => {
    server.use(
      http.post("*/api/tickets/bulk/batch-2/undo", () =>
        HttpResponse.json({
          restored: 0,
          skipped: 1,
          failed: 1,
          results: [
            {
              ticket_id: "1",
              ok: false,
              outcome: "skipped",
              reason: "Changed since the bulk edit.",
            },
            { ticket_id: "2", ok: false, outcome: "failed", reason: "Your role can't do this." },
          ],
        }),
      ),
    );
    const { result } = renderHook(() => useUndoBulk(), { wrapper });

    await act(() =>
      result.current.mutateAsync({ batchId: "batch-2", labels: { "1": "T-1", "2": "T-2" } }),
    );
    // Nothing restored: a warning, not a success.
    const [title, options] = toasts.warning.mock.calls[0]!;
    expect(title).toBe("0 restored, 1 skipped (changed since), 1 failed");
    render(<>{options.description}</>);
    expect(screen.getByText("T-1: Changed since the bulk edit.")).toBeInTheDocument();
    expect(screen.getByText("T-2: Your role can't do this.")).toBeInTheDocument();
    expect(screen.getByText(/already ran aren't undone/)).toBeInTheDocument();
  });

  it("summarises the counts", () => {
    expect(undoSummary({ restored: 3, skipped: 0, failed: 0 })).toBe("3 restored");
  });
});
