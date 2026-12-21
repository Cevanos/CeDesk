import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { importedRows } from "@/components/tickets/imported-card";
import { isHistoricalAuthor } from "@/components/tickets/thread";
import { credentialLines } from "@/components/workspace/imports-credential-status";
import {
  ImportFieldPlan,
  openDecisions,
  planWithDefaults,
} from "@/components/workspace/imports-field-plan";
import { FreshdeskKeyInfo } from "@/components/workspace/imports-freshdesk-key";
import { filterItems, importable, summary } from "@/components/workspace/imports-rules";
import {
  normalizeConnection,
  normalizeDiscovery,
  normalizeFields,
  normalizeRuleReport,
} from "@/hooks/workspace/imports";
import type { Message, Ticket } from "@/lib/api/types";

const conn = (o: object = {}) => normalizeConnection({ id: "c", source: "zendesk", ...o });

describe("credentialLines", () => {
  const idle = { syncOn: false, running: false, failed: false };
  it("says when stored credentials and files go", () => {
    const l = credentialLines(
      conn({
        credentials_stored: true,
        credentials_until: "2026-12-30T00:00:00Z",
        files_until: "2026-12-20T00:00:00Z",
      }),
      idle,
    ).map((x) => x.text);
    expect(l[0]).toMatch(/^Credentials stored \(encrypted\)\. Deleted on/);
    expect(l[1]).toMatch(/^Uploaded files deleted on/);
  });
  it("says credentials are deleted", () => {
    expect(credentialLines(conn({ credentials_stored: false }), idle)[0]?.text).toBe(
      "Credentials deleted.",
    );
  });
  it("says it is kept while a run is going when there are no dates", () => {
    expect(credentialLines(conn(), { ...idle, running: true })[0]?.text).toBe(
      "Kept while the import runs.",
    );
  });
  it("tells how long a failed run can resume", () => {
    const l = credentialLines(
      conn({ credentials_stored: true, credentials_until: "2026-12-30T00:00:00Z" }),
      {
        ...idle,
        failed: true,
      },
    );
    expect(l.some((x) => x.text.startsWith("You can resume until"))).toBe(true);
  });
  it("warns once sync_warn_at has passed", () => {
    const c = conn({
      credentials_stored: true,
      credentials_until: "2026-12-30T00:00:00Z",
      sync_warn_at: "2026-12-20T00:00:00Z",
    });
    const sync = { ...idle, syncOn: true };
    expect(credentialLines(c, sync, new Date("2026-12-10"))[0]?.warn).toBe(false);
    expect(credentialLines(c, sync, new Date("2026-12-21"))[0]?.warn).toBe(true);
  });
});

describe("field plan", () => {
  const fields = normalizeFields([
    { ref: "a", label: "A", entity: "ticket", status: "exact", allowed: ["keep", "text", "skip"] },
    { ref: "b", label: "B", entity: "contact", status: "needs_choice", allowed: ["text", "skip"] },
    { ref: "c", label: "C", entity: "company", status: "builtin", allowed: [] },
  ]);
  it("counts open decisions and presets exact fields to keep", () => {
    expect(openDecisions(fields, {})).toBe(1);
    expect(planWithDefaults(fields, {})).toEqual({ a: "keep" });
    expect(planWithDefaults(fields, { b: "skip" })).toEqual({ a: "keep", b: "skip" });
    expect(openDecisions(fields, { b: "skip" })).toBe(0);
  });
  it("gives no default to a field that needs a choice and reports each change", async () => {
    const onChange = vi.fn();
    render(<ImportFieldPlan fields={fields} answers={{}} onChange={onChange} />);
    expect(screen.getByText("1 to decide")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByLabelText("What to do with B"));
    await user.click(await screen.findByText("Skip"));
    expect(onChange).toHaveBeenCalledWith({ b: "skip" });
  });
});

describe("Freshdesk key", () => {
  it("shows the kind, admin warning, permission checklist and notes", () => {
    render(
      <FreshdeskKeyInfo
        c={conn({
          credential_kind: "agent",
          credential_admin: true,
          permissions: [
            { area: "tickets", readable: true },
            { area: "companies", readable: false },
          ],
          credential_notes: ["Note word for word"],
        })}
      />,
    );
    expect(screen.getByText(/person's key: not recommended/)).toBeInTheDocument();
    expect(screen.getByText(/administrator rights/)).toBeInTheDocument();
    expect(screen.getByText("Companies").parentElement).toHaveTextContent("refused");
    expect(screen.getByText("Note word for word")).toBeInTheDocument();
  });
});

describe("discovery statuses", () => {
  it("reads Freshdesk custom statuses without mistaking them for a status map", () => {
    const d = normalizeDiscovery({
      statuses: [{ code: "6", label: "Waiting on vendor" }],
      status_map: { open: "open" },
    });
    expect(d.statuses).toEqual([{ code: "6", label: "Waiting on vendor" }]);
    expect(d.status_map).toEqual([{ from: "open", to: "open" }]);
  });
});

describe("rules", () => {
  const report = normalizeRuleReport({
    preview: true,
    source_total: 5,
    totals: { would_create: 2 },
    items: [
      {
        kind: "hourly",
        source_id: "1",
        title: "A",
        outcome: "would_create",
        compatibility: "full",
        original: { x: 1 },
      },
      {
        kind: "trigger",
        source_id: "2",
        title: "B",
        outcome: "would_create",
        compatibility: "unsupported",
      },
      {
        kind: "ticket_update",
        source_id: "3",
        title: "C",
        outcome: "cannot_convert",
        compatibility: "review",
      },
    ],
  });
  it("says X of Y rules and reads the new kinds and original", () => {
    expect(summary(report)).toBe("3 of 5 rules");
    expect(report.items[0]).toMatchObject({
      kind: "hourly",
      compatibility: "full",
      original: { x: 1 },
    });
  });
  it("filters and only imports compatible would-create rules", () => {
    expect(
      filterItems(report.items, { kind: "trigger", outcome: "", compatibility: "" }),
    ).toHaveLength(1);
    expect(
      filterItems(report.items, { kind: "", outcome: "", compatibility: "review" }),
    ).toHaveLength(1);
    expect(report.items.filter(importable).map((i) => i.source_id)).toEqual(["1"]);
  });
});

describe("historical agents", () => {
  const msg = (o: Partial<Message>) =>
    ({ id: "m", kind: "agent", body: "", author_member_id: null, created_at: "", ...o }) as Message;
  it("marks a named reply with no member on an imported ticket", () => {
    expect(isHistoricalAuthor(msg({ author_name: "Gone" }), true)).toBe(true);
    expect(isHistoricalAuthor(msg({ author_name: "Gone" }), false)).toBe(false);
    expect(isHistoricalAuthor(msg({ author_name: "Gone", author_member_id: "x" }), true)).toBe(
      false,
    );
    expect(isHistoricalAuthor(msg({ author_name: "Cust", kind: "customer" }), true)).toBe(false);
  });
  it("shows the old assignee and rejected values on the ticket", () => {
    const rows = importedRows({
      fields: { source_assignee: "Gone Agent <gone@old.example>", source_rejected: "plan: gold" },
    } as unknown as Ticket);
    expect(rows.find((r) => r.key === "source_assignee")?.value).toContain("(historical)");
    expect(rows.find((r) => r.key === "source_rejected")?.label).toBe("Values not stored");
  });
});
