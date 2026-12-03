"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { Dialog } from "@/components/ui/overlay";
import { Button, Input } from "@/components/ui/primitives";
import { useSplitTicket } from "@/hooks/use-inbox-tools";
import { useAgents } from "@/hooks/workspace/agents";
import { apiMessage } from "@/lib/api/messages";
import type { Message, Ticket } from "@/lib/api/types";

/** Customer messages: kind "customer" (or, for older data, a message with no author). */
export function isCustomerMessage(m: Message): boolean {
  return (
    m.kind === "customer" ||
    (m.kind !== "ai" && m.kind !== "note" && m.kind !== "system" && m.author_member_id === null)
  );
}

/** System lines can't be picked. */
export const canPick = (m: Message) => m.kind !== "system";

/**
 * Whether to offer "Split ticket" at all. The server answers 409 for live chat, demo, merged
 * tickets; hiding them here saves a dead end.
 */
export function splitAllowed(
  ticket: Pick<Ticket, "source" | "merged_into_id" | "channel">,
  rights: boolean,
): boolean {
  if (!rights) return false;
  if (ticket.source === "demo" || ticket.merged_into_id) return false;
  if ((ticket.channel ?? "").toLowerCase() === "chat") return false;
  return true;
}

/**
 * Why "Split" is disabled, or null when it is fine. `moreOlder` means older messages are not
 * loaded, so the "ticket keeps a customer message" rule can't be checked here (the server does).
 */
export function splitProblem(
  all: Message[],
  picked: Set<string>,
  moreOlder: boolean,
): string | null {
  if (picked.size === 0) return "Pick at least one message.";
  if (picked.size > 200) return "Pick at most 200 messages.";
  const chosen = all.filter((m) => picked.has(m.id));
  if (!chosen.some(isCustomerMessage)) return "Pick at least one customer message.";
  if (!moreOlder && !all.some((m) => !picked.has(m.id) && isCustomerMessage(m)))
    return "This ticket must keep at least one customer message.";
  return null;
}

/** Message ids from `id` to the end of the thread (system lines left out). */
export function fromHere(all: Message[], id: string): string[] {
  const i = all.findIndex((m) => m.id === id);
  return i < 0
    ? []
    : all
        .slice(i)
        .filter(canPick)
        .map((m) => m.id);
}

export function SplitBar({
  ticket,
  messages,
  picked,
  moreOlder,
  onCancel,
}: {
  ticket: Ticket;
  messages: Message[];
  picked: Set<string>;
  moreOlder: boolean;
  onCancel: () => void;
}) {
  const [open, setOpen] = useState(false);
  const problem = splitProblem(messages, picked, moreOlder);
  return (
    <div
      role="region"
      aria-label="Split ticket"
      className="sticky top-2 z-20 flex flex-wrap items-center gap-2 rounded-xl border border-primary/30 bg-surface px-3 py-2 shadow-pop"
    >
      <span className="text-sm font-medium" aria-live="polite">
        {picked.size} selected
      </span>
      <span className="min-w-0 flex-1 text-xs text-muted-foreground">
        {problem ?? "Tick the messages to move to a new ticket."}
      </span>
      <Button variant="outline" size="sm" onClick={onCancel}>
        Cancel
      </Button>
      <Button
        size="sm"
        disabled={!!problem}
        title={problem ?? undefined}
        onClick={() => setOpen(true)}
      >
        Split
      </Button>
      {open && (
        <SplitDialog ticket={ticket} messageIds={[...picked]} onClose={() => setOpen(false)} />
      )}
    </div>
  );
}

function SplitDialog({
  ticket,
  messageIds,
  onClose,
}: {
  ticket: Ticket;
  messageIds: string[];
  onClose: () => void;
}) {
  const router = useRouter();
  const split = useSplitTicket(ticket.id);
  const agents = useAgents();
  const defaultSubject = `Split from ${ticket.label}: ${ticket.subject}`;
  const [subject, setSubject] = useState(defaultSubject);
  // "same": leave assignee_id out (the source's assignee, else routed). "route": null.
  const [assignee, setAssignee] = useState<string>("same");
  const [error, setError] = useState<string | null>(null);
  const n = messageIds.length;
  const people = (agents.data ?? []).filter(
    (a) => a.assignable ?? (a.is_active !== false && a.role !== "light_agent"),
  );

  return (
    <Dialog
      open
      onClose={onClose}
      title="Split ticket"
      description={`${n} ${n === 1 ? "message" : "messages"} will move to a new ticket. The customer won't be notified.`}
    >
      <form
        noValidate
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          setError(null);
          const trimmed = subject.trim();
          split.mutate(
            {
              message_ids: messageIds,
              ...(trimmed && trimmed !== defaultSubject ? { subject: trimmed } : {}),
              ...(assignee === "same"
                ? {}
                : { assignee_id: assignee === "route" ? null : assignee }),
            },
            {
              onSuccess: (r) => {
                toast.success(
                  `Created ${r.label} with ${r.moved} ${r.moved === 1 ? "message" : "messages"}`,
                );
                onClose();
                router.push(`/tickets/${encodeURIComponent(r.ticket_id)}`);
              },
              onError: (err) => setError(apiMessage(err)),
            },
          );
        }}
      >
        <div className="block space-y-1 text-sm">
          <label htmlFor="split-subject" className="font-medium">
            Subject
          </label>
          <Input
            id="split-subject"
            value={subject}
            maxLength={200}
            onChange={(e) => setSubject(e.target.value)}
          />
        </div>
        <div className="block space-y-1 text-sm">
          <label htmlFor="split-assignee" className="font-medium">
            Assignee
          </label>
          <select
            id="split-assignee"
            value={assignee}
            onChange={(e) => setAssignee(e.target.value)}
            className="h-9 w-full rounded-lg border border-border bg-surface px-2 text-sm"
          >
            <option value="same">Same assignee as this ticket</option>
            <option value="route">Route it automatically</option>
            {people.map((a) => (
              <option key={a.member_id} value={a.member_id}>
                {a.name}
              </option>
            ))}
          </select>
        </div>
        {error && (
          <p
            role="alert"
            className="rounded-lg border border-danger/25 bg-danger-soft px-3 py-2 text-sm text-danger"
          >
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={split.isPending}>
            Split
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
