import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { IntercomExportReport } from "@/components/workspace/imports-intercom-export";
import { mergeWorkflowFiles } from "@/components/workspace/imports-rules";
import { normalizeRuleReport } from "@/hooks/workspace/imports";
import { normalizeUpload } from "@/lib/import-upload";

describe("mergeWorkflowFiles", () => {
  it("joins single workflows and lists into one list", () => {
    expect(mergeWorkflowFiles([{ id: 1 }, [{ id: 2 }, { id: 3 }]])).toEqual([
      { id: 1 },
      { id: 2 },
      { id: 3 },
    ]);
  });
  it("keeps teams from a {workflows, teams} file", () => {
    expect(
      mergeWorkflowFiles([{ workflows: [{ id: 1 }], teams: [{ id: "t" }] }, { id: 2 }]),
    ).toEqual({
      workflows: [{ id: 1 }, { id: 2 }],
      teams: [{ id: "t" }],
    });
  });
});

describe("normalizeRuleReport", () => {
  it("accepts Intercom workflow items", () => {
    const r = normalizeRuleReport({
      preview: true,
      items: [{ kind: "workflow", source_id: "9", title: "Welcome", outcome: "would_create" }],
    });
    expect(r.items[0]?.kind).toBe("workflow");
  });
});

describe("IntercomExportReport", () => {
  const upload = normalizeUpload({
    id: "u",
    state: "complete",
    warnings: ["No ratings found."],
    counts: { contacts: 3 },
    report: {
      account: "abc123",
      account_from: "declared",
      conversations: 1204,
      ticket_objects: 38,
      notes_found: false,
      incomplete_count: 2,
      incomplete: ["c1", "c2"],
      attachments: 312,
      attachment_files: 310,
      attachments_missing: 2,
      contact_roles: { user: 900, lead: 120 },
      provided: { conversations: true, admins: false, macros: false },
    },
  });
  it("shows workspace, counts, checklist and warnings", () => {
    render(<IntercomExportReport report={upload.report!} warnings={upload.warnings} />);
    expect(screen.getByText("abc123")).toBeTruthy();
    expect(screen.getByText(/as you entered it/)).toBeTruthy();
    expect(screen.getByText("1,204")).toBeTruthy();
    expect(screen.getByText("Users")).toBeTruthy();
    expect(screen.getByText("Teammates")).toBeTruthy();
    expect(screen.getByText(/No internal notes were found/)).toBeTruthy();
    expect(screen.getByText(/2 conversations are incomplete/)).toBeTruthy();
    expect(screen.getByText("No ratings found.")).toBeTruthy();
  });
});
