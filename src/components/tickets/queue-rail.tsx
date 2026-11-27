"use client";

import Link from "next/link";
import { useMemo } from "react";

import { StatusBadge } from "@/components/tickets/badges";
import { waitingText } from "@/components/tickets/list/ticket-row";
import { Skeleton } from "@/components/ui/primitives";
import { useTickets } from "@/hooks/use-tickets";
import { filtersFromParams } from "@/lib/api/ticket-filters";
import type { TicketSummary } from "@/lib/api/types";
import { loadTicketListQuery } from "@/lib/ticket-list-memory";
import { cn } from "@/lib/utils";

/** The queue the person came from (their remembered list filters). */
export function useQueue() {
  const filters = useMemo(() => filtersFromParams(new URLSearchParams(loadTicketListQuery())), []);
  const q = useTickets(filters);
  const items: TicketSummary[] = q.data?.pages.flatMap((p) => p.items) ?? [];
  return { q, items };
}

/** Left column of the ticket screen: the queue, current ticket highlighted. Wide screens only. */
export function QueueRail({
  currentId,
  items,
  q,
}: { currentId: string } & ReturnType<typeof useQueue>) {
  return (
    <nav aria-label="Ticket queue" className="hidden min-w-0 xl:block">
      <div className="sticky top-20 max-h-[calc(100svh-6rem)] overflow-y-auto rounded-2xl border border-border bg-surface p-2 shadow-card">
        <p className="px-2 pt-1 pb-2 text-[11px] font-bold tracking-[0.08em] text-muted-foreground uppercase">
          Queue
        </p>
        {q.isPending ? (
          <div className="space-y-2 p-1">
            <Skeleton className="h-12" />
            <Skeleton className="h-12" />
            <Skeleton className="h-12" />
          </div>
        ) : items.length === 0 ? (
          <p className="px-2 py-4 text-sm text-muted-foreground">No tickets in this view.</p>
        ) : (
          <ul>
            {items.map((t) => (
              <li key={t.id}>
                <Link
                  href={`/tickets/${encodeURIComponent(t.id)}`}
                  aria-current={t.id === currentId ? "page" : undefined}
                  className={cn(
                    "block rounded-lg px-2 py-1.5 text-sm hover:bg-surface-2",
                    t.id === currentId && "bg-primary/10",
                  )}
                >
                  <span className="flex items-center gap-1.5">
                    <span className="font-mono text-[11px] font-semibold text-muted-foreground">
                      {t.label}
                    </span>
                    <StatusBadge status={t.status} />
                  </span>
                  <span className="line-clamp-2 wrap-break-word">{t.subject}</span>
                  {t.waiting_since && t.status !== "resolved" && (
                    <span className="text-[11px] text-warning">{waitingText(t.waiting_since)}</span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        )}
        {q.hasNextPage && (
          <button
            type="button"
            onClick={() => q.fetchNextPage()}
            className="mt-1 w-full rounded-lg px-2 py-1.5 text-left text-xs font-medium text-primary-ink hover:bg-surface-2"
          >
            Load more
          </button>
        )}
      </div>
    </nav>
  );
}
