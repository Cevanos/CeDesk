"use client";

import { CircleCheck, CircleMinus, CircleX, RefreshCw } from "lucide-react";

import { EmptyState, Button, Card, Skeleton } from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { useOpsStatus } from "@/hooks/workspace/ops";
import { ApiError } from "@/lib/api/client";
import type { OpsCheck } from "@/lib/api/differentiator-types";
import { cn, formatDateTime } from "@/lib/utils";

const TITLE: Record<string, string> = {
  api: "API",
  database: "Database",
  worker: "Worker",
  virus_scanner: "Virus scanner",
  disk_uploads: "Disk: uploaded files",
  disk_database: "Disk: database",
  memory: "Memory",
  cpu: "CPU",
  backup: "Backups",
  version: "Version",
  outbox: "Events",
  cost: "Cost",
};

const MARK = {
  ok: { icon: CircleCheck, cls: "text-success", label: "OK" },
  problem: { icon: CircleX, cls: "text-danger", label: "Problem" },
  skipped: { icon: CircleMinus, cls: "text-subtle-foreground", label: "Skipped" },
} as const;

const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const gb = (b: number) => `${(b / 1024 ** 3).toFixed(1)} GB`;

/** A usage bar from `data`: disks use free/total, memory uses available/total. */
function Bar({ c }: { c: OpsCheck }) {
  const d = c.data ?? {};
  const total = num(d.total_bytes);
  const left = num(d.free_bytes) ?? num(d.available_bytes);
  if (!total || left === null || (c.name !== "memory" && !c.name.startsWith("disk_"))) return null;
  const used = Math.max(0, Math.min(100, Math.round(((total - left) / total) * 100)));
  return (
    <div className="mt-1.5">
      <div
        role="img"
        aria-label={`${used}% used, ${gb(left)} free of ${gb(total)}`}
        className="h-1.5 overflow-hidden rounded-full bg-surface-3"
      >
        <div
          className={cn("h-full rounded-full", used > 90 ? "bg-danger" : "bg-primary")}
          style={{ width: `${used}%` }}
        />
      </div>
      <p className="mt-0.5 text-[11px] text-subtle-foreground">
        {gb(left)} free of {gb(total)}
      </p>
    </div>
  );
}

function CostLine({ c }: { c: OpsCheck }) {
  if (c.name !== "cost") return null;
  const d = c.data ?? {};
  const monthly = num(d.monthly);
  const yearly = num(d.yearly);
  const cur = typeof d.currency === "string" ? d.currency : "";
  if (monthly === null && yearly === null) return null;
  return (
    <p className="mt-0.5 text-xs text-muted-foreground">
      {monthly !== null && `${monthly.toLocaleString()} ${cur} / month`}
      {monthly !== null && yearly !== null && " · "}
      {yearly !== null && `${yearly.toLocaleString()} ${cur} / year`}
    </p>
  );
}

export function ServerView() {
  const q = useOpsStatus();
  if (q.isPending) return <Skeleton className="h-64" />;
  if (q.isError) {
    // 404: switched off for this person or server.
    return q.error instanceof ApiError && q.error.status === 404 ? (
      <EmptyState title="This page isn't available">
        It is on only for Admins of the workspace that runs this server.
      </EmptyState>
    ) : (
      <LoadError error={q.error} />
    );
  }
  const s = q.data;
  const good = s.overall === "ok";

  return (
    <div className="space-y-4">
      <div
        role="status"
        className={cn(
          "flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3",
          good
            ? "border-success/30 bg-success-soft text-success"
            : "border-danger/30 bg-danger-soft text-danger",
        )}
      >
        {good ? (
          <CircleCheck className="size-5" aria-hidden />
        ) : (
          <CircleX className="size-5" aria-hidden />
        )}
        <div className="min-w-0 flex-1">
          <p className="font-semibold">{good ? "All good" : "Needs attention"}</p>
          {s.checked_at && (
            <p className="text-xs opacity-80">Checked {formatDateTime(s.checked_at)}</p>
          )}
        </div>
        <Button variant="outline" size="sm" loading={q.isFetching} onClick={() => q.refetch()}>
          {!q.isFetching && <RefreshCw className="size-3.5" />} Check again
        </Button>
      </div>
      <Card className="overflow-hidden">
        <ul className="divide-y divide-border">
          {s.checks.map((c) => {
            const m = MARK[c.result] ?? MARK.skipped;
            return (
              <li key={c.name} className="flex items-start gap-3 px-4 py-3">
                <m.icon className={cn("mt-0.5 size-5 flex-none", m.cls)} aria-label={m.label} />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-semibold">{TITLE[c.name] ?? c.name}</p>
                  {c.detail && <p className="text-sm text-muted-foreground">{c.detail}</p>}
                  <Bar c={c} />
                  <CostLine c={c} />
                </div>
              </li>
            );
          })}
        </ul>
      </Card>
    </div>
  );
}
