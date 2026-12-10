"use client";

import { Lock, SlidersHorizontal } from "lucide-react";
import { toast } from "sonner";

import {
  CLASH_TEXT,
  TrackBar,
  isEditClash,
  levelOptions,
} from "@/components/ai/settings/autonomy-parts";
import { LEVEL_LABELS, kindLabel } from "@/components/ai/settings/shared";
import { Badge, Button, Select } from "@/components/ui/primitives";
import { DataTable, TBody, Td, Th, THead, Tr } from "@/components/ui/table";
import { useCanManageAi } from "@/hooks/ai/feature";
import { useSaveAutonomy } from "@/hooks/ai/settings";
import { aiError } from "@/lib/ai";
import type { AutonomyLevel, AutonomyRow } from "@/lib/api/ai-types";

export function AutonomyTable({
  rows,
  onLimits,
}: {
  rows: AutonomyRow[];
  onLimits: (row: AutonomyRow) => void;
}) {
  const manage = useCanManageAi();
  const save = useSaveAutonomy();
  const savingKind = save.isPending ? save.variables?.kind : undefined;

  const change = (row: AutonomyRow, level: AutonomyLevel) => {
    if (level === row.level) return;
    save.mutate(
      { kind: row.kind, level, limits: row.limits ?? {}, etag: row.etag },
      {
        onSuccess: () => toast.success(`${kindLabel(row.kind)}: ${LEVEL_LABELS[level]}`),
        onError: (e) => toast.error(isEditClash(e) ? CLASH_TEXT : aiError(e)),
      },
    );
  };

  return (
    <DataTable minWidth="44rem" aria-label="AI autonomy">
      <THead>
        <Tr>
          <Th>Action</Th>
          <Th>Level</Th>
          <Th>Last 90 days</Th>
          <Th className="text-right">Limits</Th>
        </Tr>
      </THead>
      <TBody>
        {rows.map((row) => {
          const diff = row.effective_level !== row.level;
          return (
            <Tr key={row.kind}>
              <Td className="font-medium">
                {kindLabel(row.kind)}
                {row.locked && (
                  <span
                    className="mt-0.5 flex items-center gap-1 text-xs font-normal text-muted-foreground"
                    title={row.locked_reason ?? undefined}
                  >
                    <Lock className="size-3" aria-hidden />
                    {row.locked_reason || "Locked"}
                  </span>
                )}
              </Td>
              <Td>
                <div className="flex flex-wrap items-center gap-2">
                  <Select
                    aria-label={`Level for ${kindLabel(row.kind)}`}
                    value={row.level}
                    disabled={!!row.locked || savingKind === row.kind}
                    onChange={(e) => change(row, e.target.value as AutonomyLevel)}
                    className="w-36"
                  >
                    {levelOptions(row, manage).map((o) => (
                      <option key={o.value} value={o.value} disabled={o.disabled}>
                        {LEVEL_LABELS[o.value]}
                      </option>
                    ))}
                  </Select>
                  {diff && (
                    <Badge
                      tone="warning"
                      title="The level in effect right now, after limits and workspace state"
                    >
                      Now: {LEVEL_LABELS[row.effective_level]}
                    </Badge>
                  )}
                </div>
              </Td>
              <Td>
                <TrackBar record={row.track_record} />
              </Td>
              <Td className="text-right">
                <Button
                  variant="secondary"
                  size="sm"
                  aria-label={`Limits for ${kindLabel(row.kind)}`}
                  onClick={() => onLimits(row)}
                >
                  <SlidersHorizontal className="size-4" aria-hidden /> Limits
                </Button>
              </Td>
            </Tr>
          );
        })}
      </TBody>
    </DataTable>
  );
}
