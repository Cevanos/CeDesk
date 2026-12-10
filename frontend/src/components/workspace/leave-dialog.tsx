"use client";

import { AlertTriangle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { STATUS_META } from "@/components/layout/user-menu";
import { Dialog } from "@/components/ui/overlay";
import { Button } from "@/components/ui/primitives";
import { useCreateLeave, useLeavePreview } from "@/hooks/use-leave";
import { ApiError } from "@/lib/api/client";
import type { AgentStatus, LeaveCoverMode, LeaveScope } from "@/lib/api/types";
import { formatDay, toDateInput } from "@/lib/schedule";
import { formatDateTime } from "@/lib/utils";
import { cn } from "@/lib/utils";

const DAY = 86_400_000;
const addDays = (iso: string, n: number) =>
  toDateInput(new Date(new Date(`${iso}T12:00:00`).valueOf() + n * DAY));

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-xl border border-border bg-surface p-3 text-center">
      <div className="text-2xl font-semibold tabular-nums">{value}</div>
      <div className="text-[11px] text-muted-foreground">{label}</div>
    </div>
  );
}

const radio = (on: boolean) =>
  cn(
    "flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2 text-sm",
    on ? "border-primary bg-primary-soft" : "border-border bg-surface hover:bg-surface-2",
  );

export function ScheduleLeaveDialog({
  memberId,
  memberName,
  open,
  onClose,
}: {
  memberId: string;
  memberName: string;
  open: boolean;
  onClose: () => void;
}) {
  const today = toDateInput(new Date());
  const [from, setFrom] = useState(today);
  const [to, setTo] = useState(today);
  const [scopeChoice, setScopeChoice] = useState<LeaveScope | null>(null);
  const [mode, setMode] = useState<LeaveCoverMode>("agent");
  const [coverChoice, setCoverChoice] = useState<string | null>(null);
  const create = useCreateLeave(memberId);

  const datesOk = !!from && !!to && from >= today && to >= from && to <= addDays(from, 364);
  const preview = useLeavePreview(memberId, from, to, scopeChoice, open && datesOk);
  const p = preview.data;

  const scope = scopeChoice ?? p?.scope ?? "due";
  const candidates = p?.candidates ?? [];
  const cover = candidates.find((c) => c.member_id === coverChoice) ?? candidates[0];
  const over = mode === "agent" && !!cover && cover.after > cover.capacity;
  const days = p?.days ?? Math.round((new Date(to).valueOf() - new Date(from).valueOf()) / DAY) + 1;

  const dateError =
    !from || !to
      ? "Choose both dates."
      : from < today
        ? "A leave can't start in the past."
        : to < from
          ? "The last day is before the first day."
          : to > addDays(from, 364)
            ? "A leave can be at most 365 days."
            : null;

  const ready =
    datesOk && !!p && !preview.isError && (mode !== "agent" || !!cover) && !create.isPending;

  const submit = () => {
    create.mutate(
      {
        from_date: from,
        to_date: to,
        cover_mode: mode,
        scope,
        ...(mode === "agent" && cover ? { cover_member_id: cover.member_id } : {}),
      },
      {
        onSuccess: () => {
          toast.success("Leave scheduled");
          onClose();
        },
      },
    );
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Schedule leave · ${memberName}`}
      className="sm:max-w-2xl"
    >
      <div className="space-y-5">
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-[13px] font-medium text-foreground-2">
            From
            <input
              type="date"
              value={from}
              min={today}
              onChange={(e) => {
                setFrom(e.target.value);
                if (to < e.target.value) setTo(e.target.value);
              }}
              className="block h-10 rounded-lg border border-input bg-surface px-3 text-sm"
            />
          </label>
          <label className="space-y-1 text-[13px] font-medium text-foreground-2">
            To
            <input
              type="date"
              value={to}
              min={from || today}
              onChange={(e) => setTo(e.target.value)}
              className="block h-10 rounded-lg border border-input bg-surface px-3 text-sm"
            />
          </label>
          {datesOk && (
            <span className="pb-2.5 text-sm text-muted-foreground">
              ({days} {days === 1 ? "day" : "days"})
            </span>
          )}
        </div>
        {dateError && (
          <p role="alert" className="text-xs text-danger">
            {dateError}
          </p>
        )}

        {datesOk && preview.isError && (
          <p role="alert" className="text-sm text-danger">
            {preview.error instanceof ApiError
              ? preview.error.userMessage
              : "Couldn't work out the preview."}
          </p>
        )}

        {p && datesOk && (
          <>
            <div className="grid grid-cols-3 gap-2.5" aria-busy={preview.isFetching}>
              <Stat label="Open now" value={p.total} />
              <Stat label="Due before the leave ends" value={p.due_in_window} />
              <Stat label="Already overdue" value={p.overdue} />
            </div>

            <fieldset className="space-y-2">
              <legend className="mb-1 text-[13px] font-medium text-foreground-2">Hand over</legend>
              <label className={radio(scope === "due")}>
                <input
                  type="radio"
                  name="leave-scope"
                  checked={scope === "due"}
                  onChange={() => setScopeChoice("due")}
                  className="mt-0.5"
                />
                Tickets that need attention ({p.needs_attention})
              </label>
              <label className={radio(scope === "all")}>
                <input
                  type="radio"
                  name="leave-scope"
                  checked={scope === "all"}
                  onChange={() => setScopeChoice("all")}
                  className="mt-0.5"
                />
                All tickets ({p.total})
              </label>
            </fieldset>

            {p.tickets.length > 0 && (
              <section>
                <h3 className="mb-1.5 text-[11px] font-semibold tracking-[0.08em] text-muted-foreground uppercase">
                  Tickets that need cover
                </h3>
                <ul className="divide-y divide-border rounded-xl border border-border text-sm">
                  {p.tickets.map((t) => (
                    <li key={t.id} className="flex items-center justify-between gap-3 px-3 py-2">
                      <span className="min-w-0 truncate">
                        {t.label} · {t.subject}
                      </span>
                      <span className="flex-none text-xs text-muted-foreground">
                        {t.sla_due_at
                          ? new Date(t.sla_due_at) < new Date()
                            ? "Overdue"
                            : `Due ${formatDateTime(t.sla_due_at)}`
                          : t.snoozed_until
                            ? `Snoozed until ${formatDay(t.snoozed_until)}`
                            : ""}
                      </span>
                    </li>
                  ))}
                </ul>
                {p.to_move > p.tickets.length && (
                  <p className="mt-1 text-xs text-muted-foreground">
                    and {p.to_move - p.tickets.length} more
                  </p>
                )}
              </section>
            )}

            <fieldset className="space-y-2">
              <legend className="mb-1 text-[13px] font-medium text-foreground-2">Cover</legend>
              {candidates.map((c) => (
                // The name sits in a nested span, which the rule can't read.
                // eslint-disable-next-line jsx-a11y/label-has-associated-control
                <label key={c.member_id} className={radio(mode === "agent" && cover === c)}>
                  <input
                    type="radio"
                    name="leave-cover"
                    checked={mode === "agent" && cover === c}
                    onChange={() => {
                      setMode("agent");
                      setCoverChoice(c.member_id);
                    }}
                    className="mt-0.5"
                  />
                  <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-3">
                    <span>
                      {c.name} · {STATUS_META[c.status as AgentStatus]?.label ?? c.status}
                    </span>
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {c.open}/{c.capacity} now,{" "}
                      {c.after > c.capacity ? "over after" : `${c.after}/${c.capacity} after`}
                    </span>
                  </span>
                </label>
              ))}
              <label className={radio(mode === "team")}>
                <input
                  type="radio"
                  name="leave-cover"
                  checked={mode === "team"}
                  onChange={() => setMode("team")}
                  className="mt-0.5"
                />
                <span className="flex flex-1 flex-wrap items-center justify-between gap-x-3">
                  Split across the team (by skill and capacity)
                  <span className="text-xs text-muted-foreground">
                    about {p.free_slots} free slots
                  </span>
                </span>
              </label>
              <label className={radio(mode === "none")}>
                <input
                  type="radio"
                  name="leave-cover"
                  checked={mode === "none"}
                  onChange={() => setMode("none")}
                  className="mt-0.5"
                />
                No cover. Only the status changes.
              </label>
              {over && cover && (
                <p
                  role="alert"
                  className="flex items-start gap-2 rounded-lg bg-warning-soft px-3 py-2 text-xs text-warning"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 flex-none" aria-hidden />
                  {cover.name} would be over capacity ({cover.after} of {cover.capacity}). Pick
                  another agent or split across the team.
                </p>
              )}
            </fieldset>

            <p className="text-xs text-muted-foreground">
              This is an estimate. It is worked out again when the leave starts.
            </p>
          </>
        )}

        {datesOk && !p && preview.isPending && (
          <p className="text-sm text-muted-foreground">Loading…</p>
        )}

        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>
            Close
          </Button>
          <Button onClick={submit} loading={create.isPending} disabled={!ready}>
            Schedule leave
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
