"use client";

import { Check, Download, ExternalLink, Undo2, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import {
  actionText,
  isBlank,
  isTextKind,
  readable,
  undoError,
  who,
} from "@/components/ai/activity/format";
import { AiBadge } from "@/components/ui/ai";
import { useConfirm } from "@/components/ui/confirm";
import { InfiniteScroll } from "@/components/ui/infinite-scroll";
import { Dialog } from "@/components/ui/overlay";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Select,
  Skeleton,
  Textarea,
} from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import {
  AI_ACTIONS_EXPORT,
  useAiActions,
  useApproveAction,
  useRejectAction,
  useUndoAction,
} from "@/hooks/ai/work";
import { aiError } from "@/lib/ai";
import type { AiAction, AiActionFilters } from "@/lib/api/ai-types";
import { ApiError, downloadFile } from "@/lib/api/client";
import { cn } from "@/lib/utils";

const FEATURES = [
  "",
  "draft",
  "autonomy",
  "briefing",
  "ask",
  "summary",
  "improve",
  "translate",
  "cross_language",
  "nl_rules",
  "drafts_ahead",
];
const STATES = [
  "",
  "suggested",
  "awaiting_approval",
  "executed",
  "approved",
  "rejected",
  "expired",
  "undone",
  "failed",
  "blocked",
];
const label = (s: string, all: string) => (s ? s.replace(/_/g, " ") : all);

const STATE_TONE: Record<string, "success" | "warning" | "danger" | "info" | "neutral"> = {
  executed: "success",
  approved: "success",
  suggested: "info",
  awaiting_approval: "warning",
  rejected: "neutral",
  expired: "neutral",
  undone: "neutral",
  failed: "danger",
  blocked: "danger",
};

const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString() : "");

export function AiActivityView({ ticketId }: { ticketId?: string }) {
  const [feature, setFeature] = useState("");
  const [state, setState] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [csvBusy, setCsvBusy] = useState(false);
  const compact = !!ticketId;

  const filters: AiActionFilters = {
    ticket_id: ticketId,
    feature: feature || undefined,
    state: state || undefined,
    from: from || undefined,
    to: to || undefined,
  };
  const q = useAiActions(filters);
  const rows = q.data?.pages.flatMap((p) => p.items) ?? [];
  const { ask, dialog } = useConfirm();

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-end gap-3">
        <div className="w-44">
          <Field label="Feature" htmlFor="ai-act-feature">
            <Select
              id="ai-act-feature"
              value={feature}
              options={FEATURES.map((f) => ({ value: f, label: label(f, "All features") }))}
              onChange={(e) => setFeature(e.target.value)}
            />
          </Field>
        </div>
        <div className="w-44">
          <Field label="State" htmlFor="ai-act-state">
            <Select
              id="ai-act-state"
              value={state}
              options={STATES.map((s) => ({ value: s, label: label(s, "All states") }))}
              onChange={(e) => setState(e.target.value)}
            />
          </Field>
        </div>
        <Field label="From" htmlFor="ai-act-from">
          <Input
            id="ai-act-from"
            type="date"
            value={from}
            max={to || undefined}
            onChange={(e) => setFrom(e.target.value)}
          />
        </Field>
        <Field label="To" htmlFor="ai-act-to">
          <Input
            id="ai-act-to"
            type="date"
            value={to}
            min={from || undefined}
            onChange={(e) => setTo(e.target.value)}
          />
        </Field>
        <Button
          variant="outline"
          className="ml-auto"
          loading={csvBusy}
          onClick={() => {
            setCsvBusy(true);
            downloadFile(AI_ACTIONS_EXPORT, "ai-actions.csv", { ...filters })
              .catch((e) => toast.error(e instanceof ApiError ? e.userMessage : "Download failed"))
              .finally(() => setCsvBusy(false));
          }}
        >
          <Download className="size-4" /> Download CSV
        </Button>
      </div>

      {q.isPending ? (
        <Skeleton className="h-40" />
      ) : q.isError ? (
        <LoadError error={q.error} />
      ) : rows.length === 0 ? (
        <Card>
          <EmptyState title="No AI activity yet">
            Replies, notes and changes made or suggested by the AI show up here.
          </EmptyState>
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-border">
            {rows.map((a) => (
              <ActionRow key={a.id} a={a} compact={compact} ask={ask} />
            ))}
          </ul>
          <InfiniteScroll query={q} shown={rows.length} noun="actions" />
        </Card>
      )}
      {dialog}
    </div>
  );
}

function ActionRow({
  a,
  compact,
  ask,
}: {
  a: AiAction;
  compact: boolean;
  ask: ReturnType<typeof useConfirm>["ask"];
}) {
  const undo = useUndoAction();
  const approve = useApproveAction();
  const reject = useRejectAction();
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");

  const pending = a.state === "suggested" || a.state === "awaiting_approval";
  const canUndo = a.state === "executed" && a.reversible === true;
  const decider = who(a.decided_by);
  const undoer = who(a.undone_by);
  const hasChange = !isBlank(a.before) || !isBlank(a.after);
  const proposedText = pending && !editing ? (a.proposed?.text ?? null) : null;

  const doUndo = () =>
    ask({
      title: "Undo this AI action?",
      message: "The change is reverted if nobody has changed it since.",
      confirmLabel: "Undo",
      tone: "neutral",
      run: () =>
        undo.mutateAsync(a.id).then(
          () => setError(null),
          (e) => setError(undoError(e)),
        ),
    });

  const doApprove = (t?: string) =>
    approve.mutateAsync({ id: a.id, text: t }).then(
      () => {
        setError(null);
        setEditing(false);
      },
      (e) => setError(aiError(e)),
    );

  const doReject = () =>
    reject.mutateAsync({ id: a.id, reason: reason.trim() || undefined }).then(
      () => {
        setError(null);
        setRejecting(false);
        setReason("");
      },
      (e) => setError(aiError(e)),
    );

  return (
    <li className={cn("text-sm", compact ? "px-3 py-2.5" : "px-4 py-3")}>
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1 basis-64 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <AiBadge>{a.kind.replace(/_/g, " ")}</AiBadge>
            <Badge tone={STATE_TONE[a.state] ?? "neutral"}>{a.state.replace(/_/g, " ")}</Badge>
            {a.confidence != null && (
              <span className="text-xs text-muted-foreground">
                {Math.round(a.confidence <= 1 ? a.confidence * 100 : a.confidence)}% confident
              </span>
            )}
            {!compact && a.ticket_id && (
              <Link
                href={`/tickets/${a.ticket_id}`}
                className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
              >
                {a.ticket_label ?? "Ticket"} <ExternalLink className="size-3" aria-hidden />
              </Link>
            )}
          </div>
          {a.reason && <p>{a.reason}</p>}
          {a.state === "failed" && a.error && <p className="text-xs text-danger">{a.error}</p>}
          {proposedText && (
            <pre className="rounded-lg bg-surface-2 p-2.5 font-sans text-xs break-words whitespace-pre-wrap">
              {proposedText}
            </pre>
          )}
          {a.sources && a.sources.length > 0 && (
            <p className="text-xs text-muted-foreground">
              Sources:{" "}
              {a.sources.map((s, i) => (
                <span key={i}>
                  {i > 0 && ", "}
                  {s.url ? (
                    <a
                      href={s.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-primary hover:underline"
                    >
                      {s.title ?? s.url}
                    </a>
                  ) : (
                    (s.title ?? s.article_id)
                  )}
                </span>
              ))}
            </p>
          )}
          {hasChange && (
            <div className="grid gap-2 rounded-lg bg-surface-2 p-2.5 text-xs sm:grid-cols-[1fr_auto_1fr] sm:items-start">
              <pre className="font-sans break-words whitespace-pre-wrap">{readable(a.before)}</pre>
              <span aria-label="changed to" className="text-muted-foreground">
                →
              </span>
              <pre className="font-sans break-words whitespace-pre-wrap">{readable(a.after)}</pre>
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            <time dateTime={a.created_at}>{when(a.created_at)}</time>
            {decider &&
              ` · decided by ${decider}${a.decided_at ? ` on ${when(a.decided_at)}` : ""}`}
            {(undoer || a.undone_at) &&
              ` · undone${undoer ? ` by ${undoer}` : ""}${a.undone_at ? ` on ${when(a.undone_at)}` : ""}`}
            {a.verified_at && ` · verified ${when(a.verified_at)}`}
          </p>
          {error && (
            <p role="alert" className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {canUndo && (
            <Button size="sm" variant="outline" loading={undo.isPending} onClick={doUndo}>
              <Undo2 className="size-3.5" /> Undo
            </Button>
          )}
          {pending && (
            <>
              <Button
                size="sm"
                loading={approve.isPending && !editing}
                onClick={() => {
                  if (isTextKind(a.kind)) {
                    setText(actionText(a.after));
                    setEditing(true);
                  } else void doApprove();
                }}
              >
                <Check className="size-3.5" /> Approve
              </Button>
              <Button size="sm" variant="outline" onClick={() => setRejecting(true)}>
                <X className="size-3.5" /> Reject
              </Button>
            </>
          )}
        </div>
      </div>

      <Dialog
        open={editing}
        onClose={() => setEditing(false)}
        title={`Approve ${a.kind}`}
        description="Edit the text first if you like. What you approve is what gets used."
      >
        <Field label="Text" htmlFor={`ai-edit-${a.id}`}>
          <Textarea
            id={`ai-edit-${a.id}`}
            value={text}
            rows={6}
            onChange={(e) => setText(e.target.value)}
          />
        </Field>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" onClick={() => setEditing(false)}>
            Cancel
          </Button>
          <Button
            loading={approve.isPending}
            disabled={!text.trim()}
            onClick={() => {
              const edited = text.trim() !== actionText(a.after).trim();
              void doApprove(edited ? text : undefined);
            }}
          >
            Approve
          </Button>
        </div>
      </Dialog>

      <Dialog open={rejecting} onClose={() => setRejecting(false)} title="Reject this action">
        <Field label="Reason (optional)" htmlFor={`ai-rej-${a.id}`}>
          <Input id={`ai-rej-${a.id}`} value={reason} onChange={(e) => setReason(e.target.value)} />
        </Field>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" onClick={() => setRejecting(false)}>
            Cancel
          </Button>
          <Button variant="danger" loading={reject.isPending} onClick={() => void doReject()}>
            Reject
          </Button>
        </div>
      </Dialog>
    </li>
  );
}
