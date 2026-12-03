"use client";

import { Check, Loader2, Sparkles } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { AiDisabledNote } from "@/components/ai/gate";
import { Dialog } from "@/components/ui/overlay";
import { Button } from "@/components/ui/primitives";
import { ResultView } from "@/components/workspace/report-result";
import { useAiFeature } from "@/hooks/ai/feature";
import { useAsk, useConfirmAsk } from "@/hooks/ai/work";
import { aiError } from "@/lib/ai";
import type { AskConfirmResult, AskResponse } from "@/lib/api/ai-types";
import { ApiError, qs } from "@/lib/api/client";
import type { ReportResult } from "@/lib/reports";

const MAX = 500;

/** The message for a failed confirm (guide 5): 410 expired, 409 already done, 429 slow down. */
export function confirmError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 410) return "This change expired after 30 minutes. Ask again.";
    if (e.status === 409) return "This change was already confirmed.";
    if (e.status === 429) return "Too many changes just now. Wait a moment and try again.";
  }
  return aiError(e);
}

export function askError(e: unknown): string {
  if (e instanceof ApiError && e.status === 429) {
    return "You are asking too fast. Wait a moment and try again.";
  }
  return aiError(e);
}

function changeInfo(r: AskResponse): { count: number | null; text: string } {
  const c = (r.change ?? {}) as { count?: number; summary?: string; description?: string };
  return {
    count: typeof r.count === "number" ? r.count : (c.count ?? null),
    text: c.summary ?? c.description ?? "",
  };
}

function isReport(v: unknown): v is ReportResult {
  return !!v && typeof v === "object" && Array.isArray((v as ReportResult).groups);
}

/** The ask-or-tell form and its answer. Nothing changes until Confirm. */
export function AskPanel({ onNavigate }: { onNavigate?: () => void }) {
  const [text, setText] = useState("");
  const ask = useAsk();
  const confirm = useConfirmAsk();
  const r = ask.data;

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const v = text.trim();
    if (!v || ask.isPending) return;
    confirm.reset();
    ask.mutate(v);
  };

  return (
    <div className="space-y-3">
      <form onSubmit={submit} className="flex gap-2">
        <input
          value={text}
          onChange={(e) => setText(e.target.value.slice(0, MAX))}
          maxLength={MAX}
          aria-label="Ask or tell"
          placeholder="Ask or tell, e.g. close all tickets about the old promo"
          className="h-10 min-w-0 flex-1 rounded-lg border border-border bg-surface px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-primary/50"
        />
        <Button type="submit" disabled={!text.trim() || ask.isPending}>
          {ask.isPending ? <Loader2 className="size-4 animate-spin" /> : "Ask"}
        </Button>
      </form>
      <p className="text-right text-[11px] text-subtle-foreground">
        {text.length}/{MAX}
      </p>
      {ask.isError && (
        <p role="alert" className="text-sm text-danger">
          {askError(ask.error)}
        </p>
      )}
      {r && (
        <AskResult
          r={r}
          onNavigate={onNavigate}
          confirmPending={confirm.isPending}
          confirmed={confirm.data}
          confirmErr={confirm.isError ? confirmError(confirm.error) : null}
          onConfirm={() => r.proposal_id && confirm.mutate(r.proposal_id)}
        />
      )}
    </div>
  );
}

function AskResult({
  r,
  onNavigate,
  onConfirm,
  confirmPending,
  confirmed,
  confirmErr,
}: {
  r: AskResponse;
  onNavigate?: () => void;
  onConfirm: () => void;
  confirmPending: boolean;
  confirmed?: AskConfirmResult;
  confirmErr: string | null;
}) {
  if (r.type === "search") {
    const tickets = r.tickets ?? [];
    const href = `/tickets${qs((r.list_filter ?? {}) as Record<string, string>)}`;
    return (
      <div className="space-y-2">
        {r.message && <p className="text-sm">{r.message}</p>}
        <ul className="divide-y divide-border rounded-lg border border-border">
          {tickets.map((t) => (
            <li key={t.id}>
              <Link
                href={`/tickets/${t.id}`}
                onClick={onNavigate}
                className="flex items-center gap-2 px-3 py-2 text-sm hover:bg-surface-2"
              >
                <span className="font-mono text-xs text-muted-foreground">{t.label}</span>
                <span className="min-w-0 flex-1 truncate">{t.subject}</span>
                {t.status && <span className="text-xs text-muted-foreground">{t.status}</span>}
              </Link>
            </li>
          ))}
          {!tickets.length && (
            <li className="px-3 py-2 text-sm text-muted-foreground">No tickets found.</li>
          )}
        </ul>
        {r.list_filter && (
          <Link
            href={href}
            onClick={onNavigate}
            className="text-sm font-medium text-primary-ink hover:underline"
          >
            Open in ticket list{typeof r.count === "number" ? ` (${r.count})` : ""}
          </Link>
        )}
      </div>
    );
  }
  if (r.type === "question") {
    return (
      <div className="space-y-2">
        {r.message && <p className="text-sm">{r.message}</p>}
        {isReport(r.report) && <ResultView result={r.report} compact />}
      </div>
    );
  }
  if (r.type === "change") {
    const { count, text } = changeInfo(r);
    return (
      <div className="space-y-2 rounded-lg border border-border bg-surface-2/60 p-3">
        {r.message && <p className="text-sm">{r.message}</p>}
        {count !== null && (
          <p className="text-sm font-semibold">
            This will change {count} {count === 1 ? "ticket" : "tickets"}
          </p>
        )}
        {text && <p className="text-sm text-muted-foreground">{text}</p>}
        {confirmed ? (
          <p role="status" className="flex items-center gap-1.5 text-sm text-success">
            <Check className="size-4" />
            Done: {confirmed.done} changed, {confirmed.unchanged} unchanged,{" "}
            {confirmed.failed.length} failed.
          </p>
        ) : (
          <div className="flex items-center gap-2">
            <Button onClick={onConfirm} disabled={confirmPending || !r.proposal_id}>
              {confirmPending ? <Loader2 className="size-4 animate-spin" /> : "Confirm"}
            </Button>
            {r.reversible && (
              <span className="text-xs text-muted-foreground">You can undo this afterwards.</span>
            )}
          </div>
        )}
        {confirmErr && (
          <p role="alert" className="text-sm text-danger">
            {confirmErr}
          </p>
        )}
      </div>
    );
  }
  return <p className="text-sm text-muted-foreground">{r.message || "I could not do that."}</p>;
}

/** The "Ask or tell…" button in the top bar, opening a dialog. */
export function AskBox() {
  const f = useAiFeature("ask");
  const [open, setOpen] = useState(false);
  if (f.loading || !f.visible) return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="mr-1 hidden h-9 items-center gap-2 rounded-lg border border-border bg-surface px-3 text-[13px] text-muted-foreground transition-colors hover:border-border-strong hover:text-foreground sm:inline-flex"
      >
        <Sparkles className="size-3.5 text-ai-via" aria-hidden />
        Ask or tell…
      </button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title="Ask or tell"
        description="Search tickets, ask a question about your numbers, or describe a change."
      >
        {f.usable ? (
          <AskPanel onNavigate={() => setOpen(false)} />
        ) : (
          <AiDisabledNote reason={f.reason} />
        )}
      </Dialog>
    </>
  );
}
