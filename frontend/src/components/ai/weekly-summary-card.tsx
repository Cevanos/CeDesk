"use client";

import { CalendarDays, Lightbulb, RefreshCw, Settings2 } from "lucide-react";
import { Component, type ReactNode, useState } from "react";

import { AiDisabledNote, AiGate } from "@/components/ai/gate";
import { AiBadge } from "@/components/ui/ai";
import { Button, Card, Input, Select, Skeleton } from "@/components/ui/primitives";
import {
  useAiSummary,
  useAiSummarySettings,
  useRegenerateAiSummary,
  useSaveAiSummarySettings,
} from "@/hooks/ai/content";
import { aiError } from "@/lib/ai";
import { ApiError } from "@/lib/api/client";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** The weekly AI summary at the top of the main reports pages. Hidden for roles that get 403. */
export function WeeklySummaryCard() {
  return (
    <CardBoundary>
      <AiGate feature="weekly_summary" fallback={(r) => <AiDisabledNote reason={r} />}>
        <SummaryBody />
      </AiGate>
    </CardBoundary>
  );
}

/** A bad summary hides this card only, never the whole Reports page. */
class CardBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    return this.state.failed ? null : this.props.children;
  }
}

const isPlainObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

const isScalar = (v: unknown): v is string | number =>
  (typeof v === "string" && v !== "") || (typeof v === "number" && Number.isFinite(v));

/** Turns the server's free-form `numbers` into [label, value] pairs: scalars, plus one level of plain objects. */
export function summaryNumbers(numbers: unknown): [string, string | number][] {
  if (!isPlainObject(numbers)) return [];
  const out: [string, string | number][] = [];
  for (const [k, v] of Object.entries(numbers)) {
    if (k === "period") continue; // shown on its own line

    if (isScalar(v)) out.push([k, v]);
    else if (isPlainObject(v)) {
      for (const [k2, v2] of Object.entries(v)) if (isScalar(v2)) out.push([k2, v2]);
    }
  }
  return out.map(([k, v], i) => [`${k.replace(/_/g, " ")}\u0000${i}`, v]);
}

/** Friendly display for a metric: "27.8 first reply sla met percent" -> "27.8%" / "First reply sla met". */
function formatMetric(label: string, v: string | number): { label: string; value: string } {
  let l = label;
  let value = typeof v === "number" ? String(Math.round(v * 10) / 10) : v;
  if (typeof v === "number" && / percent$/.test(l)) {
    l = l.replace(/ percent$/, "");
    value = `${value}%`;
  } else if (typeof v === "number" && / minutes$/.test(l)) {
    l = l.replace(/ minutes$/, "");
    const m = Math.round(v);
    value =
      m >= 1440
        ? `${Math.floor(m / 1440)}d ${Math.round((m % 1440) / 60)}h`
        : m >= 60
          ? `${Math.floor(m / 60)}h ${m % 60}m`
          : `${m}m`;
  } else if (typeof v === "number") {
    value = v.toLocaleString();
  }
  return { label: l, value };
}

function SummaryBody() {
  const [week, setWeek] = useState("");
  const q = useAiSummary(week);
  const regen = useRegenerateAiSummary();
  const [msg, setMsg] = useState<string | null>(null);
  const [showSettings, setShowSettings] = useState(false);

  if (q.isError && q.error instanceof ApiError && q.error.status === 403) return null;

  const s = q.data;
  const notEnough = !!s && /not_enough|too_few|no_data/i.test(s.state);
  const numbers = summaryNumbers(s?.numbers);

  const regenerate = () => {
    setMsg(null);
    regen.mutate(undefined, {
      onSuccess: () => setMsg("Making a new summary. It appears here in a moment."),
      onError: (e) =>
        setMsg(
          e instanceof ApiError && e.status === 429
            ? "A summary was made less than an hour ago. Try again later."
            : aiError(e),
        ),
    });
  };

  return (
    <Card className="mb-4 p-5">
      <div className="flex flex-wrap items-center gap-2 border-b border-border pb-3">
        <h2 className="text-sm font-semibold">Weekly summary</h2>
        <AiBadge>AI</AiBadge>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <label
            htmlFor="ws-week"
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
          >
            Week of
            <Input
              type="date"
              id="ws-week"
              className="h-8 w-40"
              value={week}
              onChange={(e) => setWeek(e.target.value)}
            />
          </label>
          <Button size="sm" variant="secondary" loading={regen.isPending} onClick={regenerate}>
            <RefreshCw className="size-3.5" aria-hidden /> Regenerate
          </Button>
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={showSettings}
            onClick={() => setShowSettings((v) => !v)}
          >
            <Settings2 className="size-3.5" aria-hidden /> Settings
          </Button>
        </div>
      </div>

      {showSettings && <SettingsPanel onDone={() => setShowSettings(false)} />}
      {msg && (
        <p role="status" className="mt-2 text-xs text-muted-foreground">
          {msg}
        </p>
      )}

      <div className="mt-4">
        {q.isPending ? (
          <Skeleton className="h-16" />
        ) : q.isError ? (
          <p role="alert" className="text-sm text-danger">
            {aiError(q.error)}
          </p>
        ) : !s ? (
          <p className="text-sm text-muted-foreground">
            No summary for this week yet. One is written each week, or press Regenerate.
          </p>
        ) : notEnough ? (
          <p className="text-sm text-muted-foreground">
            Not enough data: a week needs at least 5 tickets for a summary.
          </p>
        ) : (
          <div className="space-y-4">
            {s.text ? (
              <p className="max-w-3xl text-sm leading-relaxed text-foreground-2">{s.text}</p>
            ) : (
              <p className="text-sm text-muted-foreground">
                {s.reason || "The summary text isn't available right now."}
              </p>
            )}
            {s.suggestion && (
              <div className="flex gap-3 rounded-lg border border-l-2 border-border border-l-primary bg-surface-2/50 p-3">
                <Lightbulb className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden />
                <div className="text-sm leading-relaxed">
                  <p className="mb-0.5 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
                    Suggestion
                  </p>
                  {s.suggestion}
                </div>
              </div>
            )}
            {numbers.length > 0 && (
              <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
                {numbers.map(([k, v]) => {
                  const m = formatMetric(k.split("\u0000")[0] ?? k, v);
                  return (
                    <li
                      key={k}
                      className="rounded-lg border border-border bg-surface-2/40 px-3 py-2"
                    >
                      <div className="text-lg leading-tight font-semibold text-foreground tabular-nums">
                        {m.value}
                      </div>
                      <div
                        className="mt-0.5 truncate text-xs text-muted-foreground capitalize"
                        title={m.label}
                      >
                        {m.label}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
            {s.period && typeof s.period.from === "string" && typeof s.period.to === "string" && (
              <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <CalendarDays className="size-3.5" aria-hidden />
                {s.period.from} – {s.period.to}
              </p>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

function SettingsPanel({ onDone }: { onDone: () => void }) {
  const cur = useAiSummarySettings();
  const save = useSaveAiSummarySettings();
  const [day, setDay] = useState<number | null>(null);
  const [hour, setHour] = useState<number | null>(null);
  const d = day ?? cur.data?.day ?? 1;
  const h = hour ?? cur.data?.hour ?? 8;

  return (
    <div className="mt-3 flex flex-wrap items-end gap-3 rounded-lg border border-border bg-surface-2/60 p-3">
      <label htmlFor="ws-day" className="text-xs text-muted-foreground">
        Written on
        <Select
          id="ws-day"
          value={String(d)}
          onChange={(e) => setDay(Number(e.target.value))}
          options={DAYS.map((n, i) => ({ value: String(i + 1), label: n }))}
        />
      </label>
      <label htmlFor="ws-hour" className="text-xs text-muted-foreground">
        At (hour, 0 to 23)
        <Input
          id="ws-hour"
          type="number"
          min={0}
          max={23}
          className="w-24"
          value={h}
          onChange={(e) => setHour(Math.min(23, Math.max(0, Number(e.target.value) || 0)))}
        />
      </label>
      <Button
        size="sm"
        loading={save.isPending}
        onClick={() => save.mutate({ day: d, hour: h }, { onSuccess: onDone })}
      >
        Save
      </Button>
      {save.isError && (
        <p role="alert" className="text-xs text-danger">
          {aiError(save.error)}
        </p>
      )}
    </div>
  );
}
