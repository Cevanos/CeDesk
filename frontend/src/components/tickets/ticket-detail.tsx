"use client";

import { ArrowLeft, CheckCircle2, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { TicketAiActions } from "@/components/ai/activity/ticket-ai-tab";
import { AiGate } from "@/components/ai/gate";
import { ReplyLanguagePicker } from "@/components/ai/translation";
import { AiSummaryCard } from "@/components/tickets/ai-assist";
import { AiTriageCard } from "@/components/tickets/ai-triage-card";
import { PriorityBadge, StatusBadge, VipBadge, languageName } from "@/components/tickets/badges";
import { Composer } from "@/components/tickets/composer";
import { IncidentBanner } from "@/components/tickets/context-panel";
import { fmtMinutes } from "@/components/tickets/extras-shared";
import { FollowButton } from "@/components/tickets/inbox/followers";
import { SnoozeBanner, SnoozeButton } from "@/components/tickets/inbox/snooze";
import { TicketMoreMenu } from "@/components/tickets/inbox/transcript";
import { JiraHeaderChip } from "@/components/tickets/jira-card";
import { MacrosMenu } from "@/components/tickets/macros-menu";
import { ProposalsCard } from "@/components/tickets/proposals-card";
import { QueueRail, useQueue } from "@/components/tickets/queue-rail";
import { UndoMergeButton } from "@/components/tickets/related-card";
import { latestMessage } from "@/components/tickets/reply-collision";
import { ReceiptPanel, ResolveDialog, useReceiptPolicy } from "@/components/tickets/resolution";
import { ScheduledReplies } from "@/components/tickets/scheduled-replies";
import { ShortcutsDialog } from "@/components/tickets/shortcuts-dialog";
import { TicketSidebar } from "@/components/tickets/sidebar";
import { SlaPill } from "@/components/tickets/sla";
import { splitAllowed } from "@/components/tickets/split";
import { AcceptCard, HandoverCard, Thread } from "@/components/tickets/thread";
import { TicketAttention } from "@/components/tickets/ticket-attention";
import { Badge, Button, EmptyState, Skeleton } from "@/components/ui/primitives";
import { useCurrentUser } from "@/hooks/use-auth";
import { useTimeLog } from "@/hooks/use-ticket-extras";
import { useTicketShortcuts } from "@/hooks/use-ticket-shortcuts";
import { useTicket, useResolveTicket, useUpdateTicket } from "@/hooks/use-tickets";
import { useAutomationAccess } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import { inboxActions } from "@/lib/permissions";
import { ticketListHref } from "@/lib/ticket-list-memory";

export function TicketDetail({ id }: { id: string }) {
  const { user, perms } = useCurrentUser();
  const actions = inboxActions(user);
  const automation = useAutomationAccess();
  const q = useTicket(id);
  const time = useTimeLog(id);
  const resolve = useResolveTicket(id);
  const policy = useReceiptPolicy(q.data?.ticket.team_id);
  const [receiptOpen, setReceiptOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const router = useRouter();
  const queue = useQueue();
  const update = useUpdateTicket(id);

  // Keyboard first: j/k move through the queue, r/n write, a assigns to me, e resolves.
  const go = (step: 1 | -1) => {
    const i = queue.items.findIndex((t) => t.id === id);
    const next = queue.items[i < 0 ? (step === 1 ? 0 : -1) : i + step];
    if (next) router.push(`/tickets/${encodeURIComponent(next.id)}`);
  };
  const t0 = q.data?.ticket;
  const etag0 = q.data?.etag ?? null;
  const mayChange =
    perms.editTicket && (t0 as { can_edit?: boolean } | undefined)?.can_edit !== false;
  useTicketShortcuts({
    j: () => go(1),
    k: () => go(-1),
    r: () =>
      perms.reply &&
      window.dispatchEvent(new CustomEvent("cedesk:compose", { detail: { kind: "reply" } })),
    n: () => window.dispatchEvent(new CustomEvent("cedesk:compose", { detail: { kind: "note" } })),
    a: () => {
      if (!mayChange || !perms.assignSelf || !user) return;
      update.mutate(
        { patch: { assignee_id: user.id }, etag: etag0 },
        { onSuccess: () => toast.success("Assigned to you") },
      );
    },
    e: () => {
      if (!t0 || !perms.resolve || t0.status === "resolved") return;
      if (policy.form) setReceiptOpen(true);
      else
        resolve.mutate({ etag: etag0 }, { onSuccess: () => toast.success(`${t0.label} resolved`) });
    },
    "/": () => window.dispatchEvent(new Event("cedesk:palette")),
    "?": () => setHelpOpen(true),
  });

  if (q.isPending) {
    return (
      <div className="mx-auto max-w-6xl space-y-4 p-4 sm:p-6">
        <Skeleton className="h-8 w-1/2" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (q.isError) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return (
      <EmptyState title={notFound ? "Ticket not found" : "We couldn't load this ticket"}>
        {notFound
          ? "It may have been removed, or you may not have access."
          : q.error instanceof ApiError
            ? q.error.userMessage
            : "Please try again."}
        <div className="mt-4 flex justify-center gap-2">
          <Link href="/tickets">
            <Button variant="outline" size="sm">
              Back to tickets
            </Button>
          </Link>
          {notFound && (
            <Link href="/archive">
              <Button variant="outline" size="sm">
                Search the archive
              </Button>
            </Link>
          )}
          {!notFound && (
            <Button size="sm" onClick={() => q.refetch()}>
              Retry
            </Button>
          )}
        </div>
      </EmptyState>
    );
  }

  const { ticket, etag } = q.data;
  const viewOnlyReason =
    (ticket as { can_edit?: boolean; view_only_reason?: string | null }).can_edit === false
      ? ((ticket as { view_only_reason?: string | null }).view_only_reason ??
        "This ticket is view-only for you.")
      : null;

  // Same rule as the status dropdown in the side panel.
  const canChange = perms.editTicket && (ticket as { can_edit?: boolean }).can_edit !== false;

  return (
    <div className="mx-auto flex min-h-[calc(100svh-3.5rem)] w-full max-w-6xl flex-col px-3 pt-4 sm:px-6 sm:pt-6 xl:max-w-[1600px]">
      <ShortcutsDialog open={helpOpen} onClose={() => setHelpOpen(false)} />
      <nav
        aria-label="Breadcrumb"
        className="mb-4 flex items-center gap-1.5 text-[13px] text-muted-foreground"
      >
        <Link
          href={ticketListHref()}
          className="inline-flex items-center gap-1 rounded-md py-0.5 pr-1.5 transition-colors hover:text-foreground"
        >
          <ArrowLeft className="size-3.5" /> Tickets
        </Link>
        <span aria-hidden className="text-subtle-foreground">
          /
        </span>
        <span className="font-mono font-medium text-foreground-2">{ticket.label}</span>
      </nav>

      {/* No overflow-hidden here: it would clip the action dropdowns (Macros, Snooze, More).
          The decorations get their own clipped layer instead. */}
      <header className="relative z-10 rounded-2xl border border-border bg-surface shadow-card">
        <div
          aria-hidden
          className="pointer-events-none absolute inset-0 overflow-hidden rounded-[inherit]"
        >
          <div className="absolute inset-x-0 top-0 h-1 bg-ai-gradient" />
          <div className="absolute -top-24 -right-16 size-56 rounded-full bg-ai-gradient opacity-[0.07] blur-3xl" />
        </div>
        <div className="relative flex flex-wrap items-start gap-4 p-4 sm:p-6">
          <div className="min-w-0 flex-1 basis-72">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-md bg-surface-2 px-2 py-0.5 font-mono text-xs font-semibold text-muted-foreground">
                {ticket.label}
              </span>
              <StatusBadge status={ticket.status} />
              {ticket.source === "demo" && <Badge tone="info">Demo</Badge>}
              <PriorityBadge priority={ticket.priority} />
              {ticket.contact.vip && <VipBadge />}
              {ticket.accepted === false && <Badge tone="warning">Waiting to accept</Badge>}
              {ticket.topic && <Badge tone="primary">{ticket.topic}</Badge>}
              {ticket.language && (
                <Badge title={ticket.language}>{languageName(ticket.language)}</Badge>
              )}
              <JiraHeaderChip ticketId={ticket.id} />
              <SlaPill sla={ticket.sla} ticketId={ticket.id} />
              {!!time.data?.total_minutes && (
                <span className="text-xs text-muted-foreground">
                  Time {fmtMinutes(time.data.total_minutes)}
                </span>
              )}
            </div>
            <h1 className="mt-3 text-xl font-semibold tracking-tight text-balance wrap-break-word sm:text-[26px] sm:leading-8">
              {ticket.subject}
            </h1>
            {ticket.contact?.name && (
              <p className="mt-2 text-sm text-muted-foreground">
                from <span className="font-medium text-foreground-2">{ticket.contact.name}</span>
                {ticket.contact.email && (
                  <span className="text-subtle-foreground"> · {ticket.contact.email}</span>
                )}
              </p>
            )}
          </div>
          <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
            <Button
              variant="outline"
              size="icon"
              aria-label="Reload ticket"
              onClick={() => q.refetch()}
              disabled={q.isFetching}
            >
              <RefreshCw className={q.isFetching ? "size-4 animate-spin" : "size-4"} />
            </Button>
            <FollowButton ticketId={ticket.id} />
            {perms.reply && ticket.accepted !== false && (
              <MacrosMenu ticketId={ticket.id} etag={etag} />
            )}
            {canChange && ticket.status !== "resolved" && (
              <SnoozeButton ticketId={ticket.id} etag={etag} />
            )}
            {(() => {
              const canTranscript = actions.sendTranscript && canChange;
              const canExportShareable = actions.exportShareable;
              const canExportInternal = actions.exportInternal;
              const canSplit = splitAllowed(ticket, actions.splitTicket && canChange);
              if (
                !canTranscript &&
                !canExportShareable &&
                !canExportInternal &&
                !canSplit &&
                !automation.settings
              )
                return null;
              return (
                <TicketMoreMenu
                  ticket={ticket}
                  canTranscript={canTranscript}
                  canExportShareable={canExportShareable}
                  canExportInternal={canExportInternal}
                  onSplit={canSplit ? () => setSplitting(true) : undefined}
                />
              );
            })()}
            {perms.resolve && ticket.status !== "resolved" && (
              <Button
                loading={resolve.isPending}
                onClick={() =>
                  policy.form
                    ? setReceiptOpen(true)
                    : resolve.mutate(
                        { etag },
                        { onSuccess: () => toast.success(`${ticket.label} resolved`) },
                      )
                }
              >
                <CheckCircle2 className="size-4" /> Resolve
              </Button>
            )}
          </div>
        </div>
      </header>

      {receiptOpen && (
        <ResolveDialog
          ticketId={ticket.id}
          label={ticket.label}
          etag={etag}
          required={policy.required}
          onClose={() => setReceiptOpen(false)}
        />
      )}

      {ticket.snoozed_until && (
        <SnoozeBanner ticketId={ticket.id} until={ticket.snoozed_until} canEdit={canChange} />
      )}

      {viewOnlyReason && (
        <div
          role="status"
          className="mt-4 rounded-xl border border-warning/30 bg-warning-soft px-4 py-2.5 text-sm text-warning"
        >
          {viewOnlyReason}
        </div>
      )}

      <div className="mt-5 grid flex-1 gap-5 lg:grid-cols-[minmax(0,1fr)_21rem] xl:grid-cols-[15rem_minmax(0,1fr)_21rem]">
        <QueueRail currentId={ticket.id} {...queue} />
        <section className="flex min-w-0 flex-col gap-4" aria-label="Conversation">
          {ticket.status === "resolved" && (
            <ReceiptPanel
              ticketId={ticket.id}
              resolution={ticket.resolution}
              canChange={canChange}
            />
          )}
          {ticket.merged_into_id && (
            <div
              role="status"
              className="flex flex-wrap items-center gap-2 rounded-xl border border-warning/30 bg-warning-soft px-4 py-2.5 text-sm text-warning"
            >
              <span className="min-w-0 flex-1">
                Merged into{" "}
                <Link
                  href={`/tickets/${encodeURIComponent(ticket.merged_into_id)}`}
                  className="font-semibold underline underline-offset-2"
                >
                  {ticket.merged_into_label ?? "another ticket"}
                </Link>
                .
              </span>
              {canChange && <UndoMergeButton sourceId={ticket.id} />}
            </div>
          )}
          <IncidentBanner ticketId={ticket.id} />
          <ProposalsCard ticketId={ticket.id} />
          <HandoverCard ticket={ticket} />
          <AcceptCard ticket={ticket} />
          <AiSummaryCard ticketId={ticket.id} />
          <TicketAttention ticket={ticket} />
          <AiTriageCard ticketId={ticket.id} />
          <div className="flex-1">
            <Thread
              ticket={ticket}
              myId={user?.id}
              splitting={splitting}
              onSplitEnd={() => setSplitting(false)}
            />
          </div>
          <div className="sticky bottom-0 z-10 -mx-1 mt-auto bg-background px-1 pt-2 pb-3 before:pointer-events-none before:absolute before:inset-x-0 before:-top-6 before:h-6 before:bg-linear-to-t before:from-background before:to-transparent">
            <ScheduledReplies ticketId={ticket.id} canReply={perms.reply} />
            {perms.reply && ticket.accepted !== false && (
              <AiGate feature="cross_language" quiet>
                <ReplyLanguagePicker
                  ticketId={ticket.id}
                  etag={etag}
                  language={ticket.language}
                  disabled={!canChange}
                />
              </AiGate>
            )}
            <Composer
              ticketId={ticket.id}
              canReply={perms.reply}
              accepted={ticket.accepted !== false}
              channel={ticket.channel}
              replyCc={ticket.reply_cc}
              latest={latestMessage(ticket.messages)}
              myId={user?.id}
              onCheck={async () => latestMessage((await q.refetch()).data?.ticket.messages)}
            />
          </div>
        </section>
        <aside aria-label="Ticket details" className="min-w-0 pb-6">
          <TicketSidebar ticket={ticket} etag={etag} />
          <section id="ai-actions" aria-label="AI" className="mt-4 scroll-mt-20">
            <TicketAiActions ticketId={ticket.id} />
          </section>
        </aside>
      </div>
    </div>
  );
}
