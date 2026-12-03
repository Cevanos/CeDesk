"use client";

import { Plus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Badge, Button } from "@/components/ui/primitives";
import { ScheduleLeaveDialog } from "@/components/workspace/leave-dialog";
import { useEndLeave, useLeaves } from "@/hooks/use-leave";
import type { Leave, LeaveBadge } from "@/lib/api/types";
import { formatDay, lastDay } from "@/lib/schedule";

type Span = Pick<Leave | LeaveBadge, "starts_at" | "ends_at">;

/** "9 Dec" for one day, "9–13 Dec" or "30 Nov – 3 Dec" for a run. */
export function leaveRange(l: Span): string {
  const end = lastDay(l.ends_at);
  const a = new Date(l.starts_at);
  const first = formatDay(l.starts_at);
  const last = formatDay(end.toISOString());
  if (first === last) return first;
  if (a.getMonth() === end.getMonth() && a.getFullYear() === end.getFullYear()) {
    return `${a.getDate()}–${last}`;
  }
  return `${first} – ${last}`;
}

/** The text on the agent card and drawer. */
export function leaveText(l: LeaveBadge): string {
  if (l.status === "scheduled") return `Leave ${leaveRange(l)}`;
  const until = formatDay(lastDay(l.ends_at).toISOString());
  const cover = l.cover_mode !== "none" && l.cover_name ? ` · ${l.cover_name} covers` : "";
  return `On leave until ${until}${cover}`;
}

export const onLeave = (l?: LeaveBadge | null) =>
  !!l && (l.status === "active" || l.status === "activating");

function outcome(l: Leave): string {
  if (l.status === "activating") return "Handing over tickets…";
  const parts = [`${l.moved_count} handed over`, `${l.unassigned_count} unassigned`];
  const text = parts.join(", ");
  return l.failed_count > 0 ? `${text}. ${l.failed_count} could not be handed over.` : text;
}

/** An agent's leaves, with the buttons to plan, cancel or end one. */
export function LeaveSection({
  memberId,
  memberName,
  canPlan,
}: {
  memberId: string;
  memberName: string;
  canPlan: boolean;
}) {
  const leaves = useLeaves(memberId);
  const end = useEndLeave(memberId);
  const [open, setOpen] = useState(false);
  const list = leaves.data ?? [];

  return (
    <div>
      {list.length === 0 && (
        <p className="text-sm text-muted-foreground">
          {leaves.isPending ? "Loading…" : "No leave planned."}
        </p>
      )}
      <ul className="space-y-2">
        {list.map((l) => {
          const going = l.status === "active" || l.status === "activating";
          return (
            <li
              key={l.id}
              data-testid="leave-row"
              className="rounded-xl border border-border bg-surface p-3 text-sm shadow-card"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium">{leaveRange(l)}</span>
                <Badge tone={going ? "warning" : "info"}>{going ? "On leave" : "Scheduled"}</Badge>
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {l.cover_mode === "agent" && l.cover_name
                  ? `${l.cover_name} covers`
                  : l.cover_mode === "team"
                    ? "Split across the team"
                    : "No cover"}
              </p>
              {going && <p className="mt-1 text-xs text-foreground-2">{outcome(l)}</p>}
              {canPlan && (
                <Button
                  size="sm"
                  variant="outline"
                  className="mt-2"
                  loading={end.isPending && end.variables === l.id}
                  disabled={end.isPending}
                  onClick={() =>
                    end.mutate(l.id, {
                      onSuccess: () => toast.success(going ? "Leave ended" : "Leave cancelled"),
                    })
                  }
                >
                  {going ? "End leave now" : "Cancel leave"}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {canPlan && (
        <Button size="sm" variant="outline" className="mt-3" onClick={() => setOpen(true)}>
          <Plus className="size-4" /> Schedule leave
        </Button>
      )}
      <ScheduleLeaveDialog
        memberId={memberId}
        memberName={memberName}
        open={open}
        onClose={() => setOpen(false)}
      />
    </div>
  );
}
