"use client";

import { Activity, Power } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorLine, ManageNote } from "@/components/ai/settings/shared";
import { Badge, Button, Card, Field, Select, Skeleton, Textarea } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { useCanManageAi } from "@/hooks/ai/feature";
import {
  useAiHealth,
  useAiOff,
  useSaveTeamLanguage,
  useSetAiOff,
  useTeamLanguage,
} from "@/hooks/ai/settings";
import { useMe } from "@/hooks/use-auth";
import { aiError as aiMsg } from "@/lib/ai";
import type { AiHealth } from "@/lib/api/ai-types";
import { formatDateTime } from "@/lib/utils";

export const LANGUAGES: [string, string][] = [
  ["en", "English"],
  ["es", "Spanish"],
  ["fr", "French"],
  ["de", "German"],
  ["pt", "Portuguese"],
  ["it", "Italian"],
  ["nl", "Dutch"],
  ["hi", "Hindi"],
  ["ar", "Arabic"],
  ["ja", "Japanese"],
  ["zh", "Chinese"],
];

const HEALTH: Record<string, { tone: "success" | "danger" | "warning"; text: string }> = {
  ok: { tone: "success", text: "Working" },
  down: { tone: "warning", text: "Cevanos is not answering" },
  credits_exhausted: { tone: "danger", text: "No AI credits left" },
};

export function HealthCard() {
  const q = useAiHealth();
  if (q.isPending) return <Skeleton className="h-28" />;
  if (q.isError) return <Card className="p-4 text-sm text-danger">{aiMsg(q.error)}</Card>;
  const h: AiHealth = q.data;
  const s = HEALTH[h.health] ?? { tone: "warning" as const, text: h.health };
  return (
    <Card className="p-5" aria-label="AI health">
      <div className="flex flex-wrap items-center gap-3">
        <Badge tone={s.tone}>{s.text}</Badge>
        {h.since && (
          <span className="text-xs text-muted-foreground">since {formatDateTime(h.since)}</span>
        )}
        {typeof h.credit_balance === "number" && (
          <span className="ml-auto text-sm">
            <span className="text-muted-foreground">Credits left </span>
            <strong className="tabular-nums">{h.credit_balance.toLocaleString()}</strong>
          </span>
        )}
      </div>
      {h.reason && <p className="mt-2 text-sm text-muted-foreground">{h.reason}</p>}
      {h.health !== "ok" && h.next_check_at && (
        <p className="mt-1 text-xs text-muted-foreground">
          Next check {formatDateTime(h.next_check_at)}
        </p>
      )}
    </Card>
  );
}

function OffSwitch() {
  const q = useAiOff();
  const me = useMe();
  const manage = useCanManageAi();
  const set = useSetAiOff();
  const [reason, setReason] = useState("");
  const role = me.data?.role;
  const canSwitchOff = manage || role === "admin" || role === "supervisor";

  if (q.isPending) return <Skeleton className="h-32" />;
  if (q.isError) return <Card className="p-4 text-sm text-danger">{aiMsg(q.error)}</Card>;
  const isOn = !q.data.off;
  const allowed = isOn ? canSwitchOff : manage;

  const flip = (on: boolean) =>
    set.mutate(
      { off: !on, reason: on ? undefined : reason.trim() || undefined },
      {
        onSuccess: () => {
          setReason("");
          toast.success(on ? "AI is on" : "AI is switched off");
        },
        onError: (e) => toast.error(aiMsg(e)),
      },
    );

  return (
    <Card className="p-5">
      <div className="flex items-center gap-4">
        <Switch
          checked={isOn}
          disabled={!allowed || set.isPending}
          labelledBy="ai-off-label"
          describedBy="ai-off-hint"
          onChange={(v) => (v ? flip(true) : undefined)}
        />
        <div className="min-w-0">
          <p id="ai-off-label" className="text-[15px] font-semibold">
            AI is {isOn ? "on" : "off"} for this workspace
          </p>
          <p id="ai-off-hint" className="mt-0.5 text-sm text-muted-foreground">
            {isOn
              ? "Admins and Supervisors can switch AI off. Only people with Manage AI can switch it on again."
              : q.data.reason
                ? `Reason: ${q.data.reason}`
                : "AI features are paused for everyone."}
          </p>
          {!isOn && q.data.changed_at && (
            <p className="text-xs text-muted-foreground">
              Switched off {formatDateTime(q.data.changed_at)}
              {q.data.changed_by ? ` by ${q.data.changed_by}` : ""}
            </p>
          )}
        </div>
      </div>

      {isOn && allowed && (
        <div className="mt-4 max-w-xl space-y-2 border-t border-border pt-4">
          <Field label="Reason for switching off (optional)" htmlFor="ai-off-reason">
            <Textarea
              id="ai-off-reason"
              rows={2}
              value={reason}
              maxLength={500}
              onChange={(e) => setReason(e.target.value)}
            />
          </Field>
          <Button variant="danger" loading={set.isPending} onClick={() => flip(false)}>
            <Power className="size-4" aria-hidden /> Switch AI off
          </Button>
        </div>
      )}
      {!allowed && (
        <p role="note" className="mt-3 text-xs text-muted-foreground">
          {isOn
            ? "Only Admins, Supervisors and people with Manage AI can switch AI off."
            : "You need the Manage AI right to switch AI back on."}
        </p>
      )}
      <ErrorLine error={set.error} />
    </Card>
  );
}

function TeamLanguage() {
  const q = useTeamLanguage();
  const save = useSaveTeamLanguage();
  const manage = useCanManageAi();
  if (q.isPending) return <Skeleton className="h-20" />;
  const value = q.data?.language ?? "en";
  const options = LANGUAGES.some(([c]) => c === value)
    ? LANGUAGES
    : [...LANGUAGES, [value, value] as [string, string]];
  return (
    <Card className="p-5">
      <Field
        label="Team language"
        htmlFor="ai-team-language"
        hint="The language your team works in. AI translates customer messages into it."
        className="max-w-xs"
      >
        <Select
          id="ai-team-language"
          value={value}
          disabled={!manage || save.isPending}
          onChange={(e) =>
            save.mutate(e.target.value, {
              onSuccess: () => toast.success("Team language saved"),
              onError: (err) => toast.error(aiMsg(err)),
            })
          }
        >
          {options.map(([c, l]) => (
            <option key={c} value={c}>
              {l}
            </option>
          ))}
        </Select>
      </Field>
      {!manage && <p className="mt-2 text-xs text-muted-foreground">Needs the Manage AI right.</p>}
    </Card>
  );
}

export function OverviewTab() {
  return (
    <div className="space-y-6">
      <section aria-label="Health">
        <SectionHeader icon={Activity} title="Status" description="Is AI working right now?" />
        <HealthCard />
      </section>
      <section aria-label="On or off">
        <SectionHeader
          icon={Power}
          title="AI switch"
          description="Turn AI on or off for everyone."
        />
        <OffSwitch />
      </section>
      <section aria-label="Language">
        <ManageNote />
        <TeamLanguage />
      </section>
    </div>
  );
}
