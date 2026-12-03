"use client";

import { BarChart3, Download, Gauge } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { ErrorLine, ManageNote, RangeInputs, today } from "@/components/ai/settings/shared";
import { UsageCaps } from "@/components/ai/settings/usage-caps";
import { Button, Card, EmptyState, Skeleton } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { DataTable, Td, TBody, Th, THead, Tr } from "@/components/ui/table";
import { useAiUsage } from "@/hooks/ai/settings";
import { aiError } from "@/lib/ai";
import type { AiUsageRow } from "@/lib/api/ai-types";
import { downloadFile } from "@/lib/api/client";

export interface DayTotal {
  day: string;
  ok: number;
  failed: number;
}

export function byDay(rows: AiUsageRow[]): DayTotal[] {
  const m = new Map<string, DayTotal>();
  for (const r of rows) {
    const d = m.get(r.day) ?? { day: r.day, ok: 0, failed: 0 };
    d.failed += r.failed;
    d.ok += Math.max(0, r.calls - r.failed);
    m.set(r.day, d);
  }
  return [...m.values()].sort((a, b) => a.day.localeCompare(b.day));
}

export function byFeature(rows: AiUsageRow[]) {
  const m = new Map<string, { feature: string; calls: number; failed: number; credits: number }>();
  for (const r of rows) {
    const f = m.get(r.feature) ?? { feature: r.feature, calls: 0, failed: 0, credits: 0 };
    f.calls += r.calls;
    f.failed += r.failed;
    f.credits += r.credits;
    m.set(r.feature, f);
  }
  return [...m.values()].sort((a, b) => b.calls - a.calls);
}

function DayChart({ days }: { days: DayTotal[] }) {
  const max = Math.max(1, ...days.map((d) => d.ok + d.failed));
  return (
    <div
      role="img"
      aria-label="AI calls per day"
      className="flex h-40 items-end gap-1 overflow-x-auto pb-1"
    >
      {days.map((d) => {
        const total = d.ok + d.failed;
        return (
          <div
            key={d.day}
            title={`${d.day}: ${total} calls, ${d.failed} failed`}
            className="flex h-full min-w-2 flex-1 flex-col justify-end"
          >
            <div
              className="w-full rounded-t-sm bg-danger"
              style={{ height: `${(d.failed / max) * 100}%` }}
            />
            <div
              className={`w-full bg-primary ${d.failed ? "" : "rounded-t-sm"}`}
              style={{ height: `${(d.ok / max) * 100}%` }}
            />
          </div>
        );
      })}
    </div>
  );
}

export function UsageTab() {
  const [range, setRange] = useState({ from: today(-29), to: today() });
  const q = useAiUsage(range);
  const [busy, setBusy] = useState(false);
  const rows = q.data?.rows;
  const days = useMemo(() => byDay(rows ?? []), [rows]);
  const feats = useMemo(() => byFeature(rows ?? []), [rows]);
  const todayCalls =
    typeof q.data?.today === "number" ? q.data.today : (q.data?.today?.calls ?? null);

  const csv = async () => {
    setBusy(true);
    try {
      await downloadFile("ai/usage", "ai-usage.csv", { ...range, format: "csv" });
    } catch (e) {
      toast.error(aiError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <section aria-label="Usage">
        <SectionHeader
          icon={BarChart3}
          title="Usage"
          description="AI calls per day and feature."
          aside={
            <Button variant="secondary" size="sm" loading={busy} onClick={csv}>
              <Download className="size-4" aria-hidden /> Download CSV
            </Button>
          }
        />
        <Card className="space-y-4 p-4">
          <RangeInputs {...range} onChange={setRange} />
          {q.isPending ? (
            <Skeleton className="h-40" />
          ) : q.isError ? (
            <ErrorLine error={q.error} />
          ) : (rows ?? []).length === 0 ? (
            <EmptyState title="No AI calls in this period" />
          ) : (
            <>
              <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
                {todayCalls !== null && (
                  <span>
                    Today <strong className="tabular-nums">{todayCalls}</strong>
                    {q.data?.daily_cap ? ` of ${q.data.daily_cap}` : ""}
                  </span>
                )}
                {typeof q.data?.credit_balance === "number" && (
                  <span>
                    Credits left{" "}
                    <strong className="tabular-nums">
                      {q.data.credit_balance.toLocaleString()}
                    </strong>
                  </span>
                )}
                <span className="flex items-center gap-3 text-xs text-muted-foreground">
                  <i className="inline-block size-2 rounded-full bg-primary" /> OK
                  <i className="inline-block size-2 rounded-full bg-danger" /> Failed
                </span>
              </div>
              <DayChart days={days} />
              <DataTable minWidth="28rem" aria-label="Usage by feature">
                <THead>
                  <Tr>
                    <Th>Feature</Th>
                    <Th className="text-right">Calls</Th>
                    <Th className="text-right">Failed</Th>
                    <Th className="text-right">Credits</Th>
                  </Tr>
                </THead>
                <TBody>
                  {feats.map((f) => (
                    <Tr key={f.feature}>
                      <Td className="font-medium">{f.feature}</Td>
                      <Td className="text-right tabular-nums">{f.calls}</Td>
                      <Td className="text-right tabular-nums">{f.failed}</Td>
                      <Td className="text-right tabular-nums">{f.credits}</Td>
                    </Tr>
                  ))}
                </TBody>
              </DataTable>
            </>
          )}
        </Card>
      </section>

      <section aria-label="Limits">
        <SectionHeader
          icon={Gauge}
          title="Limits"
          description="Cap how many AI calls run each day (resets at midnight UTC)."
        />
        <ManageNote />
        <UsageCaps features={feats.map((f) => f.feature)} />
      </section>
    </div>
  );
}
