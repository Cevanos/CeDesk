"use client";

import { Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Dialog } from "@/components/ui/overlay";
import { Button, Card } from "@/components/ui/primitives";
import { SlaHolidays } from "@/components/workspace/sla-holidays";
import { DAYS, SlaHoursEditor } from "@/components/workspace/sla-hours-editor";
import { useDeleteExtraCalendar } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { SlaExtraCalendar } from "@/lib/api/types";

export const MAX_EXTRA_CALENDARS = 10;

/** "Mon, Tue · 09:00–18:00 (Asia/Kolkata)" or "Open 24/7". */
export function hoursSummary(
  c: Pick<SlaExtraCalendar, "days" | "opens" | "closes" | "always_open" | "timezone">,
) {
  if (c.always_open) return `Open 24/7 (${c.timezone})`;
  const days = [...c.days]
    .sort((a, b) => a - b)
    .map((d) => DAYS[d - 1] ?? String(d))
    .join(", ");
  return `${days} · ${c.opens.slice(0, 5)}–${c.closes.slice(0, 5)} (${c.timezone})`;
}

/** "Used by: Phone, VIP" or "Not used". */
export function usedBy(names: string[]) {
  return names.length ? `Used by: ${names.join(", ")}` : "Not used";
}

export function SlaCalendars({
  calendars,
  canEdit,
}: {
  calendars: SlaExtraCalendar[];
  canEdit: boolean;
}) {
  const del = useDeleteExtraCalendar();
  const { ask, dialog } = useConfirm();
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const current = calendars.find((c) => c.id === editing);
  const full = calendars.length >= MAX_EXTRA_CALENDARS;

  if (!canEdit && calendars.length === 0) return null;

  return (
    <section aria-labelledby="sla-calendars">
      {dialog}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="sla-calendars" className="text-base font-semibold">
            Extra calendars
          </h2>
          <p className="mt-1 max-w-xl text-sm text-muted-foreground">
            Other business hours a policy can follow, such as weekend support. A policy with no
            calendar uses the Default one above.
          </p>
        </div>
        {canEdit && (
          <Button
            size="sm"
            variant="outline"
            disabled={full}
            title={full ? `At most ${MAX_EXTRA_CALENDARS} extra calendars.` : undefined}
            onClick={() => setEditing("new")}
          >
            <Plus className="size-3.5" /> Add calendar
          </Button>
        )}
      </div>

      {calendars.length === 0 ? (
        <p className="mt-3 text-sm text-muted-foreground">No extra calendars.</p>
      ) : (
        <Card className="mt-3 overflow-hidden">
          <ul className="divide-y divide-border">
            {calendars.map((c) => {
              const inUse = c.used_by_policies.length > 0;
              return (
                <li key={c.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="font-medium">{c.name}</p>
                    <p className="text-xs text-muted-foreground">{hoursSummary(c)}</p>
                    <p className="text-xs text-muted-foreground">{usedBy(c.used_by_policies)}</p>
                  </div>
                  {canEdit && (
                    <>
                      <Button size="sm" variant="outline" onClick={() => setEditing(c.id)}>
                        <Pencil className="size-3.5" /> Edit
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label={`Delete ${c.name}`}
                        disabled={inUse || del.isPending}
                        title={inUse ? "Change the policies that use it first." : undefined}
                        onClick={() =>
                          ask({
                            title: "Delete this calendar?",
                            message: "Its hours and holidays are removed.",
                            detail: c.name,
                            confirmLabel: "Delete",
                            run: () =>
                              del.mutateAsync(c.id).then(
                                () => toast.success("Calendar deleted"),
                                (e) =>
                                  toast.error(
                                    e instanceof ApiError ? e.userMessage : "Couldn't delete it",
                                  ),
                              ),
                          })
                        }
                      >
                        <Trash2 className="size-3.5" /> Delete
                      </Button>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      )}

      <Dialog
        open={editing !== null && (editing === "new" || !!current)}
        onClose={() => setEditing(null)}
        title={editing === "new" ? "Add calendar" : "Edit calendar"}
        className="sm:max-w-xl"
      >
        {editing === "new" && (
          <SlaHoursEditor
            key="new"
            canEdit
            calendar={{
              timezone: "UTC",
              days: [1, 2, 3, 4, 5],
              opens: "09:00",
              closes: "18:00",
              always_open: false,
            }}
            extra={{ name: "" }}
            onSaved={() => setEditing(null)}
            onCancel={() => setEditing(null)}
          />
        )}
        {current && (
          <div className="space-y-5">
            <SlaHoursEditor
              key={current.id + JSON.stringify([current.days, current.opens, current.closes])}
              canEdit
              calendar={current}
              extra={{ id: current.id, name: current.name }}
              onSaved={() => setEditing(null)}
              onCancel={() => setEditing(null)}
            />
            <div className="border-t border-border pt-4">
              <SlaHolidays holidays={current.holidays} canEdit calendarId={current.id} />
            </div>
          </div>
        )}
      </Dialog>
    </section>
  );
}
