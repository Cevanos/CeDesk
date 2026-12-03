"use client";

import { UserMinus } from "lucide-react";
import { toast } from "sonner";

import {
  ExtraCard,
  Muted,
  QueryState,
  errText,
  type ExtraProps,
} from "@/components/tickets/extras-shared";
import { useConfirm } from "@/components/ui/confirm";
import { Button } from "@/components/ui/primitives";
import { useRemoveTicketShare, useTicketShares } from "@/hooks/use-ticket-extras";

const ROLE: Record<string, string> = { view: "View", reply: "View and reply" };

/** Customers the requester shared this ticket with. Shown only when there is someone. */
export function SharesCard({ ticketId, canEdit }: ExtraProps) {
  const q = useTicketShares(ticketId);
  const remove = useRemoveTicketShare(ticketId);
  const { ask, dialog } = useConfirm();
  // Nothing shared (or an agent without access to this part): keep the page quiet.
  if (q.isError || (q.data && q.data.length === 0)) return null;
  return (
    <ExtraCard title={`Shared with (${q.data?.length ?? 0})`}>
      {dialog}
      <QueryState q={q} />
      {q.data && (
        <>
          <ul className="divide-y divide-border">
            {q.data.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
                <span className="min-w-0 flex-1 truncate text-sm font-medium">{s.email}</span>
                <span className="text-xs text-muted-foreground">{ROLE[s.role] ?? s.role}</span>
                {canEdit && (
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`Remove ${s.email}`}
                    disabled={remove.isPending}
                    onClick={() =>
                      ask({
                        title: "Remove their access?",
                        message: "They can no longer open this ticket in the portal.",
                        detail: s.email,
                        confirmLabel: "Remove",
                        run: () =>
                          remove.mutateAsync(s.id).then(
                            () => toast.success("Access removed"),
                            (e) => toast.error(errText(e)),
                          ),
                      })
                    }
                  >
                    <UserMinus className="size-3.5" /> Remove
                  </Button>
                )}
              </li>
            ))}
          </ul>
          <Muted className="mt-2 text-xs">
            A shared ticket can&apos;t be merged into another one until their access is removed.
          </Muted>
        </>
      )}
    </ExtraCard>
  );
}
