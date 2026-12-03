"use client";

import { FlaskConical } from "lucide-react";
import { useState } from "react";

import { AiDisabledNote, AiGate } from "@/components/ai/gate";
import { isEditClash, levelOptions } from "@/components/ai/settings/autonomy-parts";
import { LEVEL_LABELS, kindLabel } from "@/components/ai/settings/shared";
import { Drawer } from "@/components/ui/drawer";
import { Badge, Button, Field, Input, Select, Skeleton } from "@/components/ui/primitives";
import { DataTable, TBody, Td, Th, THead, Tr } from "@/components/ui/table";
import { useCanManageAi } from "@/hooks/ai/feature";
import { useCancelSimulation, useSimulation, useStartSimulation } from "@/hooks/ai/settings";
import { aiError } from "@/lib/ai";
import type { AutonomyLevel, AutonomyRow, Simulation } from "@/lib/api/ai-types";

/** The "Test these settings" button, gated by the `simulation` feature and `manage_ai`. */
export function SimulationButton({ rows }: { rows: AutonomyRow[] }) {
  const manage = useCanManageAi();
  const [open, setOpen] = useState(false);
  return (
    <AiGate feature="simulation" fallback={(r) => <AiDisabledNote reason={r} />}>
      <Button
        variant="secondary"
        size="sm"
        disabled={!manage}
        title={manage ? undefined : "You need the Manage AI right to run a test."}
        onClick={() => setOpen(true)}
      >
        <FlaskConical className="size-4" aria-hidden /> Test these settings
      </Button>
      {open && (
        <Drawer
          open
          onClose={() => setOpen(false)}
          title="Test these settings"
          description="Replays recent tickets with these levels. Nothing is sent."
          className="max-w-3xl"
        >
          <SimulationBody rows={rows} />
        </Drawer>
      )}
    </AiGate>
  );
}

const COUNTERS: [keyof NonNullable<Simulation["counters"]>, string][] = [
  ["checked", "Checked"],
  ["would_execute", "Would do by itself"],
  ["would_ask", "Would ask first"],
  ["would_suggest", "Would suggest"],
  ["blocked", "Blocked"],
  ["later_edited", "Later edited"],
  ["later_rejected", "Later rejected"],
  ["later_undone", "Later undone"],
];

function SimulationBody({ rows }: { rows: AutonomyRow[] }) {
  const manage = useCanManageAi();
  const [days, setDays] = useState("7");
  const [levels, setLevels] = useState<Record<string, AutonomyLevel>>(() =>
    Object.fromEntries(rows.map((r) => [r.kind, r.level])),
  );
  const [id, setId] = useState<string | null>(null);
  const start = useStartSimulation();
  const cancel = useCancelSimulation();
  const sim = useSimulation(id);
  const [err, setErr] = useState<string | null>(null);
  const state = sim.data?.state;
  const running = !!id && (!state || ["queued", "running", "pending"].includes(state));

  const run = () => {
    const n = Number(days);
    if (!Number.isInteger(n) || n < 1 || n > 30)
      return setErr("Days is a whole number from 1 to 30.");
    setErr(null);
    const settings = Object.fromEntries(
      rows.map((r) => [r.kind, { level: levels[r.kind] ?? r.level, limits: r.limits }]),
    );
    start.mutate(
      { settings, days: n },
      {
        onSuccess: (d) => setId(d.id),
        onError: (e) =>
          setErr(
            isEditClash(e)
              ? "Another test is already running. Wait for it to finish, then try again."
              : aiError(e),
          ),
      },
    );
  };

  return (
    <div className="space-y-5">
      <div className="space-y-3">
        <Field label="Replay the last (days)" htmlFor="sim-days" className="max-w-[10rem]">
          <Input
            id="sim-days"
            type="number"
            min={1}
            max={30}
            value={days}
            disabled={!manage || running}
            onChange={(e) => setDays(e.target.value)}
          />
        </Field>
        <DataTable minWidth="22rem" aria-label="Levels to test">
          <THead>
            <Tr>
              <Th>Action</Th>
              <Th>Level to test</Th>
            </Tr>
          </THead>
          <TBody>
            {rows.map((r) => (
              <Tr key={r.kind}>
                <Td>{kindLabel(r.kind)}</Td>
                <Td>
                  <Select
                    aria-label={`Test level for ${kindLabel(r.kind)}`}
                    value={levels[r.kind] ?? r.level}
                    disabled={!manage || running}
                    onChange={(e) =>
                      setLevels((s) => ({ ...s, [r.kind]: e.target.value as AutonomyLevel }))
                    }
                    className="w-36"
                  >
                    {levelOptions(r, true).map((o) => (
                      <option key={o.value} value={o.value}>
                        {LEVEL_LABELS[o.value]}
                      </option>
                    ))}
                  </Select>
                </Td>
              </Tr>
            ))}
          </TBody>
        </DataTable>
        <div className="flex items-center gap-2">
          <Button onClick={run} disabled={!manage || running} loading={start.isPending}>
            Start test
          </Button>
          {running && id && (
            <Button
              variant="secondary"
              loading={cancel.isPending}
              onClick={() => cancel.mutate(id)}
            >
              Cancel test
            </Button>
          )}
        </div>
        {err && (
          <p role="alert" className="text-xs text-danger">
            {err}
          </p>
        )}
      </div>

      {id && <SimulationResults sim={sim.data} loading={sim.isPending} running={running} />}
    </div>
  );
}

function SimulationResults({
  sim,
  loading,
  running,
}: {
  sim?: Simulation;
  loading: boolean;
  running: boolean;
}) {
  if (loading || !sim) return <Skeleton className="h-32" />;
  const c = sim.counters;
  const kinds = Object.entries(c?.by_kind ?? {});
  return (
    <div className="space-y-4 border-t border-border pt-4" aria-live="polite">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold">Results</h3>
        <Badge tone={sim.state === "done" ? "success" : sim.state === "failed" ? "danger" : "info"}>
          {running ? "Running…" : sim.state}
        </Badge>
      </div>
      {sim.error && <p className="text-xs text-danger">{sim.error}</p>}
      {c && (
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {COUNTERS.map(([k, label]) => (
            <div key={k} className="rounded-lg border border-border p-2.5">
              <dt className="text-[11px] text-muted-foreground">{label}</dt>
              <dd className="text-lg font-semibold tabular-nums">{Number(c[k] ?? 0)}</dd>
            </div>
          ))}
        </dl>
      )}
      {kinds.length > 0 && (
        <DataTable minWidth="24rem" aria-label="Results by action">
          <THead>
            <Tr>
              <Th>Action</Th>
              <Th>Counts</Th>
            </Tr>
          </THead>
          <TBody>
            {kinds.map(([k, v]) => (
              <Tr key={k}>
                <Td className="font-medium">{kindLabel(k)}</Td>
                <Td className="text-muted-foreground">
                  {Object.entries(v ?? {})
                    .map(([n, x]) => `${n.replace(/_/g, " ")} ${x}`)
                    .join(" · ")}
                </Td>
              </Tr>
            ))}
          </TBody>
        </DataTable>
      )}
      {(sim.samples ?? []).length > 0 && (
        <DataTable minWidth="34rem" aria-label="Sample tickets">
          <THead>
            <Tr>
              <Th>Ticket</Th>
              <Th>Action</Th>
              <Th>Outcome</Th>
              <Th>Why</Th>
              <Th>Later</Th>
            </Tr>
          </THead>
          <TBody>
            {(sim.samples ?? []).map((s, i) => (
              <Tr key={i}>
                <Td>{s.ticket_label ?? s.ticket_id ?? "-"}</Td>
                <Td>{s.kind ? kindLabel(s.kind) : "-"}</Td>
                <Td>{s.outcome?.replace(/_/g, " ") ?? "-"}</Td>
                <Td className="text-muted-foreground">{s.reason ?? ""}</Td>
                <Td>{s.later ?? ""}</Td>
              </Tr>
            ))}
          </TBody>
        </DataTable>
      )}
    </div>
  );
}
