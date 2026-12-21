"use client";

import { Ban, ListChecks, ShieldAlert, Siren, Undo2 } from "lucide-react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button } from "@/components/ui/primitives";
import { useAiFeature } from "@/hooks/ai/feature";
import {
  useClearEscalation,
  useMarkSpam,
  useNotSpam,
  useRedact,
  useTicketTriage,
} from "@/hooks/ai/triage";
import { useCurrentUser } from "@/hooks/use-auth";
import { ApiError } from "@/lib/api/client";
import type { TriageRun } from "@/lib/api/triage-types";
import type { Ticket } from "@/lib/api/types";
import { escalationLabel, humanizeKey, sensitiveLabel, spamKindLabel } from "@/lib/triage";

/** A 409 means someone else got there first: say so instead of showing an error. */
export function actionError(e: unknown): string {
  if (e instanceof ApiError && e.status === 409) return "Already done by someone else.";
  if (e instanceof ApiError && e.status === 403) return "You don't have the right to do that.";
  return e instanceof ApiError ? e.userMessage : "Something went wrong. Try again.";
}

/**
 * What needs a person's attention on this ticket: escalation, spam, sensitive words and what the
 * customer still has to tell us. The escalation and spam parts come from the ticket's own fields
 * and the people's buttons work without Cevanos; only the AI's suggestions need the feature.
 */
export function TicketAttention({ ticket }: { ticket: Ticket }) {
  const { perms } = useCurrentUser();
  const ai = useAiFeature("triage");
  const triage = useTicketTriage(ticket.id, true);
  const clear = useClearEscalation(ticket.id);
  const mark = useMarkSpam(ticket.id);
  const notSpam = useNotSpam(ticket.id);
  const redact = useRedact();
  const { ask, dialog } = useConfirm();

  const t = triage.data;
  const showTriage = Boolean(t && t.visible);
  const run: TriageRun | null = showTriage ? (t?.latest ?? null) : null;

  const escalated = Boolean(ticket.escalated_at);
  const reasons = ticket.escalation_reasons ?? [];
  const spamState = ticket.spam_state ?? "none";
  const suspected = spamState === "suspected" && ai.usable;
  const confirmed = spamState === "confirmed";
  const sensitive = run?.sensitive ?? [];
  const missing = run?.missing_info ?? [];
  const evidence = run?.escalation?.evidence ?? [];

  if (!escalated && !suspected && !confirmed && sensitive.length === 0 && missing.length === 0) {
    return null;
  }

  const canClear = perms.assignOthers;
  const canSpam = perms.reply;
  const canRedact = perms.editTicket;

  const onClear = () =>
    ask({
      title: "Clear the escalation?",
      message: "Supervisors were told. The AI won't raise the same reason again on this ticket.",
      confirmLabel: "Clear escalation",
      tone: "warning",
      run: () =>
        clear
          .mutateAsync()
          .then(() => void toast.success("Escalation cleared"))
          .catch((e) => void toast.error(actionError(e))),
    });

  const undoSpam = () =>
    notSpam.mutate(undefined, {
      onSuccess: () => toast.success("Marked as not spam"),
      onError: (e) => toast.error(actionError(e)),
    });

  const onMark = () =>
    mark.mutate(undefined, {
      onSuccess: () =>
        toast.success("Marked as spam. It is resolved and hidden from the list.", {
          action: { label: "Undo", onClick: undoSpam },
        }),
      onError: (e) => toast.error(actionError(e)),
    });

  const onRedact = (messageId: string, kind: string) =>
    ask({
      title: "Remove this from the message?",
      message: `The ${sensitiveLabel(kind).toLowerCase()} is replaced for good and can't be brought back. Stored translations of this message are deleted.`,
      confirmLabel: "Remove it",
      run: () =>
        redact
          .mutateAsync({ messageId, kind })
          .then(() => void toast.success("Removed"))
          .catch((e) => void toast.error(actionError(e))),
    });

  return (
    <div className="space-y-2" aria-label="Needs attention">
      {escalated && (
        <section
          role="alert"
          className="rounded-xl border border-danger/30 bg-danger-soft p-3 text-sm text-danger"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Siren className="size-4 shrink-0" aria-hidden />
            <strong className="font-semibold">Escalated</strong>
            {reasons.map((r) => (
              <Badge key={r} tone="solidDanger">
                {escalationLabel(r)}
              </Badge>
            ))}
            {canClear && (
              <Button
                size="sm"
                variant="outline"
                className="ml-auto"
                loading={clear.isPending}
                onClick={onClear}
              >
                Clear escalation
              </Button>
            )}
          </div>
          {evidence.length > 0 && (
            <p className="mt-1.5 text-xs">Why: {evidence.map((q) => `“${q}”`).join(", ")}</p>
          )}
        </section>
      )}

      {suspected && (
        <section
          aria-label="Possible spam"
          className="rounded-xl border border-warning/30 bg-warning-soft p-3 text-sm text-warning"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Ban className="size-4 shrink-0" aria-hidden />
            <strong className="font-semibold">AI thinks this may be spam</strong>
            <Badge tone="warning">{spamKindLabel(ticket.spam_kind ?? run?.spam?.kind)}</Badge>
            {canSpam && (
              <span className="ml-auto flex gap-1.5">
                <Button size="sm" variant="outline" loading={mark.isPending} onClick={onMark}>
                  Mark as spam
                </Button>
                <Button size="sm" variant="ghost" loading={notSpam.isPending} onClick={undoSpam}>
                  Not spam
                </Button>
              </span>
            )}
          </div>
          {run?.spam?.reason && <p className="mt-1.5 text-xs">{run.spam.reason}</p>}
          <p className="mt-1 text-xs opacity-80">Nothing changes until a person clicks.</p>
        </section>
      )}

      {confirmed && (
        <section
          aria-label="Marked as spam"
          className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-surface-2 p-3 text-sm text-muted-foreground"
        >
          <Ban className="size-4 shrink-0" aria-hidden />
          <strong className="font-semibold text-foreground">Marked as spam</strong>
          <span>It was resolved quietly and is hidden from the list.</span>
          {canSpam && (
            <Button
              size="sm"
              variant="outline"
              className="ml-auto"
              loading={notSpam.isPending}
              onClick={undoSpam}
            >
              <Undo2 className="size-3.5" aria-hidden /> Not spam
            </Button>
          )}
        </section>
      )}

      {sensitive.length > 0 && (
        <section
          aria-label="Sensitive data"
          className="rounded-xl border border-warning/30 bg-warning-soft p-3 text-sm text-warning"
        >
          <div className="flex items-center gap-2">
            <ShieldAlert className="size-4 shrink-0" aria-hidden />
            <strong className="font-semibold">Sensitive data in this ticket</strong>
          </div>
          <ul className="mt-1.5 space-y-1">
            {sensitive.map((s, i) => (
              <li
                key={`${s.message_id}-${s.kind}-${i}`}
                className="flex flex-wrap items-center gap-2"
              >
                <span>This message contains {sensitiveLabel(s.kind).toLowerCase()}.</span>
                {canRedact && s.source === "pattern" && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="ml-auto"
                    loading={redact.isPending}
                    onClick={() => onRedact(s.message_id, s.kind)}
                  >
                    Remove it
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {missing.length > 0 && (
        <section aria-label="Missing information" className="rounded-xl border border-border p-3">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <ListChecks className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            Still needed from the customer
          </div>
          <ul className="mt-1.5 space-y-1 text-sm">
            {missing.map((m) => (
              <li key={m.item} className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-medium">{humanizeKey(m.item)}</span>
                <span className="text-xs text-muted-foreground">
                  {m.source === "rule" ? "usual for this request" : (m.why ?? "")}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
      {dialog}
    </div>
  );
}
