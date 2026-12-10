"use client";

import { AlertTriangle, CheckCircle2, MinusCircle, RefreshCw, XCircle } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { InfiniteScroll } from "@/components/ui/infinite-scroll";
import { Dialog } from "@/components/ui/overlay";
import { Badge, Button, Card, Skeleton, Textarea } from "@/components/ui/primitives";
import { label as sourceLabel } from "@/components/workspace/imports-sources";
import {
  useCutover,
  useImportChecks,
  useImportRun,
  usePreMigration,
  useRecheckImport,
  useSignOffImport,
} from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { CheckStatus, ReadinessStatus } from "@/lib/api/differentiator-types";
import type { ImportCheckProblem, ImportCheckState, ImportRun } from "@/lib/api/types";
import { cn, formatDateTime } from "@/lib/utils";

function Failure({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  // 409 closed connection, 404 unknown run, 422/503 the source refused or can't be reached.
  const retry = error instanceof ApiError && (error.status === 422 || error.status === 503);
  return (
    <div role="alert" className="space-y-3 rounded-lg bg-danger-soft p-4 text-sm text-danger">
      <p>
        {error instanceof ApiError ? error.message || error.userMessage : "We couldn't load this."}
      </p>
      {retry && onRetry && (
        <Button size="sm" variant="outline" onClick={onRetry}>
          <RefreshCw className="size-3.5" /> Retry
        </Button>
      )}
    </div>
  );
}

/* ---------- Screen A: pre-migration report ---------- */

const GROUPS: { status: ReadinessStatus; title: string; tone: "success" | "warning" | "danger" }[] =
  [
    { status: "imports", title: "Will import", tone: "success" },
    { status: "needs_setup", title: "Set up in CeDesk first", tone: "warning" },
    { status: "cannot_move", title: "Can't move", tone: "danger" },
  ];

/** What would and would not come over from the source. Read only: nothing is saved. */
export function PreMigrationDialog({
  connectionId,
  onClose,
}: {
  connectionId: string;
  onClose: () => void;
}) {
  const q = usePreMigration(connectionId);
  return (
    <Dialog
      open
      onClose={onClose}
      title={q.data ? `${sourceLabel(q.data.source)}: check before import` : "Check before import"}
      description="What will come over, what needs setting up first, and what can't be moved. Nothing is imported or saved."
      className="sm:max-w-2xl"
    >
      {q.isPending ? (
        <div className="space-y-3">
          <Skeleton className="h-16" />
          <Skeleton className="h-40" />
        </div>
      ) : q.isError ? (
        <Failure error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className="space-y-5">
          <ul className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-3" aria-label="Totals">
            {GROUPS.map((g) => (
              <li key={g.status}>
                <Card className="p-3 text-center">
                  <p className="text-2xl font-semibold tabular-nums">
                    {q.data.totals[g.status] ?? 0}
                  </p>
                  <p className="text-xs text-muted-foreground">{g.title}</p>
                </Card>
              </li>
            ))}
          </ul>

          {q.data.warnings.length > 0 && (
            <ul
              role="note"
              className="space-y-1 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning"
            >
              {q.data.warnings.map((w) => (
                <li key={w} className="flex gap-2">
                  <AlertTriangle className="mt-0.5 size-3.5 flex-none" aria-hidden />
                  {w}
                </li>
              ))}
            </ul>
          )}

          {GROUPS.map((g) => {
            const items = q.data.items.filter((i) => i.status === g.status);
            if (items.length === 0) return null;
            return (
              <section key={g.status} aria-label={g.title}>
                <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold">
                  {g.title} <Badge tone={g.tone}>{items.length}</Badge>
                </h3>
                <Card className="divide-y divide-border">
                  {items.map((i) => (
                    <div key={i.key} className="flex items-start gap-3 px-4 py-3">
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium">{i.name}</p>
                        {i.note && <p className="mt-0.5 text-xs text-muted-foreground">{i.note}</p>}
                      </div>
                      {i.count != null && (
                        <span className="text-sm font-semibold tabular-nums">
                          {i.count.toLocaleString()}
                        </span>
                      )}
                    </div>
                  ))}
                </Card>
              </section>
            );
          })}
        </div>
      )}
      <div className="mt-5 flex justify-end">
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
    </Dialog>
  );
}

/* ---------- Screen B: go-live checklist ---------- */

const CHECK_LABEL: Record<string, string> = {
  import_finished: "Import finished",
  counts_match: "Counts match",
  no_open_failures: "No open failures",
  sync_fresh: "Sync is fresh",
  agents_matched: "Agents matched",
  teams_set: "Teams set",
  email_ready: "Email ready",
  signed_off: "Signed off",
};
const ORDER = Object.keys(CHECK_LABEL);
const labelOf = (key: string) =>
  CHECK_LABEL[key] ?? key.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

const ICON: Record<CheckStatus, { Icon: typeof CheckCircle2; cls: string; text: string }> = {
  ok: { Icon: CheckCircle2, cls: "text-success", text: "OK" },
  warning: { Icon: AlertTriangle, cls: "text-warning", text: "Warning" },
  problem: { Icon: XCircle, cls: "text-danger", text: "Problem" },
  skipped: { Icon: MinusCircle, cls: "text-subtle-foreground", text: "Skipped" },
};

const problemValue = (value: unknown) =>
  Array.isArray(value)
    ? value.join(", ")
    : value && typeof value === "object"
      ? JSON.stringify(value)
      : String(value ?? "–");

function Problem({ problem }: { problem: ImportCheckProblem }) {
  const kind = problem.kind.charAt(0).toUpperCase() + problem.kind.slice(1);
  return (
    <p className="text-xs text-muted-foreground">
      {`${kind}: source ${problemValue(problem.expected)} · saved ${problemValue(problem.saved)}${problem.note ? ` · ${problem.note}` : ""}`}
    </p>
  );
}

export function RecordChecks({ run }: { run: ImportRun }) {
  const [state, setState] = useState<ImportCheckState>("open");
  const q = useImportChecks(run.id, state);
  const recheck = useRecheckImport(run.id);
  const rows = q.data?.pages.flatMap((p) => p.checks) ?? [];
  return (
    <section aria-label="Record checks" className="space-y-3 rounded-xl border border-border p-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold">Record checks</h3>
          <p className="text-xs text-muted-foreground">
            {run.open_checks.toLocaleString()} tickets need a look
          </p>
        </div>
        <div className="flex gap-1" aria-label="Check state">
          {(["open", "accepted"] as const).map((value) => (
            <Button
              key={value}
              size="sm"
              variant={state === value ? "secondary" : "ghost"}
              onClick={() => setState(value)}
            >
              <span className="capitalize">{value}</span>
            </Button>
          ))}
        </div>
      </div>
      {q.isPending ? (
        <Skeleton className="h-20" />
      ) : q.isError ? (
        <Failure error={q.error} onRetry={() => void q.refetch()} />
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">No {state} checks.</p>
      ) : (
        <ul className="divide-y divide-border">
          {rows.map((check) => (
            <li key={check.id} className="space-y-1 py-3 first:pt-0 last:pb-0">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <Link
                  className="font-medium text-primary-ink hover:underline"
                  href={`/tickets/${check.ticket_id}`}
                >
                  T-{check.ticket_number}
                </Link>
                <span className="min-w-0 truncate">{check.ticket_subject}</span>
                {check.problems.some((p) => p.changed_since_import) && (
                  <Badge tone="neutral">Changed in CeDesk since import</Badge>
                )}
              </div>
              {check.problems.map((problem, index) => (
                <Problem key={`${problem.kind}-${index}`} problem={problem} />
              ))}
            </li>
          ))}
        </ul>
      )}
      <InfiniteScroll query={q} shown={rows.length} noun="tickets" />
      <Button
        size="sm"
        variant="outline"
        loading={recheck.isPending}
        onClick={() => recheck.mutate()}
      >
        <RefreshCw className="size-3.5" /> Recheck
      </Button>
      {recheck.data && (
        <p role="status" className="text-xs text-muted-foreground">
          Checked {recheck.data.checked} tickets: {recheck.data.with_problems} with problems
        </p>
      )}
    </section>
  );
}

export function SignOffPanel({ run }: { run: ImportRun }) {
  const signOff = useSignOffImport(run.id);
  const [note, setNote] = useState("");
  const [accept, setAccept] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const exceptions = run.open_checks + (run.report?.open_failures ?? 0);
  if (run.signed_off_at) {
    return (
      <section aria-label="Sign-off" className="space-y-1 rounded-xl bg-success-soft p-4 text-sm">
        <p className="font-medium">
          Verified by {run.signed_off_by ?? "Unknown"} on {formatDateTime(run.signed_off_at)}
        </p>
        {run.sign_off_note && <p className="text-muted-foreground">{run.sign_off_note}</p>}
        {!!run.accepted_exceptions && run.accepted_exceptions > 0 && (
          <p className="text-muted-foreground">{run.accepted_exceptions} exceptions accepted</p>
        )}
      </section>
    );
  }
  return (
    <section aria-label="Sign-off" className="space-y-3 rounded-xl border border-border p-4">
      <h3 className="text-sm font-semibold">Sign off</h3>
      <Textarea
        aria-label="Sign-off note"
        maxLength={2000}
        placeholder="Note"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
      {exceptions > 0 && (
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
          Accept {exceptions} open exceptions
        </label>
      )}
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
      <Button
        size="sm"
        loading={signOff.isPending}
        onClick={() => {
          setError(null);
          signOff.mutate(
            {
              ...(note.trim() ? { note: note.trim() } : {}),
              ...(accept ? { accept_exceptions: true } : {}),
            },
            {
              onError: (e) =>
                setError(e instanceof ApiError ? e.message || e.userMessage : "Couldn't sign off."),
            },
          );
        }}
      >
        Sign off
      </Button>
    </section>
  );
}

/** Is this import safe to go live with? */
export function CutoverDialog({ runId, onClose }: { runId: string; onClose: () => void }) {
  const q = useCutover(runId);
  const run = useImportRun(runId);
  const checks = q.data
    ? [...q.data.checks].sort((a, b) => ORDER.indexOf(a.key) - ORDER.indexOf(b.key))
    : [];
  return (
    <Dialog
      open
      onClose={onClose}
      title="Go-live checklist"
      description={
        q.data
          ? `${sourceLabel(q.data.source)} import`
          : "Is this import ready for your team to switch over?"
      }
      className="sm:max-w-2xl"
    >
      {q.isPending ? (
        <Skeleton className="h-64" />
      ) : q.isError ? (
        <Failure error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className="space-y-4">
          <p
            role="status"
            className={cn(
              "inline-flex items-center gap-2 rounded-full px-3 py-1 text-sm font-semibold",
              q.data.ready ? "bg-success-soft text-success" : "bg-warning-soft text-warning",
            )}
          >
            {q.data.ready ? (
              <>
                <CheckCircle2 className="size-4" aria-hidden /> Ready to go live
              </>
            ) : (
              <>
                <AlertTriangle className="size-4" aria-hidden /> Not ready yet
              </>
            )}
          </p>
          <ul className="divide-y divide-border rounded-xl border border-border">
            {checks.map((c) => {
              const { Icon, cls, text } = ICON[c.status] ?? ICON.skipped;
              return (
                <li key={c.key} className="flex items-start gap-3 px-4 py-3">
                  <Icon className={cn("mt-0.5 size-4 flex-none", cls)} aria-hidden />
                  <span className="sr-only">{text}:</span>
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{labelOf(c.key)}</p>
                    {c.detail && <p className="mt-0.5 text-xs text-muted-foreground">{c.detail}</p>}
                  </div>
                </li>
              );
            })}
          </ul>
          {run.data && <RecordChecks run={run.data} />}
          {run.data && <SignOffPanel run={run.data} />}
        </div>
      )}
      <div className="mt-5 flex justify-end gap-2">
        {q.data && (
          <Button variant="outline" loading={q.isFetching} onClick={() => void q.refetch()}>
            <RefreshCw className="size-4" /> Check again
          </Button>
        )}
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
    </Dialog>
  );
}
