"use client";

import { AlertCircle, Check, CheckCircle2, Loader2, Lock, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { AiGate } from "@/components/ai/gate";
import { TranslateAction, TranslationToggle } from "@/components/ai/translation";
import { TranslateMessage } from "@/components/tickets/ai-assist";
import { FileChip } from "@/components/tickets/message-files";
import { SplitBar, canPick, fromHere } from "@/components/tickets/split";
import { AiBadge } from "@/components/ui/ai";
import { LinkifiedText } from "@/components/ui/linkified-text";
import { Dialog } from "@/components/ui/overlay";
import { Badge, Button, Card, Field, Input } from "@/components/ui/primitives";
import { useAiFeature } from "@/hooks/ai/feature";
import { useCurrentUser } from "@/hooks/use-auth";
import { useAcceptTicket, useOlderMessages, useResendReply } from "@/hooks/use-tickets";
import { ApiError } from "@/lib/api/client";
import type { Delivery, Message, Ticket } from "@/lib/api/types";
import { cn, formatDateTime, initials } from "@/lib/utils";

/** Handover box: shown only when the ticket came from the AI. */
export function HandoverCard({ ticket }: { ticket: Ticket }) {
  const h = ticket.handover;
  if (!h) return null;
  return (
    <Card className="overflow-hidden rounded-2xl border-primary/25 shadow-pop">
      <div className="flex flex-wrap items-center gap-2 border-b border-primary/15 bg-linear-to-r from-primary-soft to-surface px-4 py-3">
        <span className="grid size-6 place-items-center rounded-md bg-primary text-primary-foreground">
          <Sparkles className="size-3.5" />
        </span>
        <span className="text-xs font-bold tracking-wider text-primary-ink uppercase">
          AI handover
        </span>
        <div className="ml-auto flex flex-wrap gap-1.5">
          {ticket.topic && <Badge tone="primary">{ticket.topic}</Badge>}
          {ticket.sentiment && <Badge tone="warning">{ticket.sentiment}</Badge>}
          {ticket.language && <Badge>{ticket.language}</Badge>}
        </div>
      </div>
      <dl className="grid gap-x-4 gap-y-2 p-4 text-sm sm:grid-cols-[8rem_1fr]">
        {Object.entries(h).map(([k, v]) =>
          v == null || v === "" ? null : (
            <div key={k} className="contents">
              <dt className="text-muted-foreground capitalize">{k.replace(/_/g, " ")}</dt>
              <dd className="break-words">
                {typeof v === "object" ? JSON.stringify(v) : String(v)}
              </dd>
            </div>
          ),
        )}
      </dl>
      <AcceptBar ticket={ticket} />
    </Card>
  );
}

/** Accept control for an unaccepted ticket that has no handover box to hold it. */
export function AcceptCard({ ticket }: { ticket: Ticket }) {
  if (ticket.handover || ticket.accepted !== false) return null;
  return (
    <Card className="overflow-hidden rounded-2xl border-primary/25">
      <AcceptBar ticket={ticket} />
    </Card>
  );
}

/** Replies stay locked (409) until an agent accepts the handover; notes still work. */
function AcceptBar({ ticket }: { ticket: Ticket }) {
  const { perms } = useCurrentUser();
  const accept = useAcceptTicket(ticket.id);
  if (ticket.accepted === undefined) return null;
  if (ticket.accepted) {
    return (
      <div className="flex items-center gap-2 border-t border-border px-4 py-3 text-sm text-success">
        <CheckCircle2 className="size-4" aria-hidden /> Accepted
        {ticket.assignee_name && (
          <span className="text-muted-foreground">by {ticket.assignee_name}</span>
        )}
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-3 border-t border-border px-4 py-3">
      <Button
        size="sm"
        loading={accept.isPending}
        disabled={!perms.reply}
        title={perms.reply ? undefined : "Light agents can't accept chats"}
        onClick={() =>
          accept.mutate(undefined, { onSuccess: () => toast.success("Chat accepted") })
        }
      >
        Accept
      </Button>
      <span className="text-xs text-muted-foreground">
        Accept to reply to the customer. You can still leave private notes.
      </span>
    </div>
  );
}

function DeliveryStatus({ delivery, reason }: { delivery: Delivery; reason?: string | null }) {
  if (delivery === "bounced") {
    return (
      <Badge tone="danger" title={reason ?? undefined}>
        Bounced
      </Badge>
    );
  }
  if (delivery === "failed") {
    return (
      <span className="inline-flex items-center gap-1 font-medium text-danger">
        <AlertCircle className="size-3" aria-hidden /> Not delivered
      </span>
    );
  }
  if (delivery === "sent") {
    return (
      <span className="inline-flex items-center gap-1 text-success">
        <Check className="size-3" aria-hidden /> Emailed
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1">
      <Loader2 className="size-3 animate-spin" aria-hidden /> Sending…
    </span>
  );
}

function ResendDialog({
  ticketId,
  message,
  onClose,
}: {
  ticketId: string;
  message: Message;
  onClose: () => void;
}) {
  const original = message.email?.to?.[0] ?? "";
  const [to, setTo] = useState(original);
  const [error, setError] = useState<string | null>(null);
  const resend = useResendReply(ticketId);
  return (
    <Dialog
      open
      onClose={onClose}
      title="Send again"
      description="Try this reply at another address."
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          setError(null);
          const address = to.trim();
          resend.mutate(
            { messageId: message.id, ...(address !== original ? { to: address } : {}) },
            {
              onSuccess: (r) => {
                toast.success(`Sending again to ${r.to.join(", ")}`);
                onClose();
              },
              onError: (e) =>
                setError(
                  e instanceof ApiError ? e.message || e.userMessage : "Couldn't send again.",
                ),
            },
          );
        }}
      >
        <Field label="Email address" htmlFor={`resend-${message.id}`}>
          <Input
            id={`resend-${message.id}`}
            type="email"
            required
            value={to}
            onChange={(e) => setTo(e.target.value)}
          />
        </Field>
        <p className="text-xs text-muted-foreground">
          The customer&apos;s saved email isn&apos;t changed. Edit it on the customer page.
        </p>
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={resend.isPending}>
            Send
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Split selection mode: a checkbox per message and a "From here to the end" shortcut. */
interface Picking {
  picked: Set<string>;
  toggle: (id: string) => void;
  fromHere: (id: string) => void;
}

/**
 * A reply or note on an imported ticket whose author has no CeDesk account: the person was an
 * agent of the old help desk. The import never creates members for them.
 */
export function isHistoricalAuthor(m: Message, imported: boolean) {
  return (
    imported &&
    m.author_member_id === null &&
    !!m.author_name &&
    (m.kind === "agent" || m.kind === "note")
  );
}

function Bubble({
  m,
  mine,
  ticketId,
  imported = false,
  picking,
}: {
  m: Message;
  mine: boolean;
  ticketId: string;
  imported?: boolean;
  picking?: Picking;
}) {
  const [resending, setResending] = useState(false);
  const [showTranslation, setShowTranslation] = useState(false);
  const crossLanguage = useAiFeature("cross_language");
  if (m.kind === "system") {
    // System lines can't be picked, so they get no checkbox.
    return (
      <p className="mx-auto max-w-[92%] py-1 text-center text-xs text-subtle-foreground">
        {m.body}
      </p>
    );
  }
  const ai = m.kind === "ai";
  const note = m.kind === "note";
  // Customers: kind "customer" (or, for older data, a message with no author).
  const customer = m.kind === "customer" || (!ai && !note && m.author_member_id === null);
  const left = customer || ai;
  const avatar = (
    <span
      className={cn(
        "mt-0.5 grid size-8 flex-none place-items-center rounded-full text-[11px] font-bold ring-2 ring-surface",
        ai
          ? "bg-primary-soft text-primary-ink"
          : customer
            ? "bg-surface-3 text-muted-foreground"
            : "bg-primary text-primary-foreground",
      )}
    >
      {ai ? (
        <Sparkles className="size-4" aria-hidden />
      ) : (
        initials(m.author_name ?? (customer ? "C" : "A"))
      )}
    </span>
  );
  const files = m.attachments ?? [];
  // Imported messages only. Information only: replies never use it.
  const recipientLine = m.recipients
    ? (
        [
          ["To", m.recipients.to],
          ["Cc", m.recipients.cc],
          ["Bcc", m.recipients.bcc],
        ] as const
      )
        .filter(([, v]) => v && v.length > 0)
        .map(([k, v]) => `${k}: ${v!.join(", ")}`)
        .join(" · ")
    : "";
  const pickBox = picking && (
    <div className="flex flex-none flex-col items-center gap-1 pt-1.5">
      <input
        type="checkbox"
        className="size-4 accent-[var(--primary)]"
        aria-label={`Select message from ${m.author_name ?? (customer ? "customer" : "agent")}`}
        checked={picking.picked.has(m.id)}
        onChange={() => picking.toggle(m.id)}
      />
    </div>
  );
  return (
    <div className={cn("flex gap-2.5", left ? "justify-start" : "justify-end")}>
      {pickBox}
      {left && avatar}
      <div
        className={cn(
          "max-w-[85%] rounded-2xl border px-4 py-3 shadow-card sm:max-w-[75%]",
          note
            ? "border-note-border bg-note"
            : ai
              ? "rounded-tl-sm border-primary/20 bg-primary-soft/50"
              : customer
                ? "rounded-tl-sm border-border bg-surface"
                : mine
                  ? "rounded-tr-sm border-primary/20 bg-primary-soft"
                  : "rounded-tr-sm border-border bg-surface-2",
        )}
      >
        <div className="mb-1 flex flex-wrap items-center gap-x-2 text-[11px] text-muted-foreground">
          <span className="font-semibold text-foreground-2">
            {m.author_name ?? (ai ? "AI assistant" : customer ? "Customer" : "Agent")}
          </span>
          {ai && <Badge tone="primary">AI</Badge>}
          {isHistoricalAuthor(m, imported) && (
            <Badge title="This person worked in the old help desk and has no CeDesk account">
              Historical author
            </Badge>
          )}
          {m.sent_by_ai && (
            <span title="Sent by AI">
              {m.ai_action_id ? (
                <a
                  href="#ai-actions"
                  aria-label="Sent by AI, see the AI action"
                  className="hover:opacity-80"
                >
                  <AiBadge>Sent by AI</AiBadge>
                </a>
              ) : (
                <AiBadge>Sent by AI</AiBadge>
              )}
            </span>
          )}
          {note && (
            <span className="inline-flex items-center gap-1 font-medium text-warning">
              <Lock className="size-3" /> Private note
            </span>
          )}
          <time dateTime={m.created_at}>{formatDateTime(m.created_at)}</time>
          {m.delivery && !left && (
            <DeliveryStatus delivery={m.delivery} reason={m.delivery_reason} />
          )}
        </div>
        {recipientLine && <p className="mb-1 text-[11px] text-muted-foreground">{recipientLine}</p>}
        {m.body && (
          <p className="text-sm leading-relaxed wrap-break-word whitespace-pre-wrap">
            <LinkifiedText text={showTranslation && m.translation ? m.translation.text : m.body} />
          </p>
        )}
        {m.translation && (
          <TranslationToggle
            from={m.translation.from}
            language={m.translation.language}
            showing={showTranslation}
            onToggle={() => setShowTranslation((v) => !v)}
          />
        )}
        {m.body && !m.translation && (
          <div className="mt-1.5">
            <AiGate feature="cross_language" quiet>
              <TranslateAction ticketId={ticketId} messageId={m.id} />
            </AiGate>
          </div>
        )}
        {m.body && !m.translation && !crossLanguage.usable && <TranslateMessage text={m.body} />}
        {m.delivery === "bounced" && m.delivery_reason && !left && (
          <p className="mt-1 text-xs text-muted-foreground" title={m.delivery_reason}>
            {m.delivery_reason.length > 140
              ? `${m.delivery_reason.slice(0, 137)}…`
              : m.delivery_reason}
          </p>
        )}
        {files.length > 0 && (
          <ul className={cn("flex flex-wrap gap-1.5", m.body && "mt-2.5")} aria-label="Attachments">
            {files.map((f) => (
              <li key={f.id} className="max-w-full">
                <FileChip file={f} />
              </li>
            ))}
          </ul>
        )}
        {!left &&
          (m.kind === "reply" || m.kind === "agent") &&
          (m.delivery === "bounced" || m.delivery === "failed") && (
            <Button className="mt-2" size="sm" variant="ghost" onClick={() => setResending(true)}>
              Send again
            </Button>
          )}
        {resending && (
          <ResendDialog ticketId={ticketId} message={m} onClose={() => setResending(false)} />
        )}
        {picking && (
          <Button className="mt-2" size="sm" variant="ghost" onClick={() => picking.fromHere(m.id)}>
            From here to the end
          </Button>
        )}
      </div>
      {!left && avatar}
    </div>
  );
}

export function Thread({
  ticket,
  myId,
  splitting = false,
  onSplitEnd,
}: {
  ticket: Ticket;
  myId?: string;
  splitting?: boolean;
  onSplitEnd?: () => void;
}) {
  const older = useOlderMessages(ticket.id);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [prepended, setPrepended] = useState<Message[]>([]);
  const [cursor, setCursor] = useState<string | null | undefined>(undefined);

  const nextCursor = cursor === undefined ? ticket.older_messages_cursor : cursor;

  const messages = useMemo(() => {
    const byId = new Map<string, Message>();
    for (const m of [...prepended, ...(ticket.messages ?? [])]) byId.set(m.id, m);
    return [...byId.values()].sort((a, b) => a.created_at.localeCompare(b.created_at));
  }, [prepended, ticket.messages]);

  const picking: Picking | undefined = splitting
    ? {
        picked,
        toggle: (id) =>
          setPicked((p) => {
            const next = new Set(p);
            if (!next.delete(id)) next.add(id);
            return next;
          }),
        fromHere: (id) => setPicked(new Set(fromHere(messages, id))),
      }
    : undefined;
  const endSplit = () => {
    setPicked(new Set());
    onSplitEnd?.();
  };

  const loadOlder = () => {
    if (!nextCursor) return;
    older.mutate(nextCursor, {
      onSuccess: (page) => {
        setPrepended((p) => [...page.messages, ...p]);
        setCursor(page.next_cursor ?? null);
      },
    });
  };

  return (
    <div className="space-y-3">
      {splitting && (
        <SplitBar
          ticket={ticket}
          messages={messages}
          picked={picked}
          moreOlder={!!nextCursor}
          onCancel={endSplit}
        />
      )}
      {nextCursor && (
        <div className="text-center">
          <Button variant="outline" size="sm" onClick={loadOlder} disabled={older.isPending}>
            {older.isPending && <Loader2 className="size-4 animate-spin" />} Load older messages
          </Button>
        </div>
      )}
      {messages.length === 0 && (
        <p className="py-8 text-center text-sm text-muted-foreground">No messages yet.</p>
      )}
      {messages.map((m) => (
        <Bubble
          key={m.id}
          m={m}
          mine={m.author_member_id === myId}
          ticketId={ticket.id}
          imported={!!ticket.source}
          picking={picking && canPick(m) ? picking : undefined}
        />
      ))}
    </div>
  );
}
