"use client";

import { AlertTriangle, Clock, Pencil, Send, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button, Textarea } from "@/components/ui/primitives";
import {
  useCancelScheduledReply,
  useEditScheduledReply,
  useScheduledReplies,
  useSendScheduledNow,
} from "@/hooks/use-scheduled-replies";
import type { ScheduledReply } from "@/lib/api/types";
import { formatWhen, sendAtError, toLocalInput } from "@/lib/schedule";
import { cn } from "@/lib/utils";

/** "Held: the customer replied" from the API's `reason`. */
function heldText(reason: string | null): string {
  const r = (reason ?? "").toLowerCase();
  if (r.includes("customer")) return "Held: the customer replied";
  if (r.includes("resolved")) return "Held: the ticket was resolved";
  return "Held";
}

function Row({ item, ticketId }: { item: ScheduledReply; ticketId: string }) {
  const edit = useEditScheduledReply(ticketId);
  const cancel = useCancelScheduledReply(ticketId);
  const sendNow = useSendScheduledNow(ticketId);
  const returned = item.status === "returned";
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(item.body);
  const [when, setWhen] = useState(() => toLocalInput(new Date(item.send_at)));
  const busy = edit.isPending || cancel.isPending || sendNow.isPending;

  const at = new Date(when);
  // A returned reply must get a new time; a waiting one may keep its own.
  const changed = at.valueOf() !== new Date(item.send_at).valueOf();
  const whenError = changed || returned ? sendAtError(at) : null;

  const save = () => {
    if (whenError) {
      toast.error(whenError);
      return;
    }
    if (!text.trim() && item.attachment_ids.length === 0) return;
    edit.mutate(
      {
        id: item.id,
        ...(text !== item.body ? { body: text.trim() } : {}),
        ...(changed || returned ? { send_at: at.toISOString() } : {}),
      },
      {
        onSuccess: () => {
          setEditing(false);
          toast.success(returned ? "Reply rescheduled" : "Scheduled reply updated");
        },
      },
    );
  };

  return (
    <li
      data-testid="scheduled-reply"
      className={cn(
        "rounded-xl border border-dashed p-3 text-sm",
        returned
          ? "border-warning/40 bg-warning-soft/50"
          : "border-border-strong bg-surface-2/60 text-foreground-2",
      )}
    >
      <div className="flex items-center gap-1.5 text-xs font-medium">
        {returned ? (
          <AlertTriangle className="size-3.5 text-warning" aria-hidden />
        ) : (
          <Clock className="size-3.5 text-muted-foreground" aria-hidden />
        )}
        <span className={returned ? "text-warning" : "text-muted-foreground"}>
          {returned ? heldText(item.reason) : `Scheduled for ${formatWhen(item.send_at)}`}
        </span>
        <span className="text-subtle-foreground">· {item.author_name}</span>
      </div>
      {editing ? (
        <div className="mt-2 space-y-2">
          <Textarea
            aria-label="Scheduled reply text"
            value={text}
            rows={3}
            maxLength={50000}
            onChange={(e) => setText(e.target.value)}
          />
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            {returned ? "New time" : "Send at"}
            <input
              type="datetime-local"
              aria-label="Send at"
              value={when}
              onChange={(e) => setWhen(e.target.value)}
              className="h-8 rounded-lg border border-input bg-surface px-2 text-sm text-foreground"
            />
          </label>
          {whenError && (changed || returned) && (
            <p role="alert" className="text-xs text-danger">
              {whenError}
            </p>
          )}
          <div className="flex gap-2">
            <Button size="sm" onClick={save} loading={edit.isPending}>
              {returned ? "Reschedule" : "Save"}
            </Button>
            <Button size="sm" variant="outline" onClick={() => setEditing(false)}>
              Close
            </Button>
          </div>
        </div>
      ) : (
        <>
          {returned && (
            <p className="mt-1 text-xs text-muted-foreground">
              Was set for {formatWhen(item.send_at)}
            </p>
          )}
          <p className="mt-1 line-clamp-3 whitespace-pre-wrap">{item.body}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={busy} onClick={() => setEditing(true)}>
              <Pencil className="size-3.5" /> {returned ? "Edit and reschedule" : "Edit"}
            </Button>
            {!returned && (
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                loading={sendNow.isPending}
                onClick={() =>
                  sendNow.mutate(item.id, { onSuccess: () => toast.success("Reply sent") })
                }
              >
                <Send className="size-3.5" /> Send now
              </Button>
            )}
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              loading={cancel.isPending}
              onClick={() =>
                cancel.mutate(item.id, {
                  onSuccess: () => toast.success("Scheduled reply cancelled"),
                })
              }
            >
              <X className="size-3.5" /> Cancel
            </Button>
          </div>
        </>
      )}
    </li>
  );
}

/** Replies waiting for their time, apart from the real thread. Hidden without the reply right. */
export function ScheduledReplies({ ticketId, canReply }: { ticketId: string; canReply: boolean }) {
  const q = useScheduledReplies(ticketId, canReply);
  const items = q.data ?? [];
  if (!canReply || items.length === 0) return null;
  return (
    <section aria-label="Scheduled replies" className="mb-2">
      <h3 className="mb-1.5 px-1 text-xs font-semibold text-muted-foreground">
        Scheduled ({items.length})
      </h3>
      <ul className="space-y-2">
        {items.map((s) => (
          <Row key={s.id} item={s} ticketId={ticketId} />
        ))}
      </ul>
    </section>
  );
}
