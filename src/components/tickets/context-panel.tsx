"use client";

import { AlertTriangle, CheckCircle2, ClipboardList, Siren } from "lucide-react";
import Link from "next/link";

import { ExtraCard, Muted } from "@/components/tickets/extras-shared";
import { waitingText } from "@/components/tickets/list/ticket-row";
import { Badge, Skeleton } from "@/components/ui/primitives";
import { useCurrentUser } from "@/hooks/use-auth";
import { useTicketContext } from "@/hooks/use-ticket-differentiators";
import type { ContextNeed } from "@/lib/api/differentiator-types";
import { formatDateTime } from "@/lib/utils";

/** Where a "Still needed" line goes: the id of the card, and the sidebar tab that holds it. */
function target(n: ContextNeed): { id: string; tab: "details" | "customer" | "more" | null } {
  const k = `${n.kind ?? n.key ?? ""}`.toLowerCase();
  if (k.includes("proposal")) return { id: "ai-proposals", tab: null };
  if (k.includes("duplicate")) return { id: "duplicates", tab: null };
  if (k.includes("incident")) return { id: "incident-banner", tab: null };
  if (k.includes("approval")) return { id: "card-approvals", tab: "more" };
  if (k.includes("task")) return { id: "card-tasks", tab: "more" };
  return { id: "card-related", tab: "more" };
}

function needText(n: ContextNeed) {
  return n.text ?? n.label ?? n.detail ?? String(n.kind ?? n.key ?? "");
}

/**
 * The top of the side panel: what still needs doing on this ticket, from one call
 * (`GET /tickets/{id}/context`). Each line takes you to its card.
 */
export function StillNeededCard({
  ticketId,
  onGo,
}: {
  ticketId: string;
  onGo: (tab: "details" | "customer" | "more") => void;
}) {
  const q = useTicketContext(ticketId);
  if (q.isPending) return <Skeleton className="h-20 rounded-2xl" />;
  // The panel is a help, never a blocker: if it can't load the rest of the page still works.
  if (q.isError) return null;
  const c = q.data;
  const go = (n: ContextNeed) => {
    const t = target(n);
    if (t.tab) onGo(t.tab);
    // Wait a frame so a hidden tab panel is shown before we scroll to it.
    requestAnimationFrame(() =>
      document.getElementById(t.id)?.scrollIntoView({ behavior: "smooth", block: "center" }),
    );
  };

  return (
    <ExtraCard title="Still needed">
      {c.waiting_since && (
        <p className="mb-2 flex items-center gap-1.5 text-sm font-medium text-warning">
          <AlertTriangle className="size-4" aria-hidden />
          <span title={formatDateTime(c.waiting_since)}>
            Customer: {waitingText(c.waiting_since).toLowerCase()}
          </span>
        </p>
      )}
      {c.needs.length === 0 ? (
        <p className="flex items-center gap-1.5 text-sm text-muted-foreground">
          <CheckCircle2 className="size-4 text-success" aria-hidden /> Nothing else is needed.
        </p>
      ) : (
        <ul className="space-y-1">
          {c.needs.map((n, i) => (
            <li key={`${n.kind ?? n.key ?? i}-${i}`}>
              <button
                type="button"
                onClick={() => go(n)}
                className="flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-surface-2"
              >
                <ClipboardList className="mt-0.5 size-4 flex-none text-primary-ink" aria-hidden />
                <span className="min-w-0 flex-1 wrap-break-word">{needText(n)}</span>
                {typeof n.count === "number" && n.count > 0 && <Badge>{n.count}</Badge>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </ExtraCard>
  );
}

/**
 * The rest of the customer story from the context call: their other open tickets, and a
 * notice when the customer's data was erased. (The customer's own details are in the
 * Customer section above.)
 */
export function ContextCustomerCard({ ticketId }: { ticketId: string }) {
  const q = useTicketContext(ticketId);
  if (!q.data) return null;
  const { customer: c, other_open_tickets: others } = q.data;
  return (
    <>
      {c === null && (
        <ExtraCard title="Customer">
          <Muted>This customer&apos;s data was erased.</Muted>
        </ExtraCard>
      )}
      {others.length > 0 && (
        <ExtraCard title="Other open tickets">
          <ul>
            {others.map((o) => (
              <li key={o.id}>
                <Link
                  href={`/tickets/${encodeURIComponent(o.id)}`}
                  className="block rounded-lg px-2 py-1.5 text-sm hover:bg-surface-2"
                >
                  <span className="font-mono text-xs font-semibold text-muted-foreground">
                    {o.label ?? o.id.slice(0, 8)}
                  </span>{" "}
                  <span className="wrap-break-word">{o.subject ?? "Ticket"}</span>
                  <span className="block text-xs text-subtle-foreground">
                    {[o.status, o.channel, o.waiting_since && waitingText(o.waiting_since)]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </ExtraCard>
      )}
    </>
  );
}

/** "Part of INC-12". A link for Supervisors and Admins only; plain text for everyone else. */
export function IncidentBanner({ ticketId }: { ticketId: string }) {
  const q = useTicketContext(ticketId);
  const { perms } = useCurrentUser();
  const inc = q.data?.incident;
  if (!inc) return null;
  const label = inc.label ?? inc.name ?? inc.id;
  return (
    <div
      id="incident-banner"
      role="status"
      className="flex items-center gap-2 rounded-xl border border-warning/30 bg-warning-soft px-4 py-2.5 text-sm text-warning"
    >
      <Siren className="size-4 flex-none" aria-hidden />
      <span>
        Part of{" "}
        {perms.assignOthers ? (
          <Link
            href={`/incidents/${encodeURIComponent(inc.id)}`}
            className="font-semibold underline underline-offset-2"
          >
            {label}
          </Link>
        ) : (
          <span className="font-semibold">{label}</span>
        )}
      </span>
    </div>
  );
}
