"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Badge, Button, Card, Field, Input, Skeleton } from "@/components/ui/primitives";
import { useBulkUndo, useTriageAccuracy } from "@/hooks/ai/triage";
import { useMe } from "@/hooks/use-auth";
import { aiError } from "@/lib/ai";
import type { BulkUndoResult } from "@/lib/api/triage-types";
import { hasAction } from "@/lib/permissions";
import { CAPABILITY_LABEL, percent } from "@/lib/triage";

const DAY_MS = 86_400_000;

/** Who sees the accuracy table: Supervisors and Admins (`reports` or `manage_ai`). */
export function useCanSeeAccuracy(): boolean {
  const me = useMe().data;
  return hasAction(me, "reports", false) || hasAction(me, "manage_ai", me?.role === "admin");
}

/** Who may undo AI changes in bulk: `manage_ai` or `bulk_edit`. */
export function useCanBulkUndo(): boolean {
  const me = useMe().data;
  return hasAction(me, "manage_ai", me?.role === "admin") || hasAction(me, "bulk_edit", false);
}

const fieldLabel = (f: string) => CAPABILITY_LABEL[f as keyof typeof CAPABILITY_LABEL] ?? f;

export function TriageAccuracyCard() {
  const allowed = useCanSeeAccuracy();
  const [days, setDays] = useState(30);
  const q = useTriageAccuracy(days, allowed);
  if (!allowed) return null;
  const rows = q.data?.fields ?? [];
  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold">Accuracy</h3>
          <p className="text-xs text-muted-foreground">
            How often agents agreed with the AI
            {q.data ? ` (${q.data.runs_applied} runs used in the last ${q.data.days} days)` : ""}.
          </p>
        </div>
        <div role="group" aria-label="Accuracy period" className="flex gap-1">
          {[7, 30, 90].map((d) => (
            <Button
              key={d}
              size="sm"
              variant={days === d ? "secondary" : "ghost"}
              aria-pressed={days === d}
              onClick={() => setDays(d)}
            >
              {d} days
            </Button>
          ))}
        </div>
      </div>
      {q.isPending ? (
        <Skeleton className="h-24" />
      ) : q.isError ? (
        <p role="alert" className="text-sm text-danger">
          {aiError(q.error)}
        </p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No feedback yet. Agents&apos; ✓ / ✗ / ✎ on the AI card show up here.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th className="py-1.5 pr-3 font-medium">Field</th>
                <th className="px-3 py-1.5 text-right font-medium">Accepted</th>
                <th className="px-3 py-1.5 text-right font-medium">Rejected</th>
                <th className="px-3 py-1.5 text-right font-medium">Corrected</th>
                <th className="px-3 py-1.5 text-right font-medium">Changed soon after</th>
                <th className="py-1.5 pl-3 text-right font-medium">Accuracy</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border tabular-nums">
              {rows.map((r) => (
                <tr key={r.field}>
                  <td className="py-1.5 pr-3 font-medium">{fieldLabel(r.field)}</td>
                  <td className="px-3 py-1.5 text-right">{r.accepted}</td>
                  <td className="px-3 py-1.5 text-right">{r.rejected}</td>
                  <td className="px-3 py-1.5 text-right">{r.corrected}</td>
                  <td className="px-3 py-1.5 text-right">{r.edited_after}</td>
                  <td className="py-1.5 pl-3 text-right font-semibold">
                    {r.accuracy == null ? "–" : percent(r.accuracy)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

/** `datetime-local` value for a date. */
const local = (d: Date) => {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};

/** The message for a window that the server would refuse, or null. */
export function windowProblem(since: string, until: string): string | null {
  const a = new Date(since).getTime();
  const b = new Date(until).getTime();
  if (!Number.isFinite(a) || !Number.isFinite(b)) return "Pick a start and an end.";
  if (b <= a) return "The end must be after the start.";
  if (b - a > 7 * DAY_MS) return "The window is at most 7 days.";
  return null;
}

export function TriageBulkUndoCard() {
  const allowed = useCanBulkUndo();
  const undo = useBulkUndo();
  const [until, setUntil] = useState(() => local(new Date()));
  const [since, setSince] = useState(() => local(new Date(Date.now() - DAY_MS)));
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<BulkUndoResult | null>(null);
  if (!allowed) return null;

  const body = () => ({
    since: new Date(since).toISOString(),
    until: new Date(until).toISOString(),
    kinds: [],
    team_id: null,
  });

  const preview = () => {
    const p = windowProblem(since, until);
    if (p) return setErr(p);
    setErr(null);
    undo.mutate(body(), {
      onSuccess: setResult,
      onError: (e) => setErr(aiError(e)),
    });
  };
  const confirm = () => {
    undo.mutate(
      { ...body(), confirm: true },
      {
        onSuccess: (r) => {
          setResult(r);
          toast.success(`Undid ${r.undone.length}`);
        },
        onError: (e) => setErr(aiError(e)),
      },
    );
  };

  const found = result?.found ?? [];
  const done = result?.confirmed === true;

  return (
    <Card className="p-5">
      <h3 className="text-sm font-semibold">Undo AI changes in bulk</h3>
      <p className="mb-3 text-xs text-muted-foreground">
        Pick a time window of at most 7 days, check what was found, then confirm.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="From" htmlFor="bulk-since">
          <Input
            id="bulk-since"
            type="datetime-local"
            value={since}
            onChange={(e) => {
              setSince(e.target.value);
              setResult(null);
            }}
          />
        </Field>
        <Field label="Until" htmlFor="bulk-until">
          <Input
            id="bulk-until"
            type="datetime-local"
            value={until}
            onChange={(e) => {
              setUntil(e.target.value);
              setResult(null);
            }}
          />
        </Field>
      </div>
      {err && (
        <p role="alert" className="mt-2 text-sm text-danger">
          {err}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button variant="outline" onClick={preview} loading={undo.isPending && !done}>
          Preview
        </Button>
        {result && !done && found.length > 0 && (
          <Button variant="danger" loading={undo.isPending} onClick={confirm}>
            Undo {found.length} AI change{found.length === 1 ? "" : "s"}?
          </Button>
        )}
      </div>

      {result && !done && (
        <div className="mt-3" role="status">
          <p className="text-sm font-medium">
            {found.length === 0
              ? "No changes found in this window."
              : `${found.length} change${found.length === 1 ? "" : "s"} found`}
          </p>
          <ul className="mt-1 max-h-48 divide-y divide-border overflow-y-auto text-sm">
            {found.map((f) => (
              <li key={f.action_id} className="flex gap-2 py-1">
                <span className="font-medium">#{f.number ?? f.ticket_id}</span>
                <Badge>{f.kind}</Badge>
              </li>
            ))}
          </ul>
        </div>
      )}

      {result && done && (
        <div className="mt-3 space-y-1" role="status">
          <p className="text-sm font-medium">
            Undid {result.undone.length}. Skipped {result.skipped.length}.
          </p>
          {result.skipped.length > 0 && (
            <ul className="divide-y divide-border text-sm">
              {result.skipped.map((s) => {
                const f = found.find((x) => x.action_id === s.action_id);
                return (
                  <li key={s.action_id} className="flex flex-wrap gap-2 py-1">
                    <span className="font-medium">#{f?.number ?? s.action_id}</span>
                    <span className="text-muted-foreground">{s.reason}</span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}
