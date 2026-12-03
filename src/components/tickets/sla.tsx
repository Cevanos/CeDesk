import { CheckCircle2, Clock, PauseCircle } from "lucide-react";
import { useState } from "react";

import { Dialog } from "@/components/ui/overlay";
import { Badge } from "@/components/ui/primitives";
import { useCurrentUser } from "@/hooks/use-auth";
import { useSlaExplanation } from "@/hooks/use-inbox-tools";
import { ApiError } from "@/lib/api/client";
import type { SlaClockExplained, SlaState, TicketSla } from "@/lib/api/types";
import { hasAction } from "@/lib/permissions";
import { formatDateTime } from "@/lib/utils";

/** "2h 10m", "35m", "3d 4h": business minutes, absolute value. */
export function formatMinutes(total: number): string {
  const m = Math.round(Math.abs(total));
  if (m < 1) return "under 1m";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return m % 60 ? `${h}h ${m % 60}m` : `${h}h`;
  const d = Math.floor(h / 24);
  return h % 24 ? `${d}d ${h % 24}h` : `${d}d`;
}

const LABEL = { first_reply: "First reply", resolve: "Resolution" } as const;

/**
 * SLA pill for a ticket. `on_track` grey, `close` amber,
 * `breached` red "Overdue ...", `met` a tick (hidden in the compact list view).
 */
function SlaBadge({
  sla,
  compact = false,
}: {
  sla?: TicketSla | null;
  /** List rows: hide `met` and the clock label to save space. */
  compact?: boolean;
}) {
  if (!sla || (compact && sla.state === "met")) return null;
  const clock = sla[sla.current];
  const left = clock?.minutes_left;
  const what = LABEL[sla.current];

  if (sla.paused) {
    return (
      <Badge tone="neutral" title={`${what} timer is paused (outside business hours or holiday)`}>
        <PauseCircle className="size-3" aria-hidden /> Paused
      </Badge>
    );
  }
  if (sla.state === "met") {
    if (compact) return null;
    return (
      <Badge tone="success" title={`${what} met`}>
        <CheckCircle2 className="size-3" aria-hidden /> {what} met
      </Badge>
    );
  }
  if (left === undefined) return null;

  const breached = sla.state === "breached" || left < 0;
  const tone = breached ? "danger" : sla.state === "close" ? "warning" : "neutral";
  const text = breached ? `Overdue ${formatMinutes(left)}` : `${formatMinutes(left)} left`;
  return (
    <Badge
      tone={tone}
      title={`${what}: ${text}`}
      className={breached ? "ring-1 ring-danger/30" : undefined}
    >
      <Clock className="size-3" aria-hidden />
      {compact ? text : `${what}: ${text}`}
    </Badge>
  );
}

export function SlaPill({
  sla,
  compact = false,
  ticketId,
}: {
  sla?: TicketSla | null;
  compact?: boolean;
  ticketId?: string;
}) {
  if (!sla || (compact && sla.state === "met")) return null;
  return (
    <span className="inline-flex items-center gap-1.5">
      <SlaBadge sla={sla} compact={compact} />
      {!compact && ticketId && <SlaWhy ticketId={ticketId} />}
    </span>
  );
}

const OUTCOME: Record<
  SlaState,
  { label: string; tone: React.ComponentProps<typeof Badge>["tone"] }
> = {
  on_track: { label: "On track", tone: "neutral" },
  close: { label: "Close to due", tone: "warning" },
  breached: { label: "Breached", tone: "danger" },
  met: { label: "Met", tone: "success" },
  no_reply: { label: "Closed without reply", tone: "neutral" },
};

/** Explanation durations use the roomier style from the product copy: "4 h 30 min". */
export function formatExplainedMinutes(total: number): string {
  const minutes = Math.max(0, Math.round(total));
  const hours = Math.floor(minutes / 60);
  return hours ? `${hours} h${minutes % 60 ? ` ${minutes % 60} min` : ""}` : `${minutes} min`;
}

function ClockExplanation({ title, clock }: { title: string; clock: SlaClockExplained }) {
  const outcome = OUTCOME[clock.state];
  const owner = [clock.owner?.assignee_name, clock.owner?.team_name].filter(Boolean).join(" · ");
  const lateFrom = clock.stopped_at ?? (clock.state === "breached" ? clock.due_at : null);
  const recordedLate =
    !!clock.recorded_at &&
    !!lateFrom &&
    new Date(clock.recorded_at).valueOf() - new Date(lateFrom).valueOf() > 10 * 60_000;

  return (
    <section className="space-y-3 rounded-xl border border-border p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="font-semibold">{title}</h3>
        <Badge tone={outcome.tone}>{outcome.label}</Badge>
      </div>
      <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <span className="text-muted-foreground">Started</span>
        <span>{formatDateTime(clock.started_at)}</span>
        <span className="text-muted-foreground">Due</span>
        <span>{formatDateTime(clock.due_at)}</span>
        <span className="text-muted-foreground">Stopped</span>
        <span>{clock.stopped_at ? formatDateTime(clock.stopped_at) : "Still running"}</span>
      </div>
      <p className="text-sm">
        {clock.policy ? `Policy: ${clock.policy}` : "Priority targets"} · Target:{" "}
        {formatExplainedMinutes(clock.target_minutes)}
      </p>
      <div className="text-sm">
        <p>
          Counted: {formatExplainedMinutes(clock.used_minutes)} · Paused:{" "}
          {formatExplainedMinutes(clock.paused_minutes)}
        </p>
        <p className="text-muted-foreground">
          {clock.calendar.name ? `Calendar: ${clock.calendar.name}` : "Default calendar"}
        </p>
        {clock.calendar.always_open ? (
          <p className="text-muted-foreground">Counted around the clock</p>
        ) : (
          clock.paused_minutes > 0 && (
            <p className="text-muted-foreground">
              outside business hours {clock.calendar.opens}–{clock.calendar.closes}{" "}
              {clock.calendar.timezone}
              {clock.calendar.holidays.map((holiday) => (
                <span key={holiday.day}>
                  {" "}
                  · {holiday.name} ({holiday.day})
                </span>
              ))}
            </p>
          )
        )}
      </div>
      <p className="text-sm">
        <span className="text-muted-foreground">
          {clock.state === "breached" ? "Owner at the deadline" : "Owner"}:{" "}
        </span>
        {owner || "Unassigned"}
      </p>
      {clock.reply && (
        <p className="text-sm">
          Replied by {clock.reply.author ?? "Unknown"} at {formatDateTime(clock.reply.at)}
        </p>
      )}
      {clock.handover && (
        <p className="text-sm" data-testid="sla-handover">
          Handed over from {clock.handover.from_name ?? "no one"}{" "}
          {clock.handover.to_name ? `to ${clock.handover.to_name}` : "and left unassigned"} for
          leave cover at {formatDateTime(clock.handover.at)},{" "}
          {formatExplainedMinutes(clock.handover.minutes_left)} business time before the deadline.{" "}
          {clock.handover.inherited_late && <Badge tone="warning">Inherited late</Badge>}
        </p>
      )}
      {clock.source === "live" && (
        <p className="text-xs text-muted-foreground">{"Worked out with today's SLA settings."}</p>
      )}
      {recordedLate && <p className="text-xs text-muted-foreground">Recorded late.</p>}
    </section>
  );
}

export function SlaWhy({ ticketId }: { ticketId: string }) {
  const { user, perms } = useCurrentUser();
  const allowed = hasAction(user, "reports", perms.viewReports);
  const [open, setOpen] = useState(false);
  const explanation = useSlaExplanation(ticketId, allowed && open);

  if (!allowed) return null;
  const forbidden = explanation.error instanceof ApiError && explanation.error.status === 403;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="text-xs font-medium text-primary hover:underline"
      >
        Why?
      </button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title="Why this SLA?"
        className="sm:max-w-xl"
      >
        {explanation.isPending ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : explanation.isError ? (
          <p role="alert" className="text-sm text-danger">
            {forbidden
              ? "You don't have access to SLA reports."
              : explanation.error instanceof ApiError
                ? explanation.error.userMessage
                : "Could not load the SLA explanation."}
          </p>
        ) : explanation.data ? (
          <div className="space-y-4">
            <ClockExplanation title="First reply" clock={explanation.data.first_reply} />
            <ClockExplanation title="Resolution" clock={explanation.data.resolve} />
          </div>
        ) : null}
      </Dialog>
    </>
  );
}

const BAR = {
  on_track: "bg-primary",
  close: "bg-warning",
  breached: "bg-danger",
  met: "bg-success",
  no_reply: "bg-border-strong",
} as const;

function ClockRow({
  label,
  clock,
  paused,
}: {
  label: string;
  clock: TicketSla["first_reply"];
  paused: boolean;
}) {
  // A stopped clock (met, or resolved without a reply) is never "overdue".
  const stopped = clock.state === "met" || clock.state === "no_reply";
  const breached = clock.state === "breached" || (!stopped && clock.minutes_left < 0);
  const state = breached ? "breached" : clock.state;
  const used = stopped
    ? 1
    : Math.min(1, Math.max(0, 1 - clock.minutes_left / Math.max(1, clock.target_minutes)));
  const text =
    clock.state === "met"
      ? "Met"
      : clock.state === "no_reply"
        ? "Closed without reply"
        : breached
          ? `Overdue ${formatMinutes(clock.minutes_left)}`
          : `${formatMinutes(clock.minutes_left)} left`;
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2 text-sm">
        <span className="font-medium text-foreground-2">{label}</span>
        <span
          className={
            breached
              ? "font-semibold text-danger"
              : state === "close"
                ? "font-semibold text-warning"
                : "text-muted-foreground"
          }
        >
          {paused && !stopped ? "Paused" : text}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={`${label} time used`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(used * 100)}
        className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface-3"
      >
        <div
          className={`h-full rounded-full transition-[width] ${BAR[state]} ${paused ? "opacity-40" : ""}`}
          style={{ width: `${Math.max(used * 100, 3)}%` }}
        />
      </div>
      <p className="mt-1 text-[11px] text-subtle-foreground">
        Target {formatMinutes(clock.target_minutes)}
        {!stopped && ` · due ${formatDateTime(clock.due_at)}`}
      </p>
    </div>
  );
}

/** Sidebar panel: both clocks with a progress bar each. */
export function SlaPanel({ sla }: { sla?: TicketSla | null }) {
  if (!sla) {
    return <p className="text-sm text-muted-foreground">No SLA applies to this ticket.</p>;
  }
  return (
    <div className="space-y-4">
      <ClockRow label="First reply" clock={sla.first_reply} paused={sla.paused} />
      <ClockRow label="Resolution" clock={sla.resolve} paused={sla.paused} />
      {sla.paused && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <PauseCircle className="size-3.5" aria-hidden /> Paused outside business hours or on a
          holiday.
        </p>
      )}
      {sla.policy && <p className="text-xs text-muted-foreground">Policy: {sla.policy}</p>}
    </div>
  );
}
