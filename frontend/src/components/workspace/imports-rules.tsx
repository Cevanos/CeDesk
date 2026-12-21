"use client";

import { ChevronDown, FileJson, ListChecks } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";

import { Badge, Button, Card, Select } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useImportRules, type RuleSource } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type {
  RuleCompatibility,
  RuleImportItem,
  RuleImportReport,
  RuleKind,
  RuleOutcome,
} from "@/lib/api/zendesk-rules-types";

export const RULE_FILE_MAX_BYTES = 5 * 1024 * 1024;

/**
 * Intercom workflow exports come one per file. Merge them into the one list body the server
 * takes. A `{workflows, teams}` file contributes its workflows, and its teams are kept.
 */
export function mergeWorkflowFiles(parsed: unknown[]): unknown {
  const workflows: unknown[] = [];
  let teams: unknown;
  for (const p of parsed) {
    if (Array.isArray(p)) workflows.push(...p);
    else if (p && typeof p === "object" && "workflows" in p) {
      const o = p as { workflows?: unknown; teams?: unknown };
      if (Array.isArray(o.workflows)) workflows.push(...o.workflows);
      if (o.teams !== undefined) teams = o.teams;
    } else workflows.push(p);
  }
  return teams === undefined ? workflows : { workflows, teams };
}

export const KIND_LABEL: Record<RuleKind, string> = {
  trigger: "Zendesk trigger",
  automation: "Zendesk automation",
  sla_policy: "Zendesk SLA policy",
  ticket_creation: "Freshdesk: ticket creation",
  hourly: "Freshdesk: hourly",
  ticket_update: "Freshdesk: ticket update",
  workflow: "Intercom workflow",
};

export const OUTCOME_LABEL: Record<RuleOutcome, string> = {
  would_create: "Would be saved as a draft",
  draft_created: "Saved as a draft",
  already_exists: "Already there",
  cannot_convert: "Can't be converted",
  no_room: "No room in the Sandbox",
  report_only: "Described only",
};

const COMPAT: Record<RuleCompatibility, { label: string; tone: "success" | "warning" | "danger" }> =
  {
    full: { label: "Fully compatible", tone: "success" },
    review: { label: "Needs review", tone: "warning" },
    unsupported: { label: "Unsupported", tone: "danger" },
  };

/** The rules worth saving: they would become drafts and need no extra care. */
export const importable = (i: RuleImportItem) =>
  i.outcome === "would_create" && i.compatibility !== "unsupported";

/** "X of Y rules": the part the report covers out of everything read from the source. */
export function summary(report: RuleImportReport): string {
  const listed = report.items.length;
  return report.source_total != null
    ? `${listed} of ${report.source_total} rules`
    : `${listed} rules`;
}

export function filterItems(
  items: RuleImportItem[],
  f: { kind: string; outcome: string; compatibility: string },
) {
  return items.filter(
    (i) =>
      (!f.kind || i.kind === f.kind) &&
      (!f.outcome || i.outcome === f.outcome) &&
      (!f.compatibility || i.compatibility === f.compatibility),
  );
}

/**
 * Optional "Rules & automations" step: read the source's rules and save them as disabled
 * Sandbox drafts. There is no way to switch a rule on here: only the Sandbox does that.
 */
export function ImportRules({
  connectionId,
  sourceLabel,
  allowFile = false,
  fileSource = "zendesk",
}: {
  connectionId: string | null;
  sourceLabel: string;
  /** Zendesk: rules can also come from a JSON file. */
  allowFile?: boolean;
  /** Which rules file the server reads. Intercom has no rules endpoint: it is file-only. */
  fileSource?: "zendesk" | "intercom";
}) {
  const [fileJson, setFileJson] = useState<string | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const source: RuleSource =
    fileJson !== null ? { fileJson, fileSource } : { connectionId: connectionId ?? "" };
  const run = useImportRules(source);
  const report = run.data;

  const go = (preview: boolean) => {
    setError(null);
    run.mutate(preview, {
      onError: (e) =>
        setError(
          e instanceof ApiError
            ? e.status === 413
              ? "That file is too large (5 MB at most)."
              : e.userMessage
            : `Couldn’t read the rules from ${sourceLabel}.`,
        ),
    });
  };

  const pickFiles = async (files: File[]) => {
    run.reset();
    setError(null);
    if (files.length === 0) return (setFileJson(null), setFileName(null));
    if (files.reduce((a, f) => a + f.size, 0) > RULE_FILE_MAX_BYTES)
      return setError("That is too large (5 MB at most).");
    const parsed: unknown[] = [];
    for (const f of files) {
      try {
        parsed.push(JSON.parse(await f.text()));
      } catch {
        return setError(`${f.name} isn't a JSON file.`);
      }
    }
    setFileJson(JSON.stringify(fileSource === "intercom" ? mergeWorkflowFiles(parsed) : parsed[0]));
    setFileName(files.map((f) => f.name).join(", "));
  };

  const canRead = fileJson !== null || !!connectionId;

  return (
    <Card className="space-y-4 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-xl">
          <h4 className="text-sm font-semibold">Rules &amp; automations (optional)</h4>
          <p className="mt-1 text-sm text-muted-foreground">
            Turn {sourceLabel} {fileSource === "intercom" ? "workflows" : "rules"} into Sandbox
            drafts. This is separate from the import. Every rule is saved{" "}
            <strong>switched off</strong>; only the Sandbox can switch it on.
          </p>
        </div>
        {!report && (
          <Button
            variant="outline"
            disabled={!canRead}
            loading={run.isPending}
            onClick={() => go(true)}
          >
            <ListChecks className="size-4" aria-hidden /> Read the rules
          </Button>
        )}
      </div>

      {allowFile && (
        <div className="space-y-1">
          <p className="flex items-center gap-2 text-xs text-muted-foreground">
            <FileJson className="size-4" aria-hidden />{" "}
            {fileSource === "intercom"
              ? "Upload Intercom workflow exports (JSON, one workflow per file or a list, 5 MB at most). Export each with GET /export/workflows/{id}."
              : "Or use a Zendesk rules file (JSON, 5 MB at most, 2,000 rules)"}
          </p>
          <input
            ref={input}
            type="file"
            multiple={fileSource === "intercom"}
            accept=".json,application/json"
            aria-label={
              fileSource === "intercom" ? "Intercom workflow files" : "Zendesk rules file"
            }
            className="block w-full text-sm file:mr-3 file:rounded-lg file:border file:border-border file:bg-surface-2 file:px-3 file:py-1.5 file:text-sm file:font-medium"
            onChange={(e) => void pickFiles(Array.from(e.target.files ?? []))}
          />
          {fileName && (
            <p className="text-xs text-muted-foreground">
              The file isn&apos;t stored: it is sent again when you save.
            </p>
          )}
        </div>
      )}

      <FormError message={error ?? undefined} />
      {report && (
        <RulesReport
          report={report}
          busy={run.isPending}
          onSave={() => go(false)}
          onRefresh={() => go(true)}
        />
      )}
    </Card>
  );
}

function RulesReport({
  report,
  busy,
  onSave,
  onRefresh,
}: {
  report: RuleImportReport;
  busy: boolean;
  onSave: () => void;
  onRefresh: () => void;
}) {
  const saved = !report.preview;
  const [f, setF] = useState({ kind: "", outcome: "", compatibility: "" });
  const kinds = [...new Set(report.items.map((i) => i.kind))];
  const shown = filterItems(report.items, f);
  const ready = report.items.filter(importable).length;

  return (
    <div className="space-y-4" aria-live="polite">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-surface-2 p-3">
        <div>
          <p className="text-sm font-medium">
            {saved ? "Drafts saved." : "Preview: nothing has been saved."}
          </p>
          <p className="text-xs text-muted-foreground">{summary(report)}</p>
        </div>
        {saved ? (
          <Button size="sm" variant="outline" loading={busy} onClick={onRefresh}>
            Check again
          </Button>
        ) : (
          <Button size="sm" disabled={ready === 0} loading={busy} onClick={onSave}>
            Import all compatible as drafts{ready ? ` (${ready})` : ""}
          </Button>
        )}
      </div>

      {saved && (
        <div className="rounded-lg border border-primary/25 bg-primary-soft p-3 text-sm text-primary-ink">
          Drafts are saved <strong>switched off</strong>.{" "}
          <Link href="/settings/sandbox" className="font-semibold underline">
            Open Sandbox
          </Link>{" "}
          to review, test and publish them.
        </div>
      )}
      {report.sla_note && (
        <p role="note" className="rounded-lg bg-surface-2 p-3 text-sm text-muted-foreground">
          {report.sla_note}
        </p>
      )}

      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {(Object.keys(OUTCOME_LABEL) as RuleOutcome[]).map((o) => (
          <div key={o} className="rounded-lg bg-surface-2 p-3">
            <dt className="text-xs text-muted-foreground">{OUTCOME_LABEL[o]}</dt>
            <dd className="text-lg font-semibold tabular-nums">{report.totals[o]}</dd>
          </div>
        ))}
      </dl>

      <div className="flex flex-wrap gap-2">
        <div className="w-48">
          <Select
            aria-label="Filter by type"
            value={f.kind}
            options={[
              { value: "", label: "All types" },
              ...kinds.map((k) => ({ value: k, label: KIND_LABEL[k] })),
            ]}
            onChange={(e) => setF({ ...f, kind: e.target.value })}
          />
        </div>
        <div className="w-48">
          <Select
            aria-label="Filter by result"
            value={f.outcome}
            options={[
              { value: "", label: "Any result" },
              ...(Object.keys(OUTCOME_LABEL) as RuleOutcome[]).map((o) => ({
                value: o,
                label: OUTCOME_LABEL[o],
              })),
            ]}
            onChange={(e) => setF({ ...f, outcome: e.target.value })}
          />
        </div>
        <div className="w-48">
          <Select
            aria-label="Filter by compatibility"
            value={f.compatibility}
            options={[
              { value: "", label: "Any compatibility" },
              ...(Object.keys(COMPAT) as RuleCompatibility[]).map((c) => ({
                value: c,
                label: COMPAT[c].label,
              })),
            ]}
            onChange={(e) => setF({ ...f, compatibility: e.target.value })}
          />
        </div>
      </div>

      {shown.length === 0 ? (
        <p className="text-sm text-muted-foreground">No rules match these filters.</p>
      ) : (
        <ul className="divide-y divide-border rounded-lg border border-border">
          {shown.map((i) => (
            <RuleRow key={`${i.kind}-${i.source_id}`} item={i} />
          ))}
        </ul>
      )}
    </div>
  );
}

function RuleRow({ item }: { item: RuleImportItem }) {
  const c = item.compatibility ? COMPAT[item.compatibility] : null;
  return (
    <li>
      <details className="group">
        <summary className="flex cursor-pointer list-none flex-wrap items-center gap-2 px-3 py-2 [&::-webkit-details-marker]:hidden">
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium">{item.title}</span>
            <span className="block truncate text-xs text-muted-foreground">
              {OUTCOME_LABEL[item.outcome]}
              {item.name && item.name !== item.title ? ` as “${item.name}”` : ""}
            </span>
          </span>
          <Badge>{KIND_LABEL[item.kind] ?? item.kind}</Badge>
          {c && <Badge tone={c.tone}>{c.label}</Badge>}
          {!item.active && <Badge tone="warning">inactive in the source</Badge>}
          <ChevronDown
            className="size-4 flex-none text-muted-foreground transition-transform group-open:rotate-180"
            aria-hidden
          />
        </summary>
        <div className="grid gap-3 px-3 pb-3 text-xs sm:grid-cols-2">
          <div className="space-y-2">
            <List title="Why" items={item.reasons} />
            <List title="Read before switching it on" items={item.notes} />
            <List
              title={item.kind === "sla_policy" ? "Suggested values" : "What it does"}
              items={item.lines}
            />
            {item.hint && <p className="text-muted-foreground">{item.hint}</p>}
          </div>
          {item.original != null && (
            <div>
              <p className="font-medium text-foreground-2">Original rule</p>
              <pre className="mt-0.5 max-h-60 overflow-auto rounded-lg bg-surface-2 p-2 text-[11px] whitespace-pre-wrap">
                {JSON.stringify(item.original, null, 2)}
              </pre>
            </div>
          )}
        </div>
      </details>
    </li>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <p className="font-medium text-foreground-2">{title}</p>
      <ul className="mt-0.5 list-disc space-y-0.5 pl-5 text-muted-foreground">
        {items.map((t, n) => (
          <li key={n}>{t}</li>
        ))}
      </ul>
    </div>
  );
}
