"use client";

import { Pencil, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import {
  Muted,
  QueryState,
  fmtMinutes,
  toastError,
  type ExtraProps,
} from "@/components/tickets/extras-shared";
import { useConfirm } from "@/components/ui/confirm";
import { Button, Card, Input } from "@/components/ui/primitives";
import { useCurrentUser } from "@/hooks/use-auth";
import {
  useChangeTime,
  useDeleteTime,
  useLogTime,
  useMyTimer,
  useStartTimer,
  useStopTimer,
  useTimeLog,
  type TimeEntry,
  type Timer,
} from "@/hooks/use-ticket-extras";
import { ApiError } from "@/lib/api/client";
import { bind, fieldError, useFormik, yup } from "@/lib/forms";
import { formatDateTime } from "@/lib/utils";

const timeSchema = yup.object({
  minutes: yup
    .number()
    .transform((v, o) => (o === "" ? undefined : v))
    .typeError("Enter minutes as a number")
    .required("Enter the minutes")
    .min(1, "At least 1 minute")
    .max(1440, "At most 1440 minutes (24 hours)"),
  note: yup.string().max(500),
  billable: yup.boolean(),
});

interface StaleTimer {
  message: string;
  ticketId: string;
  minutes: string;
  retryStart: boolean;
}

function staleTimer(error: unknown, fallbackTicketId: string, retryStart: boolean) {
  if (!(error instanceof ApiError) || error.status !== 409 || error.code !== "TimerStale")
    return null;
  const detail = error.details[0] as unknown as { ticket_id?: string; elapsed_minutes?: string };
  const elapsedMinutes = Number(detail?.elapsed_minutes);
  return {
    message: error.message,
    ticketId: detail?.ticket_id || fallbackTicketId,
    minutes: Number.isFinite(elapsedMinutes) ? String(Math.min(elapsedMinutes, 1440)) : "",
    retryStart,
  } satisfies StaleTimer;
}

function clockText(seconds: number) {
  const parts = [Math.floor(seconds / 3600), Math.floor((seconds % 3600) / 60), seconds % 60];
  return parts.map((part) => String(part).padStart(2, "0")).join(":");
}

function TimerClock({ timer, dataUpdatedAt }: { timer: Timer; dataUpdatedAt: number }) {
  const [seconds, setSeconds] = useState(Math.max(0, Math.floor(timer.elapsed_seconds)));
  useEffect(() => {
    const update = () =>
      setSeconds(
        Math.max(0, Math.floor(timer.elapsed_seconds + (Date.now() - dataUpdatedAt) / 1000)),
      );
    update();
    const interval = window.setInterval(update, 1000);
    return () => window.clearInterval(interval);
  }, [dataUpdatedAt, timer.elapsed_seconds]);
  const text = clockText(seconds);
  return (
    <span
      role="timer"
      aria-label={`Timer running for ${clockText(Math.floor(seconds / 60) * 60)}`}
      aria-live="off"
      className="font-mono text-lg font-semibold tabular-nums"
    >
      {text}
    </span>
  );
}

function StalePrompt({
  stale,
  onCancel,
  onResolved,
}: {
  stale: StaleTimer;
  onCancel: () => void;
  onResolved: () => void;
}) {
  const stop = useStopTimer(stale.ticketId);
  const [minutes, setMinutes] = useState(stale.minutes);
  const value = Math.round(Number(minutes));
  const valid = Number.isFinite(value) && value >= 1 && value <= 1440;
  return (
    <div className="space-y-2 rounded-lg border border-warning/30 bg-warning-soft p-3">
      <p role="alert" className="text-sm">
        {stale.message}
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <label htmlFor="stale-timer-minutes" className="text-xs font-medium text-muted-foreground">
          Minutes to log
          <Input
            id="stale-timer-minutes"
            type="number"
            min={1}
            max={1440}
            value={minutes}
            onChange={(e) => setMinutes(e.target.value)}
            className="mt-1 h-9 w-28"
          />
        </label>
        <Button
          size="sm"
          disabled={!valid}
          loading={stop.isPending}
          onClick={() =>
            stop.mutate({ minutes: value }, { onSuccess: onResolved, onError: toastError })
          }
        >
          Log time
        </Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

export function TimeCard({ ticketId, canEdit }: ExtraProps) {
  const { user, perms } = useCurrentUser();
  const canManage = canEdit && perms.reply;
  const q = useTimeLog(ticketId);
  const myTimer = useMyTimer(canManage);
  const log = useLogTime(ticketId);
  const del = useDeleteTime(ticketId);
  const start = useStartTimer(ticketId);
  const stop = useStopTimer(ticketId);
  const change = useChangeTime(ticketId);
  const { ask, dialog } = useConfirm();
  const [stale, setStale] = useState<StaleTimer | null>(null);
  const [timerNote, setTimerNote] = useState("");
  const [timerBillable, setTimerBillable] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const isAdmin = user?.role === "admin";
  const form = useFormik({
    initialValues: { minutes: "", note: "", billable: false },
    validationSchema: timeSchema,
    onSubmit: (v, { resetForm }) => {
      log.mutate(
        {
          minutes: Math.round(Number(v.minutes)),
          note: v.note.trim() || undefined,
          billable: v.billable,
        },
        {
          onSuccess: () => resetForm({ values: { minutes: "", note: "", billable: v.billable } }),
          onError: toastError,
        },
      );
    },
  });

  const startHere = () => {
    setStale(null);
    start.mutate(undefined, {
      onError: (error) => {
        const prompt = staleTimer(error, myTimer.data?.ticket_id || ticketId, true);
        if (prompt) setStale(prompt);
        else toastError(error);
      },
    });
  };
  const running = q.data
    ? q.data.running
    : myTimer.data?.ticket_id === ticketId
      ? myTimer.data
      : null;
  const runningUpdatedAt = q.data ? q.dataUpdatedAt : myTimer.dataUpdatedAt;
  const otherTimer = myTimer.data?.ticket_id !== ticketId ? myTimer.data : null;

  return (
    <Card className="rounded-2xl p-4 sm:p-5">
      {dialog}
      <div className="mb-3 flex items-center gap-2">
        <h3 className="text-[11px] font-bold tracking-[0.08em] text-muted-foreground uppercase">
          Time
        </h3>
        <span className="h-px flex-1 bg-border" />
        {q.data && (
          <span className="text-xs text-muted-foreground">
            {fmtMinutes(q.data.total_minutes)} total
          </span>
        )}
      </div>
      <QueryState q={q} />
      {q.data && (
        <>
          {canManage && (
            <div className="mb-4 space-y-3 border-b border-border pb-4">
              {stale ? (
                <StalePrompt
                  key={stale.ticketId}
                  stale={stale}
                  onCancel={() => setStale(null)}
                  onResolved={() => {
                    const retry = stale.retryStart;
                    setStale(null);
                    if (retry) startHere();
                  }}
                />
              ) : running ? (
                <>
                  <div className="flex items-center justify-between gap-3">
                    <TimerClock timer={running} dataUpdatedAt={runningUpdatedAt} />
                    <Button
                      size="sm"
                      loading={stop.isPending}
                      onClick={() =>
                        stop.mutate(
                          { note: timerNote.trim() || undefined, billable: timerBillable },
                          {
                            onSuccess: () => {
                              setTimerNote("");
                              setTimerBillable(false);
                            },
                            onError: (error) => {
                              const prompt = staleTimer(error, ticketId, false);
                              if (prompt) setStale(prompt);
                              else toastError(error);
                            },
                          },
                        )
                      }
                    >
                      Stop
                    </Button>
                  </div>
                  <Input
                    value={timerNote}
                    onChange={(e) => setTimerNote(e.target.value)}
                    placeholder="Note (optional)"
                    aria-label="Timer note"
                    maxLength={500}
                    className="h-9"
                  />
                  <Check label="Billable" checked={timerBillable} onChange={setTimerBillable} />
                </>
              ) : (
                <>
                  {otherTimer && (
                    <p className="text-sm text-muted-foreground">
                      Timer running on{" "}
                      <Link
                        href={`/tickets/${encodeURIComponent(otherTimer.ticket_id)}`}
                        className="font-medium text-primary-ink hover:underline"
                      >
                        {otherTimer.ticket_label}
                      </Link>
                      . Starting here stops it.
                    </p>
                  )}
                  <Button size="sm" loading={start.isPending} onClick={startHere}>
                    Start timer
                  </Button>
                </>
              )}
            </div>
          )}
          <div className="mb-2 text-sm">
            <span className="font-semibold">{fmtMinutes(q.data.billable_minutes)}</span>{" "}
            <span className="text-muted-foreground">billable</span>
          </div>
          {q.data.entries.length ? (
            <ul className="space-y-1.5">
              {q.data.entries.map((entry) => {
                const mayEdit =
                  canManage && (isAdmin || (!!entry.member_id && entry.member_id === user?.id));
                if (editing === entry.id)
                  return (
                    <EditEntry
                      key={entry.id}
                      entry={entry}
                      pending={change.isPending}
                      onCancel={() => setEditing(null)}
                      onSave={(values) =>
                        change.mutate(
                          { id: entry.id, ...values },
                          { onSuccess: () => setEditing(null), onError: toastError },
                        )
                      }
                    />
                  );
                return (
                  <li key={entry.id} className="flex items-start gap-1 text-sm">
                    <div className="min-w-0 flex-1">
                      <span className="font-medium">{fmtMinutes(Number(entry.minutes) || 0)}</span>
                      {entry.billable && (
                        <span className="ml-1 text-xs text-success">billable</span>
                      )}
                      {entry.note && <span className="text-muted-foreground"> · {entry.note}</span>}
                      <div className="text-xs text-muted-foreground">
                        {entry.member_name ?? ""}
                        {entry.logged_at && ` ${formatDateTime(entry.logged_at)}`}
                      </div>
                    </div>
                    {mayEdit && (
                      <>
                        <button
                          aria-label="Edit time entry"
                          className="grid size-7 flex-none place-items-center rounded-md text-muted-foreground hover:bg-surface-2 hover:text-foreground"
                          onClick={() => setEditing(entry.id)}
                        >
                          <Pencil className="size-3.5" />
                        </button>
                        <button
                          aria-label="Remove time entry"
                          disabled={del.isPending}
                          className="grid size-7 flex-none place-items-center rounded-md text-muted-foreground hover:bg-surface-2 hover:text-danger"
                          onClick={() =>
                            ask({
                              title: "Remove this time entry?",
                              message: "The logged time is deleted from this ticket.",
                              detail: `${fmtMinutes(Number(entry.minutes) || 0)}${entry.note ? ` · ${entry.note}` : ""}`,
                              confirmLabel: "Remove",
                              run: () => del.mutate(entry.id, { onError: toastError }),
                            })
                          }
                        >
                          <Trash2 className="size-3.5" />
                        </button>
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <Muted>No time logged.</Muted>
          )}
          {canManage && (
            <form className="mt-3 space-y-2" onSubmit={form.handleSubmit} noValidate>
              <div className="flex gap-2">
                <Input
                  type="number"
                  min={1}
                  max={1440}
                  {...bind(form, "minutes")}
                  placeholder="Minutes"
                  aria-label="Minutes"
                  className="h-9 w-24 flex-none"
                />
                <Input
                  {...bind(form, "note")}
                  placeholder="Note (optional)"
                  aria-label="Note"
                  maxLength={500}
                  className="h-9"
                />
              </div>
              {(fieldError(form, "minutes") || fieldError(form, "note")) && (
                <p role="alert" className="text-xs text-danger">
                  {fieldError(form, "minutes") ?? fieldError(form, "note")}
                </p>
              )}
              <div className="flex items-center justify-between gap-2">
                <Check
                  label="Billable"
                  checked={form.values.billable}
                  onChange={(checked) => form.setFieldValue("billable", checked)}
                />
                <Button
                  type="submit"
                  size="sm"
                  disabled={!form.values.minutes}
                  loading={log.isPending}
                >
                  Log time
                </Button>
              </div>
            </form>
          )}
        </>
      )}
    </Card>
  );
}

function Check({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-center gap-2 text-sm">
      <input
        type="checkbox"
        className="size-4 accent-primary"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
  );
}

function EditEntry({
  entry,
  pending,
  onSave,
  onCancel,
}: {
  entry: TimeEntry;
  pending: boolean;
  onSave: (values: { minutes: number; note?: string; billable: boolean }) => void;
  onCancel: () => void;
}) {
  const [minutes, setMinutes] = useState(String(entry.minutes));
  const [note, setNote] = useState(entry.note ?? "");
  const [billable, setBillable] = useState(!!entry.billable);
  const value = Math.round(Number(minutes));
  const valid = Number.isFinite(value) && value >= 1 && value <= 1440;
  return (
    <li className="space-y-2 rounded-lg bg-surface-2 p-2">
      <div className="flex gap-2">
        <Input
          type="number"
          min={1}
          max={1440}
          value={minutes}
          onChange={(e) => setMinutes(e.target.value)}
          aria-label="Minutes"
          className="h-9 w-24 flex-none"
        />
        <Input
          value={note}
          onChange={(e) => setNote(e.target.value)}
          aria-label="Note"
          placeholder="Note (optional)"
          maxLength={500}
          className="h-9"
        />
      </div>
      <div className="flex items-center justify-between gap-2">
        <Check label="Billable" checked={billable} onChange={setBillable} />
        <div className="flex gap-2">
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={!valid}
            loading={pending}
            onClick={() => onSave({ minutes: value, note: note.trim(), billable })}
          >
            Save
          </Button>
        </div>
      </div>
    </li>
  );
}
