"use client";

import { Copy, GitMerge, Link2, X } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { ExtraCard, toastError } from "@/components/tickets/extras-shared";
import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button } from "@/components/ui/primitives";
import {
  useDismissDuplicate,
  useMergeDuplicate,
  usePossibleDuplicates,
  useRefreshTicket,
} from "@/hooks/use-ticket-differentiators";
import { useLinkTicket } from "@/hooks/use-ticket-extras";
import { ApiError } from "@/lib/api/client";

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

  const rows = q.data?.suggestions ?? [];
  if (!rows.length) return null;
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
        <p className="mt-2 flex items-center gap-1.5 text-[11px] text-subtle-foreground">
          <Copy className="size-3" aria-hidden /> Same customer, last {q.data?.window_days ?? 7}{" "}
          days. Nothing is merged by itself.
        </p>
      </ExtraCard>
    </div>
  );
}
