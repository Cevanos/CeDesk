"use client";

import { Bot } from "lucide-react";
import { useState } from "react";

import { AiDisabledNote, AiGate } from "@/components/ai/gate";
import { LimitsDrawer } from "@/components/ai/settings/autonomy-drawer";
import { OutcomesReport } from "@/components/ai/settings/autonomy-outcomes";
import { AutonomyTable } from "@/components/ai/settings/autonomy-table";
import { ErrorLine, ManageNote } from "@/components/ai/settings/shared";
import { SimulationButton } from "@/components/ai/settings/simulation-panel";
import { Card, EmptyState, Skeleton } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { useAutonomy } from "@/hooks/ai/settings";
import type { AutonomyRow } from "@/lib/api/ai-types";

export function AutonomyTab() {
  return (
    <div className="space-y-6">
      <AiGate feature="autonomy" fallback={(r) => <AiDisabledNote reason={r} />}>
        <AutonomyBody />
      </AiGate>
      <OutcomesReport />
    </div>
  );
}

function AutonomyBody() {
  const q = useAutonomy();
  const [editing, setEditing] = useState<string | null>(null);
  // Look the row up again on every render so the drawer always has the fresh etag.
  const row: AutonomyRow | null = q.data?.find((r) => r.kind === editing) ?? null;

  return (
    <section aria-label="Autonomy">
      <SectionHeader
        icon={Bot}
        title="Autonomy"
        description="What the AI may do by itself. Lowering a level always works; raising needs Manage AI and Cevanos."
        aside={q.data && q.data.length > 0 ? <SimulationButton rows={q.data} /> : undefined}
      />
      <ManageNote />
      <Card>
        {q.isPending ? (
          <Skeleton className="m-4 h-64" />
        ) : q.isError ? (
          <div className="p-4">
            <ErrorLine error={q.error} />
          </div>
        ) : q.data.length === 0 ? (
          <EmptyState title="No autonomy settings yet" />
        ) : (
          <AutonomyTable rows={q.data} onLimits={(r) => setEditing(r.kind)} />
        )}
      </Card>
      <LimitsDrawer row={row} onClose={() => setEditing(null)} />
    </section>
  );
}
