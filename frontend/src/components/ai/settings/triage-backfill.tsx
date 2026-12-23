"use client";

import { useState } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button, Card, Field, Input } from "@/components/ui/primitives";
import { useCanManageAi } from "@/hooks/ai/feature";
import {
  useBackfillEstimate,
  useBackfills,
  useResumeBackfill,
  useStartBackfill,
  useStopBackfill,
} from "@/hooks/ai/triage";
import { aiError, triageRunError } from "@/lib/ai";
import { ApiError } from "@/lib/api/client";
import type { Backfill, BackfillEstimate, TriageEngine, TriageMode } from "@/lib/api/triage-types";

const DAY_MS = 86_400_000;
export const BACKFILL_MAX_DAYS = 365;
export const BACKFILL_MAX_TICKETS = 50_000;

const ymd = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

/** The message for a range the server would refuse, or null. `end` is not included. */
export function rangeProblem(start: string, end: string, now = Date.now()): string | null {
  const a = new Date(`${start}T00:00:00`).getTime();
  const b = new Date(`${end}T00:00:00`).getTime();
  if (!Number.isFinite(a) || !Number.isFinite(b)) return "Pick a start and an end date.";
  if (b <= a) return "The end must be after the start.";
  if (b - a > BACKFILL_MAX_DAYS * DAY_MS) return `The range is at most ${BACKFILL_MAX_DAYS} days.`;
  if (b > now) return "The end can't be in the future.";
  return null;
}

/** ISO date-time with a time zone, from a local date. */
const iso = (day: string) => new Date(`${day}T00:00:00`).toISOString();

const n = (v: number) => v.toLocaleString("en-US");

/**
 * "1,240 tickets · about 310 credits · about 3.4 hours". Always an estimate.
 * Own key: "1,000 tickets · about 1,500,000 tokens (≈1,500 a ticket) · about 3 days".
 */
export function estimateText(e: BackfillEstimate): string {
  const parts = [`${n(e.tickets)} ticket${e.tickets === 1 ? "" : "s"}`];
  if (e.engine === "own_key") {
    if (e.tokens == null) {
      parts.push("No estimate yet: let AI Triage run on a few new tickets first");
    } else {
      const per =
        typeof e.tokens_per_ticket === "number"
          ? ` (≈${n(Math.round(e.tokens_per_ticket))} a ticket)`
          : "";
      parts.push(`about ${n(Math.round(e.tokens))} tokens${per}`);
    }
    if (typeof e.days === "number") {
      parts.push(`about ${n(e.days)} day${e.days === 1 ? "" : "s"} at your daily limit`);
    }
    return parts.join(" · ");
  }
  parts.push(
    e.credits == null ? "Cost not known yet" : `about ${n(Math.round(e.credits))} credits`,
  );
  if (typeof e.hours === "number") parts.push(`about ${Math.round(e.hours * 10) / 10} hours`);
  return parts.join(" · ");
}

const STATE_LABEL: Record<string, string> = {
  running: "Running",
  stopped: "Stopped",
  done: "Done",
  failed: "Failed",
};

function BackfillRow({ b, canEdit }: { b: Backfill; canEdit: boolean }) {
  const stop = useStopBackfill();
  const resume = useResumeBackfill();
  const pct = b.total > 0 ? Math.min(100, Math.round((b.runs / b.total) * 100)) : 0;
  const fail = (e: unknown) => toast.error(aiError(e));
  return (
    <li className="py-2.5">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">
          {new Date(b.start).toLocaleDateString()} to {new Date(b.end).toLocaleDateString()}
        </span>
        <Badge tone={b.state === "running" ? "info" : b.state === "done" ? "success" : "neutral"}>
          {STATE_LABEL[b.state] ?? b.state}
        </Badge>
        {b.include_imported && <Badge>Imported included</Badge>}
        <span className="ml-auto flex gap-1.5">
          {canEdit && b.state === "running" && (
            <Button
              size="sm"
              variant="outline"
              loading={stop.isPending}
              onClick={() => stop.mutate(b.id, { onError: fail })}
            >
              Stop
            </Button>
          )}
          {canEdit && b.state === "stopped" && (
            <Button
              size="sm"
              variant="outline"
              loading={resume.isPending}
              onClick={() => resume.mutate(b.id, { onError: fail })}
            >
              Resume
            </Button>
          )}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label="Backfill progress"
        aria-valuemin={0}
        aria-valuemax={b.total}
        aria-valuenow={b.runs}
        className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface-2"
      >
        <div className="h-full bg-primary" style={{ width: `${pct}%` }} />
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        {n(b.runs)} of {n(b.total)} triaged ({pct}%)
        {b.engine === "own_key" && typeof b.estimate_tokens === "number"
          ? ` · about ${n(Math.round(b.estimate_tokens))} tokens`
          : ""}
      </p>
    </li>
  );
}

/**
 * Backfill: triage old tickets in the background. Range → estimate → confirm → progress.
 * Admins with Manage AI only. Results are stored only: nothing on the tickets changes.
 */
export function TriageBackfillCard({
  mode,
  aiState,
  engine,
}: {
  mode: TriageMode;
  aiState: string;
  engine?: TriageEngine;
}) {
  const manage = useCanManageAi();
  const list = useBackfills(manage && aiState === "ok");
  const estimate = useBackfillEstimate();
  const start = useStartBackfill();
  const { ask, dialog } = useConfirm();
  const [from, setFrom] = useState(() => ymd(new Date(Date.now() - 30 * DAY_MS)));
  const [to, setTo] = useState(() => ymd(new Date()));
  const [imported, setImported] = useState(false);
  const [est, setEst] = useState<BackfillEstimate | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const today = ymd(new Date());

  // AI locked or this person can't manage AI: the card isn't there.
  if (!manage || aiState !== "ok") return null;
  // A refused list (403, locked) hides the card too.
  if (list.isError && list.error instanceof ApiError && [402, 403].includes(list.error.status)) {
    return null;
  }

  const body = () => ({ start: iso(from), end: iso(to), include_imported: imported });
  const reset = () => {
    setEst(null);
    setErr(null);
  };

  const getEstimate = () => {
    const p = rangeProblem(from, to);
    if (p) return setErr(p);
    setErr(null);
    estimate.mutate(body(), {
      onSuccess: setEst,
      onError: (e) => {
        setEst(null);
        setErr(aiError(e));
      },
    });
  };

  const begin = () => {
    if (!est) return;
    ask({
      title: "Triage old tickets?",
      message: `${estimateText(est)}. These are estimates${est.engine === "own_key" ? ", and your provider charges for the tokens" : ""}. Nothing on the tickets changes and no rules run.`,
      confirmLabel: "Start",
      tone: "neutral",
      run: () =>
        start.mutate(body(), {
          onSuccess: () => {
            toast.success("Backfill started");
            reset();
          },
          onError: (e) => {
            setErr(triageRunError(e));
            list.refetch();
          },
        }),
    });
  };

  const rows = list.data ?? [];
  const running = rows.some((b) => b.state === "running");
  const startBlocked =
    !est || est.tickets === 0 || est.too_many || mode === "off" || running || start.isPending;

  return (
    <Card className="p-5">
      {dialog}
      <h3 className="text-sm font-semibold">Backfill old tickets</h3>
      <p className="mb-3 text-xs text-muted-foreground">
        Old tickets are triaged in the background, at most 360 an hour, and only when no new ticket
        is waiting. Results are only stored (like Observe): nothing on the tickets changes and no
        rules run. You can see them in Reports, grouped by AI intent.
        {engine === "own_key" &&
          " On your own AI key it uses at most 80% of the key's daily limit a day, and your provider charges for the tokens."}
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="From" htmlFor="backfill-from">
          <Input
            id="backfill-from"
            type="date"
            max={today}
            value={from}
            onChange={(e) => {
              setFrom(e.target.value);
              reset();
            }}
          />
        </Field>
        <Field label="Until (not included)" htmlFor="backfill-to">
          <Input
            id="backfill-to"
            type="date"
            max={today}
            value={to}
            onChange={(e) => {
              setTo(e.target.value);
              reset();
            }}
          />
        </Field>
      </div>
      <label className="mt-3 flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="accent-[var(--primary)]"
          checked={imported}
          onChange={(e) => {
            setImported(e.target.checked);
            reset();
          }}
        />
        Include imported tickets
      </label>

      {mode === "off" && (
        <p role="status" className="mt-2 text-xs text-muted-foreground">
          Turn AI Triage on first.
        </p>
      )}
      {err && (
        <p role="alert" className="mt-2 text-sm text-danger">
          {err}
        </p>
      )}
      {est && (
        <div role="status" className="mt-3 rounded-lg bg-surface-2 px-3 py-2 text-sm">
          <p className="font-medium">{estimateText(est)}</p>
          <p className="text-xs text-muted-foreground">
            {est.engine === "own_key"
              ? "This is an estimate. Your provider charges for these tokens. New tickets always come first: a backfill uses at most 80% of the key's daily limit."
              : "This is an estimate, not a price."}
          </p>
          {est.tickets === 0 && (
            <p className="mt-1 text-xs text-muted-foreground">Nothing to triage in this range.</p>
          )}
          {est.too_many && (
            <p className="mt-1 text-xs text-danger">
              At most {n(BACKFILL_MAX_TICKETS)} tickets; pick a shorter range.
            </p>
          )}
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button variant="outline" loading={estimate.isPending} onClick={getEstimate}>
          Estimate
        </Button>
        <Button disabled={startBlocked} loading={start.isPending} onClick={begin}>
          Start
        </Button>
        {running && (
          <span className="text-xs text-muted-foreground">
            Another backfill is already running.
          </span>
        )}
      </div>

      {rows.length > 0 && (
        <ul className="mt-4 divide-y divide-border border-t border-border">
          {rows.map((b) => (
            <BackfillRow key={b.id} b={b} canEdit={manage} />
          ))}
        </ul>
      )}
    </Card>
  );
}
