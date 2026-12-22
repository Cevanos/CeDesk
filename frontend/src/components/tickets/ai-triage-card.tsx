"use client";

import { Check, ChevronDown, Pencil, RefreshCw, Undo2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { TriageAssistBlock, hasAssist } from "@/components/tickets/triage-assist";
import { AiBadge, AiMark } from "@/components/ui/ai";
import { Badge, Button, Input, Select } from "@/components/ui/primitives";
import { useAiBanner, useAiFeature } from "@/hooks/ai/feature";
import {
  useRetriage,
  useTicketTriage,
  useTriageFeedback,
  useTriageIntents,
} from "@/hooks/ai/triage";
import { useApproveAction, useRejectAction, useUndoAction } from "@/hooks/ai/work";
import { useCurrentUser } from "@/hooks/use-auth";
import { useTeams, useTicketTypes } from "@/hooks/use-workspace";
import { aiError, triageRunError } from "@/lib/ai";
import { ApiError } from "@/lib/api/client";
import {
  TRIAGE_EMOTIONS,
  TRIAGE_SENTIMENTS,
  TRIAGE_URGENCIES,
  type TriageFeedback,
  type TriageFeedbackField,
  type TriageProposal,
  type TriageRun,
} from "@/lib/api/triage-types";
import {
  COMPLEXITY_LABEL,
  PROPOSAL_STATE_LABEL,
  RUN_STATUS_LABEL,
  TRIGGER_LABEL,
  emotionLabel,
  humanizeKey,
  intentLabel,
  percent,
} from "@/lib/triage";
import { formatDateTime, timeAgo } from "@/lib/utils";

/** How long the Re-triage button rests after a 429 (the API allows one a minute per ticket). */
const COOLDOWN_MS = 60_000;

type Editor =
  | { kind: "select"; options: { value: string; label: string }[] }
  | { kind: "text" }
  | { kind: "tags" }
  | { kind: "bool" };

interface Names {
  type: (id: string) => string;
  team: (id: string) => string;
}

interface Row {
  field: TriageFeedbackField;
  label: string;
  value: string;
  confidence?: number | null;
  editor: Editor;
  /** What to send for `correct`. */
  toValue: (raw: string) => unknown;
  initial: string;
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const opts = (values: readonly string[], label: (v: string) => string = cap) =>
  values.map((v) => ({ value: v, label: label(v) }));

/** The predictions of a run as rows. Fields in `dropped` failed a check and are never shown. */
export function runRows(
  run: TriageRun,
  names: Names,
  intents: Parameters<typeof intentLabel>[1],
  intentOptions: { value: string; label: string }[],
  typeOptions: { value: string; label: string }[],
  teamOptions: { value: string; label: string }[],
): Row[] {
  const dropped = new Set(run.dropped ?? []);
  const c = run.confidences ?? {};
  const rows: Row[] = [];
  const text = (field: TriageFeedbackField, label: string, v: string | null | undefined) => {
    if (!v || dropped.has(field)) return;
    rows.push({
      field,
      label,
      value: v,
      confidence: c[field],
      editor: { kind: "text" },
      toValue: (r) => r.trim(),
      initial: v,
    });
  };
  const pick = (
    field: TriageFeedbackField,
    label: string,
    raw: string | null | undefined,
    shown: string,
    options: { value: string; label: string }[],
  ) => {
    if (!raw || dropped.has(field)) return;
    rows.push({
      field,
      label,
      value: shown,
      confidence: c[field],
      editor: { kind: "select", options },
      toValue: (r) => r,
      initial: raw,
    });
  };

  if (run.intent && !dropped.has("intent")) {
    pick(
      "intent",
      "Intent",
      run.intent,
      intentLabel(run.intent, intents),
      intentOptions.length ? intentOptions : [{ value: run.intent, label: run.intent }],
    );
  }
  text("category", "Category", run.category);
  pick("urgency", "Urgency", run.urgency, cap(run.urgency ?? ""), opts(TRIAGE_URGENCIES));
  pick("sentiment", "Sentiment", run.sentiment, cap(run.sentiment ?? ""), opts(TRIAGE_SENTIMENTS));
  if (run.emotion) {
    const strength =
      typeof run.emotion_intensity === "number"
        ? ` · ${percent(run.emotion_intensity)} strong`
        : "";
    pick(
      "emotion",
      "Emotion",
      run.emotion,
      `${emotionLabel(run.emotion)}${strength}`,
      opts(TRIAGE_EMOTIONS, emotionLabel),
    );
  }
  text("language", "Language", run.language);
  if (run.type_id) pick("type", "Type", run.type_id, names.type(run.type_id), typeOptions);
  if (run.suggested_team_id) {
    pick("team", "Team", run.suggested_team_id, names.team(run.suggested_team_id), teamOptions);
  }
  if (run.tags?.length && !dropped.has("tags")) {
    const v = run.tags.map((t) => t.value).join(", ");
    rows.push({
      field: "tags",
      label: "Tags",
      value: v,
      confidence: c.tags ?? Math.min(...run.tags.map((t) => t.confidence)),
      editor: { kind: "tags" },
      toValue: (r) =>
        r
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
      initial: v,
    });
  }
  if (run.entities?.length && !dropped.has("entities")) {
    rows.push({
      field: "entities",
      label: "Entities",
      value: run.entities.map((e) => `${e.kind}: ${e.value}`).join(", "),
      confidence: c.entities,
      editor: { kind: "text" },
      toValue: (r) => r.trim(),
      initial: "",
    });
  }
  if (typeof run.no_reply_needed === "boolean" && !dropped.has("no_reply_needed")) {
    rows.push({
      field: "no_reply_needed",
      label: "Reply",
      value: run.no_reply_needed
        ? `No reply needed${run.no_reply_kind ? ` (${run.no_reply_kind.replace("_", " ")})` : ""}`
        : "Needs a reply",
      confidence: c.no_reply_needed,
      editor: { kind: "bool" },
      toValue: (r) => r === "true",
      initial: String(run.no_reply_needed),
    });
  }
  if (run.summary && !dropped.has("summary")) {
    rows.push({
      field: "summary",
      label: "Summary",
      value: run.summary,
      confidence: c.summary,
      editor: { kind: "text" },
      toValue: (r) => r.trim(),
      initial: run.summary,
    });
  }
  return rows;
}

/** `applied.kept` is keyed by ticket column, which differs from the card's row names. */
const KEPT_KEY: Record<string, string> = {
  intent: "ai_intent",
  urgency: "ai_urgency",
  category: "topic",
  type: "type_id",
  team: "team_id",
};
export const isKept = (kept: Record<string, string> | null | undefined, field: string) =>
  Object.hasOwn(kept ?? {}, KEPT_KEY[field] ?? field);

/** A corrected raw value (intent key, type or team id, "true"/"false") as people read it. */
export function correctedLabel(row: Row, value: string) {
  if (row.editor.kind === "select")
    return row.editor.options.find((o) => o.value === value)?.label ?? value;
  if (row.editor.kind === "bool") return value === "true" ? "No reply needed" : "Needs a reply";
  return value;
}

/** The person's value when they corrected this field, else null. */
const correctedRaw = (feedback?: TriageFeedback) =>
  feedback?.verdict === "corrected" && feedback.correct_value != null
    ? String(feedback.correct_value)
    : null;

const FEEDBACK_BADGE: Record<string, { label: string; tone: "success" | "danger" }> = {
  accepted: { label: "Confirmed", tone: "success" },
  rejected: { label: "Marked wrong", tone: "danger" },
  corrected: { label: "Corrected", tone: "success" },
};

function FieldRow({
  row,
  run,
  feedback,
  ticketId,
  canCorrect,
}: {
  row: Row;
  run: TriageRun;
  feedback?: TriageFeedback;
  ticketId: string;
  canCorrect: boolean;
}) {
  const send = useTriageFeedback(ticketId);
  const corrected = correctedRaw(feedback);
  const shown = corrected != null ? correctedLabel(row, corrected) : row.value;
  const start = corrected ?? row.initial;
  const badge = feedback ? FEEDBACK_BADGE[feedback.verdict] : undefined;
  const [why, setWhy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(start);
  const reason = run.reasons?.[row.field];
  const evidence = run.evidence?.[row.field] ?? [];
  const kept = isKept(run.applied?.kept, row.field);

  const post = (verdict: "accept" | "reject" | "correct", value?: unknown) =>
    send.mutate(
      { field: row.field, verdict, ...(verdict === "correct" ? { value } : {}) },
      {
        onSuccess: () => {
          setEditing(false);
          toast.success(
            verdict === "correct" ? "Thanks, that is corrected" : "Thanks for the feedback",
          );
        },
        onError: (e) => toast.error(aiError(e)),
      },
    );

  return (
    <li className="py-2" title={reason || undefined}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="w-20 shrink-0 text-xs text-muted-foreground">{row.label}</span>
        <span className="min-w-0 flex-1 text-sm font-medium wrap-break-word">{shown}</span>
        {row.confidence != null && corrected == null && (
          <Badge title="How sure the AI is">{percent(row.confidence)}</Badge>
        )}
        {kept && <Badge tone="info">Kept: set by a person or rule</Badge>}
        {badge && <Badge tone={badge.tone}>{badge.label}</Badge>}
        <span className="flex items-center gap-0.5">
          <button
            type="button"
            aria-label={`Why ${row.label}?`}
            aria-expanded={why}
            onClick={() => setWhy((v) => !v)}
            className="rounded-md px-1.5 py-0.5 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground"
          >
            Why?
          </button>
          <button
            type="button"
            aria-label={`${row.label} is right`}
            disabled={send.isPending}
            onClick={() => post("accept")}
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-success-soft hover:text-success disabled:opacity-50"
          >
            <Check className="size-3.5" aria-hidden />
          </button>
          <button
            type="button"
            aria-label={`${row.label} is wrong`}
            disabled={send.isPending}
            onClick={() => post("reject")}
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-danger-soft hover:text-danger disabled:opacity-50"
          >
            <X className="size-3.5" aria-hidden />
          </button>
          {canCorrect && (
            <button
              type="button"
              aria-label={`Correct ${row.label}`}
              aria-expanded={editing}
              disabled={send.isPending}
              onClick={() => {
                if (!editing) setDraft(start);
                setEditing((v) => !v);
              }}
              className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-surface-2 hover:text-foreground disabled:opacity-50"
            >
              <Pencil className="size-3.5" aria-hidden />
            </button>
          )}
        </span>
      </div>
      {why && (
        <div className="mt-1 ml-23 space-y-1 text-xs text-muted-foreground">
          <p>{reason || "The AI gave no reason."}</p>
          {evidence.map((q, i) => (
            <blockquote key={i} className="border-l-2 border-border pl-2 italic">
              “{q}”
            </blockquote>
          ))}
        </div>
      )}
      {editing && (
        <div className="mt-2 ml-23 flex flex-wrap items-center gap-2">
          {row.editor.kind === "select" ? (
            <Select
              aria-label={`Correct ${row.label}`}
              className="w-56"
              value={draft}
              options={row.editor.options}
              onChange={(e) => setDraft(e.target.value)}
            />
          ) : row.editor.kind === "bool" ? (
            <Select
              aria-label={`Correct ${row.label}`}
              className="w-56"
              value={draft}
              options={[
                { value: "true", label: "No reply needed" },
                { value: "false", label: "Needs a reply" },
              ]}
              onChange={(e) => setDraft(e.target.value)}
            />
          ) : (
            <Input
              aria-label={`Correct ${row.label}`}
              className="h-9 w-64"
              value={draft}
              placeholder={row.editor.kind === "tags" ? "tag, another tag" : undefined}
              onChange={(e) => setDraft(e.target.value)}
            />
          )}
          <Button
            size="sm"
            loading={send.isPending}
            disabled={!draft.trim()}
            onClick={() => post("correct", row.toValue(draft))}
          >
            Save correction
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
            Cancel
          </Button>
        </div>
      )}
    </li>
  );
}

/** What a proposal would change, one short line each. */
export function describeChanges(p: TriageProposal, names: Names): [string, string][] {
  const out: [string, string][] = [];
  for (const [k, v] of Object.entries(p.proposed?.changes ?? {})) {
    if (v == null) continue;
    // Custom-field suggestions: `{ fields: { order_id: "1042" } }`, one line per field.
    if (k === "fields" && typeof v === "object" && !Array.isArray(v)) {
      for (const [fk, fv] of Object.entries(v as Record<string, unknown>)) {
        if (fv != null) out.push([humanizeKey(fk), String(fv)]);
      }
      continue;
    }
    const label =
      { priority: "Priority", team_id: "Team", type_id: "Type", tags: "Tags" }[k] ?? cap(k);
    const value =
      k === "team_id"
        ? names.team(String(v))
        : k === "type_id"
          ? names.type(String(v))
          : Array.isArray(v)
            ? v.join(", ")
            : typeof v === "object"
              ? JSON.stringify(v)
              : cap(String(v));
    out.push([label, value]);
  }
  return out;
}

function ProposalRow({ p, names, canEdit }: { p: TriageProposal; names: Names; canEdit: boolean }) {
  const approve = useApproveAction();
  const reject = useRejectAction();
  const undo = useUndoAction();
  const busy = approve.isPending || reject.isPending || undo.isPending;
  const open = p.state === "suggested" || p.state === "awaiting_approval";
  const changes = describeChanges(p, names);
  const fail = (e: unknown) => toast.error(aiError(e));

  return (
    <li className="rounded-lg border border-border p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <dl className="flex min-w-0 flex-1 flex-wrap gap-x-4 gap-y-0.5 text-sm">
          {changes.map(([k, v]) => (
            <div key={k} className="flex gap-1.5">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="font-medium wrap-break-word">{v}</dd>
            </div>
          ))}
          {changes.length === 0 && <dd className="font-medium">{p.kind}</dd>}
        </dl>
        {p.confidence != null && <Badge>{percent(p.confidence)}</Badge>}
        <Badge tone={open ? "info" : p.state === "done" ? "success" : "neutral"}>
          {PROPOSAL_STATE_LABEL[p.state] ?? p.state}
        </Badge>
      </div>
      {p.reason && <p className="mt-1 text-xs text-muted-foreground">{p.reason}</p>}
      {canEdit && open && (
        <div className="mt-2 flex gap-1.5">
          <Button
            size="sm"
            loading={approve.isPending}
            disabled={busy}
            onClick={() =>
              approve.mutate(
                { id: p.id },
                { onSuccess: () => toast.success("Approved"), onError: fail },
              )
            }
          >
            <Check className="size-3.5" aria-hidden /> Approve
          </Button>
          <Button
            size="sm"
            variant="ghost"
            loading={reject.isPending}
            disabled={busy}
            onClick={() =>
              reject.mutate(
                { id: p.id },
                { onSuccess: () => toast.success("Rejected"), onError: fail },
              )
            }
          >
            <X className="size-3.5" aria-hidden /> Reject
          </Button>
        </div>
      )}
      {canEdit && p.state === "done" && (
        <div className="mt-2">
          <Button
            size="sm"
            variant="outline"
            loading={undo.isPending}
            disabled={busy}
            onClick={() =>
              undo.mutate(p.id, { onSuccess: () => toast.success("Undone"), onError: fail })
            }
          >
            <Undo2 className="size-3.5" aria-hidden /> Undo
          </Button>
          <span className="ml-2 text-xs text-muted-foreground">Possible for 7 days.</span>
        </div>
      )}
    </li>
  );
}

/** What this run changed against the last one: "Changed: intent, urgency". */
export const changedText = (run: TriageRun) =>
  run.changed?.length ? `Changed: ${run.changed.map((c) => c.replace(/_/g, " ")).join(", ")}` : "";

function RunLine({ run }: { run: TriageRun }) {
  const bits = [run.intent, run.urgency, run.emotion].filter(Boolean).join(" · ");
  const changed = changedText(run);
  return (
    <li className="flex flex-wrap items-baseline gap-x-2 py-1 text-xs text-muted-foreground">
      <time dateTime={run.created_at} title={formatDateTime(run.created_at)}>
        {timeAgo(run.created_at)}
      </time>
      <span>{TRIGGER_LABEL[run.trigger] ?? run.trigger}</span>
      <span>{RUN_STATUS_LABEL[run.status] ?? run.status}</span>
      {changed && <span className="font-medium text-foreground-2">{changed}</span>}
      {bits && <span className="text-foreground-2">{bits}</span>}
    </li>
  );
}

/**
 * AI Triage on the ticket page: what the AI worked out, why, and proposals a person decides.
 * Hidden when the feature isn't available, when Observe results aren't for this person, or when
 * triage is off and nothing ever ran.
 */
export function AiTriageCard({ ticketId }: { ticketId: string }) {
  const feature = useAiFeature("triage");
  // Triage usable without Cevanos means it runs on the workspace's own AI key.
  const ownKey = useAiBanner().state === "not_connected";
  const q = useTicketTriage(ticketId, feature.usable);
  const { perms } = useCurrentUser();
  const retriage = useRetriage(ticketId);
  const intents = useTriageIntents(feature.usable);
  const types = useTicketTypes();
  const teams = useTeams();
  const [showHistory, setShowHistory] = useState(false);
  const [coolUntil, setCoolUntil] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  // Re-enable the button when the 60 s rest ends.
  useEffect(() => {
    if (coolUntil <= Date.now()) return;
    const id = setTimeout(() => setNow(Date.now()), coolUntil - Date.now() + 50);
    return () => clearTimeout(id);
  }, [coolUntil]);

  const data = q.data;
  if (!feature.usable || !data || !data.visible || data.feature !== "available") return null;
  if (data.state === "none" && data.mode === "off") return null;

  const typeName = new Map((types.data ?? []).map((t) => [t.id, t.name]));
  const teamName = new Map((teams.data ?? []).map((t) => [t.id, t.name]));
  const names: Names = {
    type: (id) => typeName.get(id) ?? "Unknown type",
    team: (id) => teamName.get(id) ?? "Unknown team",
  };
  const cooling = coolUntil > now;

  const rerun = () =>
    retriage.mutate(undefined, {
      onSuccess: () => toast.success("Triaging…"),
      onError: (e) => {
        if (e instanceof ApiError && e.status === 429) {
          setNow(Date.now());
          setCoolUntil(Date.now() + COOLDOWN_MS);
        }
        toast.error(triageRunError(e));
      },
    });

  const run = data.latest;
  // `feedback` is newest first, so the first match is the latest verdict on this run.
  const feedbackOf = (f: string) =>
    data.feedback.find((x) => x.field === f && x.run_id === run?.id);
  const intentOptions = (intents.data ?? [])
    .filter((i) => i.active || i.key === run?.intent)
    .map((i) => ({ value: i.key, label: i.label }));
  const rows = run
    ? runRows(
        run,
        names,
        intents.data,
        intentOptions,
        (types.data ?? []).map((t) => ({ value: t.id, label: t.name })),
        (teams.data ?? []).map((t) => ({ value: t.id, label: t.name })),
      )
    : [];
  const proposals = data.proposals;
  const older = data.runs.filter((r) => r.id !== run?.id);

  return (
    <section
      className="ai-frame relative overflow-hidden rounded-xl p-3.5 shadow-card"
      aria-label="AI Triage"
    >
      {data.state === "pending" && (
        <div aria-hidden className="absolute inset-x-0 top-0 h-0.5 ai-shimmer" />
      )}
      <div className="flex flex-wrap items-center gap-2">
        <AiMark />
        <h2 className="text-sm font-semibold">AI Triage</h2>
        <AiBadge className="hidden sm:inline-flex">{ownKey ? "Your AI key" : "Cevanos"}</AiBadge>
        {data.mode === "observe" && <Badge tone="info">Observe</Badge>}
        <div className="ml-auto">
          {(data.state === "failed" || data.state === "done" || data.state === "none") && (
            <Button
              size="sm"
              variant={data.state === "failed" ? "ai" : "outline"}
              loading={retriage.isPending}
              disabled={cooling || !perms.editTicket}
              title={cooling ? "You can triage a ticket once a minute" : undefined}
              onClick={rerun}
            >
              <RefreshCw className="size-3.5" aria-hidden />
              {data.state === "failed"
                ? "Retry"
                : data.state === "none"
                  ? "Triage now"
                  : "Triage again"}
            </Button>
          )}
        </div>
      </div>

      {data.state === "pending" && (
        <p role="status" className="mt-2 text-xs text-muted-foreground">
          Triaging…
        </p>
      )}
      {data.state === "held" && (
        <p role="status" className="mt-2 text-xs text-muted-foreground">
          Waiting. It runs a moment after the customer&apos;s last message.
        </p>
      )}
      {data.state === "failed" && (
        <p role="alert" className="mt-2 text-sm text-danger">
          AI Triage couldn&apos;t run.
          {run?.error ? <span className="text-muted-foreground"> {run.error}</span> : null}
        </p>
      )}
      {data.state === "none" && (
        <p className="mt-2 text-xs text-muted-foreground">
          This ticket hasn&apos;t been triaged yet.
        </p>
      )}

      {data.state === "done" && run && (
        <>
          {run.status !== "applied" && (
            <p className="mt-2 text-xs text-muted-foreground">
              {RUN_STATUS_LABEL[run.status] ?? run.status}
            </p>
          )}
          {run.history_signals?.repeat_issue && (
            <p className="mt-2">
              <Badge tone="warning">Repeat issue</Badge>
            </p>
          )}
          {(run.complexity || run.required_skills?.length || run.examples_used) && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {run.complexity && (
                <Badge tone={run.complexity === "complex" ? "warning" : "neutral"}>
                  {COMPLEXITY_LABEL[run.complexity] ?? run.complexity}
                </Badge>
              )}
              {run.required_skills?.map((sk) => (
                <Badge key={sk.value} tone="primary" title="Skill this ticket needs">
                  Skill: {sk.value}
                </Badge>
              ))}
              {run.examples_used ? (
                <span className="text-xs text-muted-foreground">
                  learned from {run.examples_used} correction{run.examples_used === 1 ? "" : "s"}
                </span>
              ) : null}
            </div>
          )}
          <p className="mt-1 flex flex-wrap gap-x-2 text-xs text-muted-foreground">
            <span>
              {TRIGGER_LABEL[run.trigger] ?? run.trigger} ·{" "}
              <time dateTime={run.created_at} title={formatDateTime(run.created_at)}>
                {timeAgo(run.created_at)}
              </time>
            </span>
            {run.changed?.length ? <span>{changedText(run)}</span> : null}
          </p>
          {rows.length > 0 ? (
            <ul className="mt-2 divide-y divide-border">
              {rows.map((r) => (
                <FieldRow
                  key={`${run.id}-${r.field}`}
                  row={r}
                  run={run}
                  feedback={feedbackOf(r.field)}
                  ticketId={ticketId}
                  canCorrect={perms.editTicket}
                />
              ))}
            </ul>
          ) : (
            <p className="mt-2 text-xs text-muted-foreground">
              The AI had nothing it was sure enough about.
            </p>
          )}
        </>
      )}

      {data.state === "done" && hasAssist(data.assist) && (
        <TriageAssistBlock
          ticketId={ticketId}
          assist={data.assist}
          canRun={perms.reply}
          canReply={perms.reply}
          showAi
        />
      )}

      {proposals.length > 0 && (
        <div className="mt-3">
          <h3 className="mb-1.5 text-xs font-semibold text-muted-foreground">Proposed changes</h3>
          <ul className="space-y-2">
            {proposals.map((p) => (
              <ProposalRow key={p.id} p={p} names={names} canEdit={perms.editTicket} />
            ))}
          </ul>
        </div>
      )}

      {older.length > 0 && (
        <div className="mt-3">
          <button
            type="button"
            aria-expanded={showHistory}
            onClick={() => setShowHistory((v) => !v)}
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ChevronDown className={showHistory ? "size-3.5 rotate-180" : "size-3.5"} aria-hidden />
            History ({older.length})
          </button>
          {showHistory && (
            <ul className="mt-1 divide-y divide-border">
              {older.map((r) => (
                <RunLine key={r.id} run={r} />
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
