"use client";

import { Lock } from "lucide-react";
import type * as React from "react";

import { Input } from "@/components/ui/primitives";
import { useCanManageAi } from "@/hooks/ai/feature";
import { aiError } from "@/lib/ai";
import type { AutonomyKind } from "@/lib/api/ai-types";

export const KIND_LABELS: Record<AutonomyKind, string> = {
  reply: "Send replies",
  note: "Add internal notes",
  tag: "Add tags",
  priority: "Set priority",
  type: "Set ticket type",
  fields: "Fill in fields",
  route: "Route to a team",
  assign: "Assign to an agent",
  pending: "Set to Pending",
  close: "Close tickets",
  merge: "Merge duplicates",
  refund: "Issue refunds",
};

export const kindLabel = (k: string) => KIND_LABELS[k as AutonomyKind] ?? k;

export const LEVEL_LABELS = {
  off: "Off",
  suggest: "Suggest",
  ask_first: "Ask first",
  automatic: "Automatic",
} as const;

/** The short note shown above controls that only `manage_ai` may change. */
export function ManageNote() {
  const can = useCanManageAi();
  if (can) return null;
  return (
    <p
      role="note"
      className="mb-3 flex items-center gap-2 rounded-lg bg-surface-2 px-3 py-2 text-xs text-muted-foreground"
    >
      <Lock className="size-3.5 shrink-0" aria-hidden />
      You need the Manage AI right to change these settings.
    </p>
  );
}

export function ErrorLine({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p role="alert" className="text-xs text-danger">
      {aiError(error)}
    </p>
  );
}

export function today(offsetDays = 0): string {
  const d = new Date(Date.now() + offsetDays * 86_400_000);
  return d.toISOString().slice(0, 10);
}

/** From / to date inputs (YYYY-MM-DD). */
export function RangeInputs({
  from,
  to,
  onChange,
}: {
  from: string;
  to: string;
  onChange: (r: { from: string; to: string }) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <div className="flex items-center gap-2">
        <span className="text-muted-foreground">From</span>
        <Input
          type="date"
          aria-label="From date"
          value={from}
          max={to}
          onChange={(e) => onChange({ from: e.target.value, to })}
          className="h-9 w-40"
        />
      </div>
      <div className="flex items-center gap-2">
        <span className="text-muted-foreground">To</span>
        <Input
          type="date"
          aria-label="To date"
          value={to}
          min={from}
          onChange={(e) => onChange({ from, to: e.target.value })}
          className="h-9 w-40"
        />
      </div>
    </div>
  );
}

/** A switch with a title and one line of help. */
export function ToggleRow({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-3">
      {children}
      <div className="min-w-0">
        <p className="text-sm font-medium">{title}</p>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
    </div>
  );
}
