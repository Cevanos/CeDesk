"use client";

import { Tags } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";

import { ManageNote } from "@/components/ai/settings/shared";
import { TriageBackfillCard } from "@/components/ai/settings/triage-backfill";
import { TriageIntentsCard } from "@/components/ai/settings/triage-intents";
import { TriageProviderCard } from "@/components/ai/settings/triage-provider";
import { TriageAccuracyCard, TriageBulkUndoCard } from "@/components/ai/settings/triage-reports";
import { Button, Card, Input, Skeleton, Textarea } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { useCanManageAi } from "@/hooks/ai/feature";
import {
  useSaveTriageSettings,
  useTriageProvider,
  useTriageSettings,
  useTriageStats,
} from "@/hooks/ai/triage";
import { aiError } from "@/lib/ai";
import {
  ESCALATION_REASONS,
  TRIAGE_CAPABILITIES,
  TRIAGE_CHANNELS,
  TRIAGE_PHASE2_CAPABILITIES,
  TRIAGE_PHASE3_CAPABILITIES,
  type TriageMode,
  type TriageSettings,
  type TriageSettingsResponse,
} from "@/lib/api/triage-types";
import {
  CAPABILITY_LABEL,
  MODE_LABEL,
  THRESHOLD_MAX,
  THRESHOLD_MIN,
  changedSettings,
  thresholdMin,
  keywordsToText,
  skillsToText,
  textToKeywords,
  textToSkills,
} from "@/lib/triage";
import { cn } from "@/lib/utils";

const MODES: TriageMode[] = ["off", "observe", "suggest", "automatic"];

type BoolKey =
  | "send_history"
  | "store_summary"
  | "retriage_on_reply"
  | "rules_in_suggest"
  | "observe_visible_to_agents"
  | "retriage_on_reopen"
  | "escalation_notify"
  | "auto_translate"
  | "learn_from_corrections"
  | "similar_index"
  | "agent_suggestions";

const TOGGLES: [BoolKey, string][] = [
  ["send_history", "Send customer history (counts only, no names or text) to improve accuracy"],
  ["store_summary", "Keep the AI summary"],
  ["retriage_on_reply", "Triage again when the customer replies"],
  ["rules_in_suggest", "Run 'AI Triage finished' rules in Suggest mode"],
  ["observe_visible_to_agents", "Let agents see Observe results"],
];

/** Phase 2 switches with the value the server uses when it has not saved one. */
const TOGGLES_P2: [BoolKey, string, boolean][] = [
  ["retriage_on_reopen", "Triage again when a customer reopens a ticket", true],
  ["escalation_notify", "Tell Supervisors about escalations", true],
  [
    "auto_translate",
    "Translate customer messages for agents who don't read the language (uses AI credits)",
    false,
  ],
  ["learn_from_corrections", "Learn from agents' corrections", true],
];

/** Phase 3 switches: off until an Admin turns them on. */
const TOGGLES_P3: [BoolKey, string, string][] = [
  [
    "similar_index",
    "Find similar tickets with Cevanos",
    "Resolved tickets' AI summaries (never messages, names or emails) are kept in Cevanos to find similar tickets. Turning this off removes them.",
  ],
  [
    "agent_suggestions",
    "Suggest who could take a ticket",
    "Worked out in CeDesk from history, skills, CSAT and workload. Nothing about agents is sent to AI.",
  ],
];

const P2_DEFAULTS = {
  ...Object.fromEntries(TOGGLES_P2.map(([k, , d]) => [k, d])),
  similar_index: false,
  agent_suggestions: false,
} as Partial<TriageSettings>;

const P2_CAPS = new Set<string>([...TRIAGE_PHASE2_CAPABILITIES, ...TRIAGE_PHASE3_CAPABILITIES]);

export function TriageTab() {
  const q = useTriageSettings();
  return (
    <section aria-label="AI Triage" className="space-y-4">
      <SectionHeader
        icon={Tags}
        title="AI Triage"
        description="The AI reads each new ticket and says what it is about, how urgent it is and how the customer feels."
      />
      <ManageNote />
      <TriageProviderCard />
      {q.isPending ? (
        <Skeleton className="h-72" />
      ) : q.isError ? (
        <Card className="p-4 text-sm text-danger">{aiError(q.error)}</Card>
      ) : (
        <>
          <TriageStatsCard />
          <TriageForm key={JSON.stringify(q.data)} data={q.data} />
          <TriageIntentsCard />
          <TriageBackfillCard
            mode={q.data.settings.mode}
            aiState={q.data.ai_state}
            engine={q.data.engine}
          />
          <TriageAccuracyCard />
          <TriageBulkUndoCard />
        </>
      )}
    </section>
  );
}

/* ---------- stats ---------- */

const ms = (v: number | null | undefined) =>
  typeof v === "number" ? (v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`) : "—";
const secs = (v: number | null | undefined) => (typeof v === "number" ? `${Math.round(v)} s` : "—");
const num = (v: number | null | undefined) => (typeof v === "number" ? String(v) : "—");

function TriageStatsCard() {
  const [days, setDays] = useState(7);
  const q = useTriageStats(days);
  const s = q.data;
  const tiles: [string, string][] = [
    ["Runs", num(s?.runs)],
    ["Applied", num(s?.applied)],
    ["Stored only", num(s?.stored_only)],
    ["Stale", num(s?.stale)],
    ["Invalid", num(s?.invalid)],
    ["Failed", num(s?.failed)],
    ["Skipped (credits)", num(s?.skipped_credits)],
    ["Credits used", num(s?.credits)],
    ["Latency p50", ms(s?.latency_p50_ms)],
    ["Latency p95", ms(s?.latency_p95_ms)],
    ["Created → stored p50", secs(s?.created_to_stored_p50_s)],
    ["Created → stored p95", secs(s?.created_to_stored_p95_s)],
  ];
  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">Last {days} days</h3>
        <div role="group" aria-label="Period" className="ml-auto flex gap-1">
          {[7, 30, 90].map((d) => (
            <Button
              key={d}
              size="sm"
              variant={days === d ? "secondary" : "ghost"}
              aria-pressed={days === d}
              onClick={() => setDays(d)}
            >
              {d} days
            </Button>
          ))}
        </div>
      </div>
      {q.isError ? (
        <p role="alert" className="text-xs text-danger">
          {aiError(q.error)}
        </p>
      ) : (
        <dl
          className={cn(
            "grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6",
            q.isPending && "animate-pulse",
          )}
        >
          {tiles.map(([k, v]) => (
            <div key={k} className="rounded-lg bg-surface-2 px-3 py-2">
              <dt className="text-[11px] text-muted-foreground">{k}</dt>
              <dd className="text-base font-semibold tabular-nums">{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </Card>
  );
}

/* ---------- what it runs on ---------- */

/** "Runs on: Cevanos" or "Runs on: your own AI key (OpenAI, GPT-5.4 Mini)". */
function EngineLine({ engine }: { engine: TriageSettingsResponse["engine"] }) {
  const manage = useCanManageAi();
  const own = engine === "own_key";
  const p = useTriageProvider(manage && own);
  if (!engine) return null;
  if (!own) return <p className="mb-4 text-xs text-muted-foreground">Runs on: Cevanos</p>;
  const c = p.data;
  const names = c?.configured
    ? [c.provider_name ?? c.provider, c.model_name ?? c.model].filter(Boolean).join(", ")
    : "";
  return (
    <p className="mb-4 text-xs text-muted-foreground">
      Runs on: your own AI key{names ? ` (${names})` : ""}
    </p>
  );
}

/* ---------- settings form ---------- */

type Draft = Omit<TriageSettings, "thresholds" | "escalation_keywords" | "language_skills"> & {
  /** Whole percents, as typed. */
  thresholds: Record<string, string>;
  /** One line per reason: `legal: lawyer, court`. */
  keywords: string;
  /** `de = german, fr = french`. */
  skills: string;
};

const toDraft = (s: TriageSettings): Draft => ({
  ...P2_DEFAULTS,
  ...s,
  keywords: keywordsToText(s.escalation_keywords),
  skills: skillsToText(s.language_skills),
  thresholds: Object.fromEntries(
    Object.entries(s.thresholds ?? {}).map(([k, v]) => [k, String(Math.round((v ?? 0) * 100))]),
  ),
});

function RangeNumber({
  label,
  value,
  min,
  max,
  disabled,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  disabled: boolean;
  onChange: (v: number) => void;
}) {
  const id = useId();
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="text-[13px] font-medium text-foreground-2">
        {label}
      </label>
      <Input
        id={id}
        type="number"
        inputMode="numeric"
        min={min}
        max={max}
        value={Number.isFinite(value) ? value : ""}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value === "" ? NaN : Number(e.target.value))}
      />
      <p className="text-xs text-muted-foreground">
        {min} to {max}
      </p>
    </div>
  );
}

function TriageForm({ data }: { data: TriageSettingsResponse }) {
  const manage = useCanManageAi();
  const save = useSaveTriageSettings();
  const [v, setV] = useState<Draft>(() => toDraft(data.settings));
  const [err, setErr] = useState<string | null>(null);
  const set = <K extends keyof Draft>(k: K, x: Draft[K]) => setV((s) => ({ ...s, [k]: x }));

  const connected = data.ai_state === "ok";
  const ownKey = data.engine === "own_key";
  const canEdit = manage;
  const pickerOff = !canEdit || !connected;

  const toggleIn = <T extends string>(list: T[], item: T): T[] =>
    list.includes(item) ? list.filter((x) => x !== item) : [...list, item];

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const thresholds: Record<string, number> = {};
    for (const [k, raw] of Object.entries(v.thresholds)) {
      const n = Number(raw);
      if (
        raw.trim() === "" ||
        !Number.isFinite(n) ||
        n / 100 < thresholdMin(k) ||
        n / 100 > THRESHOLD_MAX
      ) {
        return setErr(
          `${CAPABILITY_LABEL[k as keyof typeof CAPABILITY_LABEL] ?? k}: the threshold is ${Math.round(thresholdMin(k) * 100)} to ${THRESHOLD_MAX * 100}%.`,
        );
      }
      thresholds[k] = Math.round(n) / 100;
    }
    const whole = (n: number, lo: number, hi: number) => Number.isInteger(n) && n >= lo && n <= hi;
    if (!whole(v.retention_days, 30, 730)) return setErr("Keep results for 30 to 730 days.");
    if (!whole(v.debounce_seconds, 0, 600)) return setErr("Wait 0 to 600 seconds after a reply.");
    if (!whole(v.max_runs_per_ticket_day, 1, 50)) {
      return setErr("Runs per ticket per day: 1 to 50.");
    }
    if (v.mode === "automatic" && !data.automatic_allowed) {
      return setErr("Automatic is not available yet.");
    }
    const kw = textToKeywords(v.keywords, ESCALATION_REASONS);
    if (kw.bad.length) {
      return setErr(
        `Escalation words: start each line with a reason (${ESCALATION_REASONS.join(", ")}) and a colon. Check: ${kw.bad[0]}`,
      );
    }
    const sk = textToSkills(v.skills);
    if (sk.bad.length) return setErr(`Languages: write them as "de = german". Check: ${sk.bad[0]}`);
    setErr(null);
    const { keywords: _k, skills: _s, ...rest } = v;
    void _k;
    void _s;
    const next: TriageSettings = {
      ...rest,
      thresholds,
      escalation_keywords: kw.value,
      language_skills: sk.value,
    };
    // A workspace saved before Phase 2 has no value for these: only send them once they differ.
    const base: TriageSettings = {
      ...P2_DEFAULTS,
      escalation_keywords: {},
      language_skills: {},
      ...data.settings,
    } as TriageSettings;
    const patch = changedSettings(base, next);
    if (Object.keys(patch).length === 0) return toast.message("Nothing changed");
    save.mutate(patch, {
      onSuccess: () => toast.success("AI Triage settings saved"),
      onError: (x) => toast.error(aiError(x)),
    });
  };

  return (
    <Card className="p-5">
      <EngineLine engine={data.engine} />
      {!connected && (
        <p
          role="status"
          className="mb-4 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2 text-sm text-warning"
        >
          {data.ai_state === "daily_cap" && ownKey
            ? "Today's daily limit for your AI key is reached. AI Triage waits until midnight UTC."
            : data.ai_state === "key_unreadable" && ownKey
              ? "Your AI key can't be read anymore. Enter it again under AI provider."
              : "Connect Cevanos to use AI Triage, or add your own AI key under AI provider. Other settings can still be saved."}
        </p>
      )}
      <form noValidate onSubmit={submit} className="space-y-6">
        <fieldset disabled={pickerOff} className="space-y-2">
          <legend className="mb-1.5 text-[13px] font-medium text-foreground-2">Mode</legend>
          <div role="radiogroup" aria-label="Mode" className="grid gap-2 sm:grid-cols-2">
            {MODES.map((m) => {
              const blocked = m === "automatic" && !data.automatic_allowed;
              const checked = v.mode === m;
              return (
                // The name is the mode's label two levels down, which the rule can't follow.
                // eslint-disable-next-line jsx-a11y/label-has-associated-control
                <label
                  key={m}
                  className={cn(
                    "flex cursor-pointer items-start gap-2.5 rounded-lg border p-3 text-sm",
                    checked ? "border-primary bg-primary-soft/50" : "border-border",
                    (blocked || pickerOff) && "cursor-not-allowed opacity-60",
                  )}
                >
                  <input
                    type="radio"
                    name="triage-mode"
                    className="mt-1 accent-[var(--primary)]"
                    checked={checked}
                    disabled={blocked || pickerOff}
                    onChange={() => set("mode", m)}
                  />
                  <span className="min-w-0">
                    <span className="font-medium">
                      {MODE_LABEL[m].label}
                      {blocked && (
                        <span className="ml-2 text-xs font-normal text-muted-foreground">
                          Not available yet
                        </span>
                      )}
                    </span>
                    <span className="block text-xs text-muted-foreground">
                      {MODE_LABEL[m].hint}
                    </span>
                  </span>
                </label>
              );
            })}
          </div>
        </fieldset>

        <fieldset disabled={!canEdit} className="space-y-2">
          <legend className="mb-1.5 text-[13px] font-medium text-foreground-2">
            What the AI works out, and how sure it must be
          </legend>
          <ul className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
            {TRIAGE_CAPABILITIES.filter((c) => !P2_CAPS.has(c)).map((c) => {
              const on = v.capabilities.includes(c);
              return (
                <li key={c} className="flex items-center gap-2 text-sm">
                  <label className="flex min-w-0 flex-1 items-center gap-2">
                    <input
                      type="checkbox"
                      className="accent-[var(--primary)]"
                      checked={on}
                      onChange={() => set("capabilities", toggleIn(v.capabilities, c))}
                    />
                    <span className="truncate">{CAPABILITY_LABEL[c]}</span>
                  </label>
                  <Input
                    type="number"
                    inputMode="numeric"
                    aria-label={`${CAPABILITY_LABEL[c]} threshold in percent`}
                    min={THRESHOLD_MIN * 100}
                    max={THRESHOLD_MAX * 100}
                    className="h-8 w-20"
                    disabled={!on}
                    value={v.thresholds[c] ?? ""}
                    onChange={(e) => set("thresholds", { ...v.thresholds, [c]: e.target.value })}
                  />
                  <span className="text-xs text-muted-foreground">%</span>
                </li>
              );
            })}
          </ul>
        </fieldset>

        <fieldset disabled={!canEdit} className="space-y-2">
          <legend className="mb-1.5 text-[13px] font-medium text-foreground-2">
            Also look for (and how sure it must be)
          </legend>
          <ul className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
            {TRIAGE_PHASE2_CAPABILITIES.map((c) => {
              const on = v.capabilities.includes(c);
              return (
                <li key={c} className="flex items-center gap-2 text-sm">
                  <label className="flex min-w-0 flex-1 items-center gap-2">
                    <input
                      type="checkbox"
                      className="accent-[var(--primary)]"
                      checked={on}
                      onChange={() => set("capabilities", toggleIn(v.capabilities, c))}
                    />
                    <span className="truncate">{CAPABILITY_LABEL[c]}</span>
                  </label>
                  <Input
                    type="number"
                    inputMode="numeric"
                    aria-label={`${CAPABILITY_LABEL[c]} threshold in percent`}
                    min={THRESHOLD_MIN * 100}
                    max={THRESHOLD_MAX * 100}
                    className="h-8 w-20"
                    disabled={!on}
                    value={v.thresholds[c] ?? ""}
                    onChange={(e) => set("thresholds", { ...v.thresholds, [c]: e.target.value })}
                  />
                  <span className="text-xs text-muted-foreground">%</span>
                </li>
              );
            })}
          </ul>
        </fieldset>

        <fieldset disabled={!canEdit} className="space-y-2">
          <legend className="mb-1.5 text-[13px] font-medium text-foreground-2">
            Next steps (and how sure it must be)
          </legend>
          <ul className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
            {TRIAGE_PHASE3_CAPABILITIES.map((c) => {
              const on = v.capabilities.includes(c);
              return (
                <li key={c} className="flex items-center gap-2 text-sm">
                  <label className="flex min-w-0 flex-1 items-center gap-2">
                    <input
                      type="checkbox"
                      className="accent-[var(--primary)]"
                      checked={on}
                      onChange={() => set("capabilities", toggleIn(v.capabilities, c))}
                    />
                    <span className="truncate">{CAPABILITY_LABEL[c]}</span>
                  </label>
                  <Input
                    type="number"
                    inputMode="numeric"
                    aria-label={`${CAPABILITY_LABEL[c]} threshold in percent`}
                    min={Math.round(thresholdMin(c) * 100)}
                    max={THRESHOLD_MAX * 100}
                    className="h-8 w-20"
                    disabled={!on}
                    value={v.thresholds[c] ?? ""}
                    onChange={(e) => set("thresholds", { ...v.thresholds, [c]: e.target.value })}
                  />
                  <span className="text-xs text-muted-foreground">%</span>
                </li>
              );
            })}
          </ul>
        </fieldset>

        <fieldset disabled={!canEdit} className="space-y-2">
          <legend className="mb-1.5 text-[13px] font-medium text-foreground-2">
            Triage tickets from these channels
          </legend>
          <div className="flex flex-wrap gap-x-4 gap-y-1.5">
            {TRIAGE_CHANNELS.map((c) => (
              <label key={c} className="flex items-center gap-1.5 text-sm capitalize">
                <input
                  type="checkbox"
                  className="accent-[var(--primary)]"
                  checked={v.channels.includes(c)}
                  onChange={() => set("channels", toggleIn(v.channels, c))}
                />
                {c}
              </label>
            ))}
          </div>
          <p className="text-xs text-muted-foreground">
            Imported tickets are never triaged. Phone is off unless you turn it on here.
          </p>
        </fieldset>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="triage-keywords" className="text-[13px] font-medium text-foreground-2">
              Escalation words
            </label>
            <Textarea
              id="triage-keywords"
              rows={4}
              disabled={!canEdit}
              placeholder={"legal: lawyer, court\nchargeback: dispute the charge"}
              value={v.keywords}
              onChange={(e) => set("keywords", e.target.value)}
            />
            <p className="text-xs text-muted-foreground">
              One line per reason ({ESCALATION_REASONS.join(", ")}). Leave empty to use the built-in
              words.
            </p>
          </div>
          <div className="space-y-1">
            <label htmlFor="triage-skills" className="text-[13px] font-medium text-foreground-2">
              Language skills
            </label>
            <Input
              id="triage-skills"
              disabled={!canEdit}
              placeholder="de = german, fr = french"
              value={v.skills}
              onChange={(e) => set("skills", e.target.value)}
            />
            <p className="text-xs text-muted-foreground">
              A ticket in the language needs an agent with that skill.
            </p>
          </div>
        </div>

        <div className="space-y-3">
          {TOGGLES_P2.map(([k, label, dflt]) => (
            <div key={k} className="flex items-start gap-3">
              <Switch
                checked={Boolean(v[k] ?? dflt)}
                onChange={(on) => set(k, on as never)}
                labelledBy={`triage-${k}`}
                disabled={!canEdit}
              />
              <p id={`triage-${k}`} className="min-w-0 text-sm">
                {label}
              </p>
            </div>
          ))}
          {TOGGLES_P3.map(([k, label, help]) => {
            // The similar-ticket index lives in Cevanos: it does nothing on an own key.
            const noIndex = k === "similar_index" && ownKey;
            return (
              <div key={k} className={cn("flex items-start gap-3", noIndex && "opacity-60")}>
                <Switch
                  checked={Boolean(v[k])}
                  onChange={(on) => set(k, on as never)}
                  labelledBy={`triage-${k}`}
                  disabled={!canEdit || noIndex}
                />
                <div className="min-w-0">
                  <p id={`triage-${k}`} className="text-sm">
                    {label}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {noIndex
                      ? "Needs Cevanos. On your own AI key, CeDesk finds possibly related tickets itself."
                      : help}
                  </p>
                </div>
              </div>
            );
          })}
          {TOGGLES.map(([k, label]) => (
            <div key={k} className="flex items-start gap-3">
              <Switch
                checked={Boolean(v[k])}
                onChange={(on) => set(k, on as never)}
                labelledBy={`triage-${k}`}
                disabled={!canEdit}
              />
              <p id={`triage-${k}`} className="min-w-0 text-sm">
                {label}
              </p>
            </div>
          ))}
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <RangeNumber
            label="Keep results (days)"
            value={v.retention_days}
            min={30}
            max={730}
            disabled={!canEdit}
            onChange={(n) => set("retention_days", n)}
          />
          <RangeNumber
            label="Wait after a reply (seconds)"
            value={v.debounce_seconds}
            min={0}
            max={600}
            disabled={!canEdit}
            onChange={(n) => set("debounce_seconds", n)}
          />
          <RangeNumber
            label="Runs per ticket per day"
            value={v.max_runs_per_ticket_day}
            min={1}
            max={50}
            disabled={!canEdit}
            onChange={(n) => set("max_runs_per_ticket_day", n)}
          />
        </div>

        {err && (
          <p role="alert" className="text-sm text-danger">
            {err}
          </p>
        )}
        <Button type="submit" loading={save.isPending} disabled={!canEdit}>
          Save
        </Button>
      </form>
    </Card>
  );
}
