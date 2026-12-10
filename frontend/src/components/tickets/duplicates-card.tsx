"use client";

import { Copy, GitMerge, Link2, Loader2, RefreshCw, X } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { languageName } from "@/components/tickets/badges";
import { ExtraCard, toastError } from "@/components/tickets/extras-shared";
import { AiBadge } from "@/components/ui/ai";
import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button } from "@/components/ui/primitives";
import { useAiFeature } from "@/hooks/ai/feature";
import { useAiDuplicateCheck } from "@/hooks/ai/work";
import {
  useDismissDuplicate,
  useMergeDuplicate,
  usePossibleDuplicates,
  useRefreshTicket,
} from "@/hooks/use-ticket-differentiators";
import { useLinkTicket } from "@/hooks/use-ticket-extras";
import { aiError } from "@/lib/ai";
import { ApiError } from "@/lib/api/client";
import type { DuplicateSuggestion } from "@/lib/api/differentiator-types";

/** "same problem (AI, Hindi → English), 88%" for a duplicate the AI found across languages. */
export function aiReason(s: DuplicateSuggestion): string {
  const [from, to] = s.languages ?? [];
  const langs = from && to ? `, ${languageName(from)} → ${languageName(to)}` : "";
  const c = s.confidence;
  const pct = typeof c === "number" ? `, ${Math.round(c <= 1 ? c * 100 : c)}%` : "";
  return `same problem (AI${langs})${pct}`;
}

/**
 * "Possible duplicates": other tickets from the same customer that look like the same issue.
 * Shown only when there is something to show. Nothing is ever merged by itself.
 * `canDismiss` is false for light agents (the API answers 403 for them).
 */
export function DuplicatesCard({
  ticketId,
  canEdit,
  canDismiss,
}: {
  ticketId: string;
  canEdit: boolean;
  canDismiss: boolean;
}) {
  const q = usePossibleDuplicates(ticketId);
  const merge = useMergeDuplicate(ticketId);
  const link = useLinkTicket(ticketId);
  const dismiss = useDismissDuplicate(ticketId);
  const refresh = useRefreshTicket(ticketId);
  const { ask, dialog } = useConfirm();

  const cross = useAiFeature("cross_language");
  const check = useAiDuplicateCheck(ticketId);

  const rows = q.data?.suggestions ?? [];
  const pending = q.data?.ai_pending === true;
  const aiState = q.data?.ai_state;
  const aiReasonText = q.data?.ai_reason;
  // The AI line is worth drawing when a check is running, explains itself, or hasn't settled.
  const aiWarrants =
    cross.visible &&
    (pending || !!aiReasonText || (!!aiState && !["ok", "done"].includes(aiState)));
  if (!rows.length && !aiWarrants) return null;
  const busy = merge.isPending || link.isPending || dismiss.isPending;

  return (
    <div id="duplicates">
      {dialog}
      <ExtraCard title="Possible duplicates">
        <ul className="space-y-3">
          {rows.map((s) => (
            <li key={s.id} className="rounded-xl border border-border p-3">
              <Link
                href={`/tickets/${encodeURIComponent(s.id)}`}
                className="block text-sm hover:underline"
              >
                <span className="font-mono text-xs font-semibold text-muted-foreground">
                  {s.label ?? s.id.slice(0, 8)}
                </span>{" "}
                <span className="wrap-break-word">{s.subject ?? "Ticket"}</span>
              </Link>
              <div className="mt-0.5 text-xs text-muted-foreground">
                {[s.channel, s.status, s.assignee_name ?? s.team_name].filter(Boolean).join(" · ")}
              </div>
              {s.by_ai && (
                <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <AiBadge>AI</AiBadge>
                  <span>{aiReason(s)}</span>
                </div>
              )}
              {s.reasons.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {s.reasons.map((r) => (
                    <Badge key={r} tone="info">
                      {r}
                    </Badge>
                  ))}
                </div>
              )}
              {canEdit && (
                <div className="mt-2.5 flex flex-wrap gap-1.5">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() =>
                      link.mutate(
                        { other_id: s.id },
                        {
                          onSuccess: () => {
                            toast.success("Tickets linked");
                            refresh();
                          },
                          onError: toastError,
                        },
                      )
                    }
                  >
                    <Link2 className="size-3.5" /> Link
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() =>
                      ask({
                        title: `Merge ${s.label ?? "this ticket"} into this one?`,
                        message:
                          "Its messages are copied here and it is closed. You can undo this for 30 days.",
                        confirmLabel: "Merge",
                        tone: "warning",
                        run: () =>
                          merge.mutate(s.id, {
                            onSuccess: () => toast.success("Ticket merged"),
                            onError: toastError,
                          }),
                      })
                    }
                  >
                    <GitMerge className="size-3.5" /> Merge
                  </Button>
                  {canDismiss && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() =>
                        dismiss.mutate(s.id, {
                          onError: (e) =>
                            toast.error(
                              e instanceof ApiError ? e.userMessage : "Couldn't dismiss that",
                            ),
                        })
                      }
                    >
                      <X className="size-3.5" /> Not a duplicate
                    </Button>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
        {aiWarrants && (
          <div
            data-testid="ai-check"
            className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
          >
            <AiBadge>AI</AiBadge>
            {pending || check.isPending ? (
              <span className="inline-flex items-center gap-1.5" role="status">
                <Loader2 className="size-3.5 animate-spin" aria-hidden /> Checking other languages…
              </span>
            ) : (
              <span>
                {cross.usable
                  ? (aiReasonText ?? "Looks for the same problem in other languages.")
                  : (aiReasonText ?? cross.reason ?? "AI check isn't available right now.")}
              </span>
            )}
            {cross.usable && (
              <Button
                size="sm"
                variant="ghost"
                disabled={pending || check.isPending}
                onClick={() => check.mutate(undefined, { onError: (e) => toast.error(aiError(e)) })}
              >
                <RefreshCw className="size-3.5" aria-hidden /> Check again
              </Button>
            )}
          </div>
        )}
        <p className="mt-2 flex items-center gap-1.5 text-[11px] text-subtle-foreground">
          <Copy className="size-3" aria-hidden /> Same customer, last {q.data?.window_days ?? 7}{" "}
          days. Nothing is merged by itself.
        </p>
      </ExtraCard>
    </div>
  );
}
