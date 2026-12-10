"use client";

import { isAiBlocked } from "@/lib/ai";
import type { AutonomyLevel, AutonomyRow, TrackRecord } from "@/lib/api/ai-types";
import { AUTONOMY_LEVELS } from "@/lib/api/ai-types";
import { ApiError } from "@/lib/api/client";

export const levelIndex = (l: AutonomyLevel) => AUTONOMY_LEVELS.indexOf(l);

/** An edit clash (If-Match): a 409/412 that is not one of the workspace-level AI conditions. */
export function isEditClash(e: unknown): boolean {
  return e instanceof ApiError && (e.status === 409 || e.status === 412) && !isAiBlocked(e);
}

export const CLASH_TEXT = "Changed elsewhere, reloaded. Check the values and try again.";

/** Levels the dropdown offers: up to `max_level`. Raising needs `manage_ai` (lowering always works). */
export function levelOptions(row: AutonomyRow, canRaise: boolean) {
  const cur = levelIndex(row.level);
  const max = levelIndex(row.max_level);
  return AUTONOMY_LEVELS.slice(0, (max < 0 ? AUTONOMY_LEVELS.length - 1 : max) + 1).map((l) => ({
    value: l,
    disabled: !canRaise && levelIndex(l) > cur,
  }));
}

const SEGMENTS = [
  ["unchanged", "Unchanged", "bg-success"],
  ["edited", "Edited", "bg-warning"],
  ["rejected", "Rejected", "bg-danger"],
  ["expired", "Expired", "bg-surface-3"],
  ["undone", "Undone", "bg-info"],
] as const;

/** Segment percentages from a track record (the API's ready-made % win, else counts / proposed). */
export function trackSegments(t: TrackRecord | undefined) {
  if (!t) return [];
  const total = t.proposed ?? SEGMENTS.reduce((n, [k]) => n + (t[k] ?? 0), 0);
  return SEGMENTS.map(([k, label, color]) => {
    const pct = t[`${k}_pct` as keyof TrackRecord] as number | undefined;
    const value = pct ?? (total > 0 ? ((t[k] ?? 0) / total) * 100 : 0);
    return { key: k, label, color, pct: Math.max(0, Math.min(100, value)) };
  }).filter((s) => s.pct > 0);
}

export function TrackBar({ record }: { record?: TrackRecord }) {
  const segs = trackSegments(record);
  if (!record || segs.length === 0) {
    return <span className="text-xs text-muted-foreground">No history yet</span>;
  }
  const label = segs.map((s) => `${s.label} ${Math.round(s.pct)}%`).join(", ");
  return (
    <div className="w-40" title={label}>
      <div
        role="img"
        aria-label={`Last 90 days: ${label}`}
        className="flex h-2.5 overflow-hidden rounded-full bg-surface-3"
      >
        {segs.map((s) => (
          <span key={s.key} className={s.color} style={{ width: `${s.pct}%` }} />
        ))}
      </div>
      <p className="mt-1 text-[11px] text-muted-foreground tabular-nums">
        {record.proposed ?? 0} proposed
      </p>
    </div>
  );
}
