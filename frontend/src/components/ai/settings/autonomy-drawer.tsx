"use client";

import { useState } from "react";
import { toast } from "sonner";

import { CLASH_TEXT, isEditClash } from "@/components/ai/settings/autonomy-parts";
import { ToggleRow, kindLabel } from "@/components/ai/settings/shared";
import { Drawer } from "@/components/ui/drawer";
import { Button, Field, Input } from "@/components/ui/primitives";
import { Switch } from "@/components/ui/switch";
import { useCanManageAi } from "@/hooks/ai/feature";
import { useSaveAutonomy } from "@/hooks/ai/settings";
import { useTeams } from "@/hooks/use-workspace";
import { aiError } from "@/lib/ai";
import type { AutonomyLimits, AutonomyRow } from "@/lib/api/ai-types";

const num = (s: string) => (s.trim() === "" ? undefined : Number(s));

export function LimitsDrawer({ row, onClose }: { row: AutonomyRow | null; onClose: () => void }) {
  return (
    <Drawer
      open={!!row}
      onClose={onClose}
      title={row ? `Limits: ${kindLabel(row.kind)}` : "Limits"}
      description="The AI only acts by itself inside these limits."
    >
      {row && <LimitsForm key={row.etag} row={row} onClose={onClose} />}
    </Drawer>
  );
}

function LimitsForm({ row, onClose }: { row: AutonomyRow; onClose: () => void }) {
  const manage = useCanManageAi();
  const teams = useTeams();
  const save = useSaveAutonomy();
  const l = row.limits ?? {};
  const [v, setV] = useState({
    min_confidence: l.min_confidence == null ? "" : String(l.min_confidence),
    max_amount: l.max_amount == null ? "" : String(l.max_amount),
    currency: l.currency ?? "",
    never_vip: !!l.never_vip,
    never_negative: !!l.never_negative,
    never_first_contact: !!l.never_first_contact,
    only_ai_resolvable: !!l.only_ai_resolvable,
    max_reopens: l.max_reopens == null ? "" : String(l.max_reopens),
    teams: l.teams ?? [],
    from: l.hours?.from == null ? "" : String(l.hours.from),
    to: l.hours?.to == null ? "" : String(l.hours.to),
  });
  const [err, setErr] = useState<string | null>(null);
  const set = <K extends keyof typeof v>(k: K, x: (typeof v)[K]) => setV((s) => ({ ...s, [k]: x }));
  const disabled = !manage || !!row.locked;

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const conf = num(v.min_confidence);
    const hFrom = num(v.from);
    const hTo = num(v.to);
    if (conf !== undefined && !(conf >= 0 && conf <= 1)) return setErr("Confidence is 0 to 1.");
    for (const h of [hFrom, hTo]) {
      if (h !== undefined && !(Number.isInteger(h) && h >= 0 && h <= 24)) {
        return setErr("Hours are whole numbers from 0 to 24 (UTC).");
      }
    }
    if ((hFrom === undefined) !== (hTo === undefined)) return setErr("Set both hours or neither.");
    const cur = v.currency.trim().toUpperCase();
    if (cur && !/^[A-Z]{3}$/.test(cur)) return setErr("Currency is a 3-letter code such as USD.");
    setErr(null);
    const limits: AutonomyLimits = {
      min_confidence: conf,
      max_amount: num(v.max_amount) ?? null,
      currency: cur || null,
      never_vip: v.never_vip,
      never_negative: v.never_negative,
      never_first_contact: v.never_first_contact,
      only_ai_resolvable: v.only_ai_resolvable,
      max_reopens: num(v.max_reopens),
      teams: v.teams,
      hours: hFrom === undefined ? null : { from: hFrom, to: hTo },
    };
    save.mutate(
      { kind: row.kind, level: row.level, limits, etag: row.etag },
      {
        onSuccess: () => {
          toast.success("Limits saved");
          onClose();
        },
        onError: (x) => {
          if (isEditClash(x)) {
            toast.error(CLASH_TEXT);
            onClose();
          } else setErr(aiError(x));
        },
      },
    );
  };

  const toggles = [
    ["never_vip", "Never for VIP customers"],
    ["never_negative", "Never when the customer is upset"],
    ["never_first_contact", "Never on a first contact"],
    [
      "only_ai_resolvable",
      "Only send AI replies on their own when AI Triage says AI can resolve it",
    ],
  ] as const;

  return (
    <form noValidate onSubmit={submit} className="space-y-4">
      {!manage && (
        <p role="note" className="text-xs text-muted-foreground">
          You need the Manage AI right to change limits.
        </p>
      )}
      {row.locked && (
        <p role="note" className="text-xs text-muted-foreground">
          {row.locked_reason || "These limits are locked."}
        </p>
      )}
      <Field
        label="Minimum confidence"
        htmlFor="lim-conf"
        hint="0 to 1. The AI acts only when it is at least this sure (default 0.8)."
      >
        <Input
          id="lim-conf"
          type="number"
          step="0.05"
          min={0}
          max={1}
          disabled={disabled}
          value={v.min_confidence}
          onChange={(e) => set("min_confidence", e.target.value)}
        />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Max amount" htmlFor="lim-amount" hint="Empty means no limit.">
          <Input
            id="lim-amount"
            type="number"
            min={0}
            disabled={disabled}
            value={v.max_amount}
            onChange={(e) => set("max_amount", e.target.value)}
          />
        </Field>
        <Field label="Currency" htmlFor="lim-cur">
          <Input
            id="lim-cur"
            maxLength={3}
            placeholder="USD"
            disabled={disabled}
            value={v.currency}
            onChange={(e) => set("currency", e.target.value)}
          />
        </Field>
      </div>
      <div className="space-y-3">
        {toggles.map(([k, title]) => (
          <ToggleRow key={k} title={title}>
            <Switch label={title} checked={v[k]} disabled={disabled} onChange={(x) => set(k, x)} />
          </ToggleRow>
        ))}
      </div>
      <Field label="Max reopens" htmlFor="lim-reopens">
        <Input
          id="lim-reopens"
          type="number"
          min={0}
          disabled={disabled}
          value={v.max_reopens}
          onChange={(e) => set("max_reopens", e.target.value)}
        />
      </Field>

      <fieldset className="space-y-1.5">
        <legend className="text-[13px] font-medium text-foreground-2">Only for these teams</legend>
        <p className="text-xs text-muted-foreground">None ticked means all teams.</p>
        <div className="max-h-40 space-y-1 overflow-y-auto rounded-lg border border-border p-2">
          {(teams.data ?? []).map((t) => (
            <label key={t.id} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                disabled={disabled}
                checked={v.teams.includes(t.id)}
                onChange={(e) =>
                  set(
                    "teams",
                    e.target.checked ? [...v.teams, t.id] : v.teams.filter((x) => x !== t.id),
                  )
                }
              />
              {t.name}
            </label>
          ))}
          {teams.isSuccess && teams.data.length === 0 && (
            <p className="text-xs text-muted-foreground">No teams yet.</p>
          )}
        </div>
      </fieldset>

      <div className="grid grid-cols-2 gap-3">
        <Field label="Active from (UTC hour)" htmlFor="lim-from" hint="Empty: any time.">
          <Input
            id="lim-from"
            type="number"
            min={0}
            max={24}
            disabled={disabled}
            value={v.from}
            onChange={(e) => set("from", e.target.value)}
          />
        </Field>
        <Field label="Until (UTC hour)" htmlFor="lim-to">
          <Input
            id="lim-to"
            type="number"
            min={0}
            max={24}
            disabled={disabled}
            value={v.to}
            onChange={(e) => set("to", e.target.value)}
          />
        </Field>
      </div>

      {err && (
        <p role="alert" className="text-xs text-danger">
          {err}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={disabled} loading={save.isPending}>
          Save limits
        </Button>
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
