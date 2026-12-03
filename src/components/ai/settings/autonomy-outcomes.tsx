"use client";

import { ListChecks } from "lucide-react";
import { useState } from "react";

import { ErrorLine, RangeInputs, kindLabel, today } from "@/components/ai/settings/shared";
import { Card, EmptyState, Select, Skeleton } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { DataTable, TBody, Td, Th, THead, Tr } from "@/components/ui/table";
import { useAiOutcomes } from "@/hooks/ai/settings";

export function OutcomesReport() {
  const [range, setRange] = useState({ from: today(-29), to: today() });
  const [groupBy, setGroupBy] = useState<"kind" | "team">("kind");
  const q = useAiOutcomes({ ...range, group_by: groupBy });

  return (
    <section aria-label="Outcomes">
      <SectionHeader
        icon={ListChecks}
        title="Outcomes"
        description="What happened to what the AI proposed."
      />
      <Card className="space-y-4 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <RangeInputs {...range} onChange={setRange} />
          <Select
            aria-label="Group by"
            value={groupBy}
            onChange={(e) => setGroupBy(e.target.value as "kind" | "team")}
            className="w-40"
          >
            <option value="kind">By action</option>
            <option value="team">By team</option>
          </Select>
        </div>
        {q.isPending ? (
          <Skeleton className="h-32" />
        ) : q.isError ? (
          <ErrorLine error={q.error} />
        ) : q.data.length === 0 ? (
          <EmptyState title="No outcomes in this period" />
        ) : (
          <DataTable minWidth="36rem" aria-label="Outcomes report">
            <THead>
              <Tr>
                <Th>{groupBy === "kind" ? "Action" : "Team"}</Th>
                {["Used", "Edited", "Rejected", "Expired", "Undone", "Open"].map((h) => (
                  <Th key={h} className="text-right">
                    {h}
                  </Th>
                ))}
              </Tr>
            </THead>
            <TBody>
              {q.data.map((r, i) => (
                <Tr key={r.kind ?? r.team_id ?? i}>
                  <Td className="font-medium">
                    {groupBy === "kind"
                      ? kindLabel(r.kind ?? "")
                      : (r.team_name ?? (r.team_id ? r.team_id : "No team"))}
                  </Td>
                  {[r.used, r.edited, r.rejected, r.expired, r.undone, r.open].map((n, j) => (
                    <Td key={j} className="text-right tabular-nums">
                      {n}
                    </Td>
                  ))}
                </Tr>
              ))}
            </TBody>
          </DataTable>
        )}
      </Card>
    </section>
  );
}
