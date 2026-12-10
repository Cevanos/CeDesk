import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BulkBar } from "@/components/tickets/inbox/bulk-bar";
import type { BulkResult } from "@/lib/api/types";

const mocked = vi.hoisted(() => ({
  bulk: null as BulkResult | null,
  undo: vi.fn(),
  success: vi.fn(),
  warning: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: { success: mocked.success, warning: mocked.warning, error: vi.fn() },
}));
vi.mock("@/hooks/use-auth", () => ({
  useCurrentUser: () => ({ user: { id: "me" }, perms: { assignOthers: true } }),
}));
vi.mock("@/hooks/use-workspace", () => ({
  useAgents: () => ({ data: [] }),
  useTeams: () => ({ data: [] }),
}));
vi.mock("@/hooks/use-inbox-tools", () => ({
  BULK_MAX: 100,
  useBulkTickets: () => ({
    isPending: false,
    mutate: (_value: unknown, options: { onSuccess: (result: BulkResult) => void }) =>
      options.onSuccess(mocked.bulk as BulkResult),
  }),
  useUndoBulk: () => ({ isPending: false, mutate: mocked.undo }),
}));

const bulkResult = (over: Partial<BulkResult> = {}): BulkResult => ({
  results: [{ ticket_id: "1", ok: true, error: null }],
  succeeded: 1,
  failed: 0,
  batch_id: "batch-1",
  undo_until: "2099-01-01T00:00:00Z",
  ...over,
});

const LABELS = { "1": "T-1", "2": "T-2" };

function openBar() {
  return render(<BulkBar ids={["1"]} labels={LABELS} onClear={vi.fn()} onDone={vi.fn()} />);
}

beforeEach(() => {
  mocked.bulk = bulkResult();
  mocked.undo.mockClear();
  mocked.success.mockClear();
  mocked.warning.mockClear();
});

describe("BulkBar undo", () => {
  it("offers Undo for a current batch and hides it without a batch", async () => {
    const view = openBar();
    await userEvent.click(screen.getByRole("button", { name: "Unsnooze" }));
    expect(mocked.success.mock.calls[0]?.[1]?.action?.label).toBe("Undo");
    expect(mocked.success.mock.calls[0]?.[1]?.duration).toBe(Infinity);

    view.unmount();
    mocked.success.mockClear();
    mocked.bulk = bulkResult({ batch_id: null, undo_until: null });
    openBar();
    await userEvent.click(screen.getByRole("button", { name: "Unsnooze" }));
    expect(mocked.success.mock.calls[0]?.[1]?.action).toBeUndefined();
  });

  it("hides Undo once the window has passed", async () => {
    mocked.bulk = bulkResult({ undo_until: "2000-01-01T00:00:00Z" });
    openBar();
    await userEvent.click(screen.getByRole("button", { name: "Unsnooze" }));
    expect(mocked.success.mock.calls[0]?.[1]?.action).toBeUndefined();
  });

  it("Undo still works after the bar is gone", async () => {
    const view = openBar();
    await userEvent.click(screen.getByRole("button", { name: "Unsnooze" }));
    const undo = mocked.success.mock.calls[0]![1].action;
    view.unmount(); // a fully successful bulk edit clears the selection
    act(() => undo.onClick());
    expect(mocked.undo).toHaveBeenCalledWith({ batchId: "batch-1", labels: LABELS });
  });
});
