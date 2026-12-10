"use client";

import Link from "next/link";
import { toast } from "sonner";

import { StatusBadge } from "@/components/tickets/badges";
import { ExtraCard, Muted } from "@/components/tickets/extras-shared";
import { Badge, Button, Select, Skeleton } from "@/components/ui/primitives";
import { useCurrentUser } from "@/hooks/use-auth";
import { useChangeIssueOwner, useIssue } from "@/hooks/use-ticket-differentiators";
import { useAgents } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { Issue } from "@/lib/api/differentiator-types";
import type { TicketStatus } from "@/lib/api/types";
import { formatDateTime } from "@/lib/utils";

const ISSUE_TONE = { open: "warning", pending: "info", resolved: "success" } as const;

function OwnerPicker({ ticketId, issue }: { ticketId: string; issue: Issue }) {
  const { user, perms } = useCurrentUser();
  const agents = useAgents();
  const change = useChangeIssueOwner(ticketId);
  // Only people who may assign others' tickets can change the owner.
  if (!perms.assignOthers) return null;
  const resolved = issue.status === "resolved";
  return (
    <div className="mt-3">
      <label htmlFor="issue-owner" className="text-xs font-medium text-muted-foreground">
        Change owner
      </label>
      <Select
        id="issue-owner"
        disabled={change.isPending || resolved}
        value={issue.owner?.id ?? ""}
        onChange={(e) =>
          change.mutate(e.target.value || null, {
            onSuccess: () => toast.success("Owner changed"),
            onError: (err) =>
              toast.error(err instanceof ApiError ? err.userMessage : "Couldn't change the owner"),
          })
        }
      >
        <option value="">Unassigned</option>
        {(agents.data ?? []).map((a) => (
          <option key={a.member_id} value={a.member_id}>
            {a.name}
            {a.member_id === user?.id ? " (you)" : ""}
          </option>
        ))}
      </Select>
    </div>
  );
}

/** One customer, one issue: the tickets and one timeline across every channel. */
export function IssueView({ ticketId }: { ticketId: string }) {
  const q = useIssue(ticketId);
  if (q.isPending) return <Skeleton className="h-40 rounded-2xl" />;
  if (q.isError) {
    return (
      <ExtraCard title="Issue">
        <Muted>
          {q.error instanceof ApiError ? q.error.userMessage : "Couldn't load this issue."}{" "}
          <button
            className="font-medium text-primary-ink hover:underline"
            onClick={() => q.refetch()}
          >
            Retry
          </button>
        </Muted>
      </ExtraCard>
    );
  }
  const first = q.data.pages[0];
  if (!first) return null;
  const messages = q.data.pages.flatMap((p) => p.messages);

  return (
    <div className="space-y-4">
      <ExtraCard title="Issue">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Badge tone={ISSUE_TONE[first.status as keyof typeof ISSUE_TONE] ?? "neutral"}>
            {first.status}
          </Badge>
          <span className="text-muted-foreground">Owner:</span>
          <span className="font-medium">{first.owner?.name ?? "Nobody"}</span>
        </div>
        <OwnerPicker ticketId={ticketId} issue={first} />
        <ul className="mt-3 space-y-1">
          {first.tickets.map((t) => (
            <li key={t.id}>
              <Link
                href={`/tickets/${encodeURIComponent(t.id)}`}
                aria-current={t.relation === "this" ? "true" : undefined}
                className="flex flex-wrap items-center gap-x-2 rounded-lg px-2 py-1.5 text-sm hover:bg-surface-2"
              >
                <span className="font-mono text-xs font-semibold text-muted-foreground">
                  {t.label ?? t.id.slice(0, 8)}
                </span>
                <span className="min-w-0 flex-1 wrap-break-word">{t.subject ?? "Ticket"}</span>
                {t.status && <StatusBadge status={t.status as TicketStatus} />}
                <span className="basis-full text-xs text-subtle-foreground">
                  {[t.channel, t.relation, t.assignee_name].filter(Boolean).join(" · ")}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      </ExtraCard>

      <ExtraCard title="Timeline">
        {messages.length === 0 ? (
          <Muted>No messages yet.</Muted>
        ) : (
          <ol className="space-y-3">
            {messages.map((m, i) => (
              <li key={m.id ?? i} className="text-sm">
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  {m.ticket_label && <Badge>{m.ticket_label}</Badge>}
                  {m.channel && <Badge tone="info">{m.channel}</Badge>}
                  <span className="font-medium text-foreground-2">
                    {m.author_name ?? "Unknown"}
                  </span>
                  {m.kind && m.kind !== "reply" && <span>({m.kind})</span>}
                  <span className="ml-auto">{formatDateTime(m.created_at)}</span>
                </div>
                <p className="mt-0.5 wrap-break-word whitespace-pre-wrap">{m.body}</p>
              </li>
            ))}
          </ol>
        )}
        {q.hasNextPage && (
          <Button
            className="mt-3"
            size="sm"
            variant="outline"
            loading={q.isFetchingNextPage}
            onClick={() => q.fetchNextPage()}
          >
            Load older
          </Button>
        )}
      </ExtraCard>
    </div>
  );
}
