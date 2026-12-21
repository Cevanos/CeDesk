"use client";

import Link from "next/link";

import { STATUS_LABEL } from "@/components/tickets/badges";
import { ExtraCard, Muted, QueryState } from "@/components/tickets/extras-shared";
import { useSimilarTickets } from "@/hooks/ai/triage";
import type { TicketStatus } from "@/lib/api/types";

/**
 * "Similar tickets" in the side panel's More tab. Mounted only when that tab is open, so the
 * call (one Cevanos request when the index is on) never fires for tickets nobody looks into.
 * With the index: resolved tickets and a percentage. Fallback: "Possibly related", no percentage.
 */
export function SimilarTicketsCard({ ticketId }: { ticketId: string }) {
  const q = useSimilarTickets(ticketId, true);
  const data = q.data;
  // Nothing to show: no empty heading.
  if (data && (data.source === "none" || data.tickets.length === 0)) return null;

  const index = data?.source === "index";
  return (
    <ExtraCard title={index ? "Similar resolved tickets" : "Possibly related"}>
      {!data ? (
        <QueryState q={q} />
      ) : (
        <ul className="space-y-0.5">
          {data.tickets.slice(0, 5).map((t) => (
            <li key={t.ticket_id}>
              <Link
                href={`/tickets/${encodeURIComponent(t.ticket_id)}`}
                className="block min-w-0 rounded-lg px-2 py-1.5 text-sm hover:bg-surface-2"
              >
                <span className="font-mono text-xs font-semibold text-muted-foreground">
                  #{t.number}
                </span>{" "}
                <span className="wrap-break-word">{t.subject}</span>
                <span className="ml-1 text-xs text-subtle-foreground">
                  ·{" "}
                  {index && typeof t.score === "number"
                    ? `${Math.round(t.score * 100)} % similar`
                    : (STATUS_LABEL[t.status as TicketStatus] ?? t.status)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {!data && q.isSuccess && <Muted>No similar tickets.</Muted>}
    </ExtraCard>
  );
}
