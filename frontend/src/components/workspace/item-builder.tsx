"use client";

import { Plus, Trash2 } from "lucide-react";
import { useId, useState } from "react";

import { PRIORITIES, PRIORITY_LABEL, STATUSES, STATUS_LABEL } from "@/components/tickets/badges";
import { Button, Input, Select, Textarea } from "@/components/ui/primitives";
import {
  type CatalogRef,
  ContactFieldEditor,
  DurationInput,
  EmailBodyField,
  MemberSelect,
  OP_LABEL,
  SegmentsPicker,
  useCatalogEnum,
  WebhookSelect,
  YesNo,
} from "@/components/workspace/automation-fields";
import { useTriageIntents } from "@/hooks/ai/triage";
import { useRules, useTeams, useTicketTypes } from "@/hooks/use-workspace";
import { ESCALATION_REASONS, TRIAGE_EMOTIONS, TRIAGE_URGENCIES } from "@/lib/api/triage-types";
import type { TimerSince } from "@/lib/api/types";
import { formatMinutes } from "@/lib/automation/graph";
import { EMOTION_LABEL, escalationLabel } from "@/lib/triage";

/**
 * Editor for the small `{kind, ...}` objects that rules (conditions, actions)
 * and macros (steps) are made of. The kinds and their fields come from the API
 * documentation for RuleIn / MacroIn.
 */
export type Item = Record<string, unknown> & { kind: string };

type FieldSpec =
  | { key: string; label: string; type: "text" | "textarea" | "words" | "bool" }
  | {
      key: string;
      label: string;
      type: "select" | "multi";
      options: { value: string; label: string }[];
      /** Prefer the values the server catalog lists for this parameter, when it has loaded. */
      catalog?: CatalogRef;
    }
  | { key: string; label: string; type: "types" | "teams" | "members" | "webhooks" | "segments" }
  /** AI Triage: several of the workspace's intents / ticket types / teams. */
  | { key: string; label: string; type: "intents" | "typesMulti" | "teamsMulti" }
  /** A 0 to 100 box that is sent as a fraction (0 to 1). `required` keeps the key always set. */
  | { key: string; label: string; type: "percent"; required?: boolean }
  /** Another time-passed rule (for `rule_ran`). */
  | { key: string; label: string; type: "rules" }
  | { key: string; label: string; type: "emailbody" }
  | { key: string; label: string; type: "yesno"; yes?: string; no?: string }
  | { key: string; label: string; type: "duration"; min: number; max?: number }
  /** Edits several keys of the item at once (contact_field: key, op, value). */
  | { key: string; label: string; type: "contactField" };

export interface KindSpec {
  kind: string;
  label: string;
  fields: FieldSpec[];
  /** Starting values for a new item of this kind. */
  initial: Record<string, unknown>;
  /** At most one of these per list (macro reply / note). */
  single?: boolean;
  /** Needs AI Triage's answer, so a rule can't use it on a new ticket (`created`). */
  ai?: boolean;
  /** Phase 2: the server accepts it only on the `ai_triaged` event. */
  aiTriagedOnly?: boolean;
}

const opts = (values: readonly string[], label?: (v: string) => string) =>
  values.map((v) => ({ value: v, label: label ? label(v) : v[0]!.toUpperCase() + v.slice(1) }));

const STATUS_OPTS = opts(STATUSES, (v) => STATUS_LABEL[v as keyof typeof STATUS_LABEL]);
const PRIORITY_OPTS = opts(PRIORITIES, (v) => PRIORITY_LABEL[v as keyof typeof PRIORITY_LABEL]);
const CHANNEL_OPTS = opts(["email", "web", "portal", "api", "chat", "phone"]);
const SENTIMENT_OPTS = opts(["negative", "neutral", "positive"]);
const SLA_STATE_OPTS = [
  { value: "on_track", label: "On track" },
  { value: "close", label: "Close to breach" },
  { value: "breached", label: "Breached" },
];

export const CONDITION_KINDS: KindSpec[] = [
  {
    kind: "text_contains_any",
    label: "Subject or customer message contains",
    fields: [{ key: "words", label: "Words (comma separated)", type: "words" }],
    initial: { words: [] },
  },
  {
    kind: "channel_in",
    label: "Channel is",
    fields: [{ key: "channels", label: "Channels", type: "multi", options: CHANNEL_OPTS }],
    initial: { channels: [] },
  },
  {
    kind: "to_address_contains",
    label: "Sent to an address containing",
    fields: [{ key: "text", label: "Text", type: "text" }],
    initial: { text: "" },
  },
  {
    kind: "status_in",
    label: "Status is",
    fields: [{ key: "statuses", label: "Statuses", type: "multi", options: STATUS_OPTS }],
    initial: { statuses: [] },
  },
  {
    kind: "sentiment_in",
    label: "Sentiment is",
    fields: [{ key: "sentiments", label: "Sentiments", type: "multi", options: SENTIMENT_OPTS }],
    initial: { sentiments: [] },
  },
  {
    kind: "sla_in",
    label: "SLA is",
    fields: [{ key: "states", label: "SLA states", type: "multi", options: SLA_STATE_OPTS }],
    initial: { states: ["breached"] },
  },
];

const CONFIDENCE_OP_OPTS = [
  { value: "more_than", label: "is more than" },
  { value: "less_than", label: "is less than" },
];

const TIME_OF_OPTS = [
  { value: "customer_reply", label: "the last customer reply" },
  { value: "agent_reply", label: "the last agent reply" },
];
const TIME_OP_OPTS = [
  { value: "more_than", label: "is more than" },
  { value: "less_than", label: "is less than" },
];

const REPLY_BY_OPTS = [
  { value: "human", label: "A person" },
  { value: "ai", label: "The AI" },
];

/** Conditions that came with time-passed rules. `rule_ran` is only for time-passed rules. */
const TIMER_CONDITION_KINDS: KindSpec[] = [
  {
    kind: "last_reply_by",
    label: "Our last reply was by",
    fields: [{ key: "by", label: "Our last reply was by", type: "multi", options: REPLY_BY_OPTS }],
    initial: { by: ["human"] },
  },
  {
    kind: "rule_ran",
    label: "Another timer rule already ran",
    fields: [
      { key: "negate", label: "Timer rule", type: "yesno", yes: "Has not run", no: "Has run" },
      { key: "rule_id", label: "Timer rule", type: "rules" },
    ],
    initial: { rule_id: "", negate: false },
  },
];

/** Phase 5 conditions, on top of the original six. */
const NEW_CONDITION_KINDS: KindSpec[] = [
  {
    kind: "contact_field",
    label: "Contact field",
    fields: [{ key: "key", label: "Contact field", type: "contactField" }],
    initial: { key: "", op: "equals", value: "" },
  },
  {
    kind: "contact_vip",
    label: "Customer is VIP",
    fields: [{ key: "value", label: "Customer is VIP", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "contact_in_segment",
    label: "Customer is in segment",
    fields: [
      { key: "negate", label: "Customer", type: "yesno", yes: "Is not in", no: "Is in" },
      { key: "segment_ids", label: "Segments (at most 10)", type: "segments" },
    ],
    initial: { segment_ids: [], negate: false },
  },
  {
    kind: "time_since",
    label: "Time since the last reply",
    fields: [
      {
        key: "of",
        label: "Time since",
        type: "select",
        options: TIME_OF_OPTS,
        catalog: { group: "conditions", kind: "time_since", key: "of" },
      },
      {
        key: "op",
        label: "Compared with",
        type: "select",
        options: TIME_OP_OPTS,
        catalog: { group: "conditions", kind: "time_since", key: "op" },
      },
      { key: "minutes", label: "Time", type: "duration", min: 1 },
    ],
    initial: { of: "customer_reply", op: "more_than", minutes: 1440 },
  },
  {
    kind: "snoozed",
    label: "Ticket is snoozed",
    fields: [{ key: "value", label: "Ticket is snoozed", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "has_followers",
    label: "Ticket has followers",
    fields: [{ key: "value", label: "Ticket has followers", type: "yesno" }],
    initial: { value: true },
  },
];

/** Phase 5 actions, on top of the original five. `call_webhook` needs `manage_access`. */
const NEW_ACTION_KINDS: KindSpec[] = [
  {
    kind: "snooze",
    label: "Snooze for",
    fields: [{ key: "minutes", label: "Snooze for", type: "duration", min: 1, max: 525_600 }],
    initial: { minutes: 1440 },
  },
  {
    kind: "add_follower",
    label: "Add follower",
    fields: [{ key: "member_id", label: "Member", type: "members" }],
    initial: { member_id: "" },
  },
  {
    kind: "send_email",
    label: "Send email to the customer",
    fields: [{ key: "body", label: "Email", type: "emailbody" }],
    initial: { body: "" },
  },
  {
    kind: "call_webhook",
    label: "Call a webhook",
    fields: [{ key: "webhook_id", label: "Webhook", type: "webhooks" }],
    initial: { webhook_id: "" },
  },
];

const NEGATE_IN = { yes: "Is not", no: "Is" } as const;

/** Rule conditions that come with AI Triage. The `ai` ones need its answer: not on `created`. */
export const TRIAGE_CONDITION_KINDS: KindSpec[] = [
  {
    kind: "ai_intent_in",
    label: "AI intent is",
    ai: true,
    fields: [
      { key: "negate", label: "AI intent", type: "yesno", ...NEGATE_IN },
      { key: "intents", label: "Intents", type: "intents" },
      { key: "min_confidence", label: "At least this sure (%, optional)", type: "percent" },
    ],
    initial: { intents: [], negate: false },
  },
  {
    kind: "ai_category_in",
    label: "AI category is",
    ai: true,
    fields: [
      { key: "negate", label: "AI category", type: "yesno", ...NEGATE_IN },
      { key: "topics", label: "Categories (comma separated)", type: "words" },
    ],
    initial: { topics: [], negate: false },
  },
  {
    kind: "ai_urgency_in",
    label: "AI urgency is",
    ai: true,
    fields: [
      {
        key: "urgencies",
        label: "Urgencies",
        type: "multi",
        options: opts(TRIAGE_URGENCIES),
      },
      { key: "min_confidence", label: "At least this sure (%, optional)", type: "percent" },
    ],
    initial: { urgencies: ["urgent"] },
  },
  {
    kind: "ai_emotion_in",
    label: "Customer emotion is",
    ai: true,
    fields: [
      {
        key: "emotions",
        label: "Emotions",
        type: "multi",
        options: opts(TRIAGE_EMOTIONS, (v) => EMOTION_LABEL[v as keyof typeof EMOTION_LABEL]),
      },
      { key: "min_intensity", label: "At least this strong (%, optional)", type: "percent" },
    ],
    initial: { emotions: ["angry"] },
  },
  {
    kind: "ai_confidence",
    label: "AI confidence",
    ai: true,
    fields: [
      {
        key: "field",
        label: "AI answer",
        type: "select",
        options: opts([
          "intent",
          "category",
          "urgency",
          "sentiment",
          "emotion",
          "language",
          "type",
          "team",
          "tags",
        ]),
      },
      { key: "op", label: "Compared with", type: "select", options: CONFIDENCE_OP_OPTS },
      { key: "value", label: "Confidence (%)", type: "percent", required: true },
    ],
    initial: { field: "intent", op: "more_than", value: 0.9 },
  },
  {
    kind: "ai_no_reply_needed",
    label: "AI says no reply is needed",
    ai: true,
    fields: [{ key: "value", label: "No reply needed", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "topic_in",
    label: "Topic is",
    fields: [
      { key: "negate", label: "Topic", type: "yesno", ...NEGATE_IN },
      { key: "topics", label: "Topics (comma separated)", type: "words" },
    ],
    initial: { topics: [], negate: false },
  },
  {
    kind: "language_in",
    label: "Language is",
    fields: [
      { key: "negate", label: "Language", type: "yesno", ...NEGATE_IN },
      { key: "languages", label: "Languages (comma separated, e.g. en, pt-BR)", type: "words" },
    ],
    initial: { languages: [], negate: false },
  },
  {
    kind: "priority_in",
    label: "Priority is",
    fields: [
      { key: "negate", label: "Priority", type: "yesno", ...NEGATE_IN },
      { key: "priorities", label: "Priorities", type: "multi", options: PRIORITY_OPTS },
    ],
    initial: { priorities: [], negate: false },
  },
  {
    kind: "type_in",
    label: "Ticket type is",
    fields: [
      { key: "negate", label: "Ticket type", type: "yesno", ...NEGATE_IN },
      { key: "type_ids", label: "Types", type: "typesMulti" },
    ],
    initial: { type_ids: [], negate: false },
  },
  {
    kind: "team_in",
    label: "Team is",
    fields: [
      { key: "negate", label: "Team", type: "yesno", ...NEGATE_IN },
      { key: "team_ids", label: "Teams", type: "teamsMulti" },
    ],
    initial: { team_ids: [], negate: false },
  },
  {
    kind: "tag_in",
    label: "Ticket has tags",
    fields: [
      { key: "tags", label: "Tags (comma separated)", type: "words" },
      { key: "all", label: "Match", type: "yesno", yes: "All of them", no: "Any of them" },
    ],
    initial: { tags: [], all: false },
  },
];

/**
 * Phase 2 conditions. All but `sla_risk_in` work only on the `ai_triaged` event (the server refuses
 * them on others). `sla_risk_in` is CeDesk's own score: any event, no AI needed.
 */
export const TRIAGE2_CONDITION_KINDS: KindSpec[] = [
  {
    kind: "ai_escalation",
    label: "AI: escalation (reasons)",
    ai: true,
    aiTriagedOnly: true,
    fields: [
      {
        key: "reasons",
        label: "Reasons (none selected = any)",
        type: "multi",
        options: opts(ESCALATION_REASONS, escalationLabel),
      },
    ],
    initial: { reasons: [] },
  },
  {
    kind: "ai_spam",
    label: "AI: looks like spam",
    ai: true,
    aiTriagedOnly: true,
    fields: [{ key: "value", label: "Looks like spam", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "ai_missing_info",
    label: "AI: information missing",
    ai: true,
    aiTriagedOnly: true,
    fields: [{ key: "value", label: "Information missing", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "ai_sensitive_data",
    label: "AI: sensitive data",
    ai: true,
    aiTriagedOnly: true,
    fields: [{ key: "value", label: "Has sensitive data", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "ai_complexity_in",
    label: "AI: complexity is",
    ai: true,
    aiTriagedOnly: true,
    fields: [
      {
        key: "values",
        label: "Complexity",
        type: "multi",
        options: opts(["simple", "standard", "complex"]),
      },
    ],
    initial: { values: ["complex"] },
  },
  {
    kind: "ai_triage_changed",
    label: "AI: triage changed",
    ai: true,
    aiTriagedOnly: true,
    fields: [
      {
        key: "fields",
        label: "Changed fields (none selected = any)",
        type: "multi",
        options: [
          { value: "intent", label: "Intent" },
          { value: "category", label: "Category" },
          { value: "urgency", label: "Urgency" },
          { value: "sentiment", label: "Sentiment" },
          { value: "emotion", label: "Emotion" },
          { value: "language", label: "Language" },
          { value: "type_id", label: "Type" },
          { value: "suggested_team_id", label: "Suggested team" },
          { value: "complexity", label: "Complexity" },
        ],
      },
    ],
    initial: { fields: [] },
  },
  {
    kind: "ai_reopened",
    label: "AI: reopened by the customer",
    ai: true,
    aiTriagedOnly: true,
    fields: [{ key: "value", label: "Reopened by the customer", type: "yesno" }],
    initial: { value: true },
  },
  {
    kind: "ai_resolvable",
    label: "AI: can resolve it",
    ai: true,
    aiTriagedOnly: true,
    fields: [
      {
        key: "value",
        label: "AI can resolve it",
        type: "yesno",
        yes: "AI can resolve it",
        no: "AI can't resolve it",
      },
    ],
    initial: { value: true },
  },
  {
    kind: "sla_risk_in",
    label: "SLA risk is",
    fields: [
      {
        key: "risks",
        label: "Risk",
        type: "multi",
        options: opts(["low", "medium", "high"]),
      },
    ],
    initial: { risks: ["high"] },
  },
];

/** Actions only rules offer (not workflows or the sandbox). They don't need Cevanos. */
export const RULE_ONLY_ACTION_KINDS: KindSpec[] = [
  {
    kind: "notify_supervisors",
    label: "Notify supervisors",
    fields: [{ key: "note", label: "Note (optional, 200 characters)", type: "text" }],
    initial: { note: "" },
  },
  {
    kind: "mark_escalated",
    label: "Mark as escalated",
    fields: [
      {
        key: "reason",
        label: "Reason",
        type: "select",
        options: opts(ESCALATION_REASONS, escalationLabel),
      },
    ],
    initial: { reason: "legal" },
  },
];

/** Rule actions: the usual ones plus the two that raise a flag for a person. */
export function ruleActionKinds(canCallWebhook: boolean): KindSpec[] {
  return [...automationActionKinds(canCallWebhook), ...RULE_ONLY_ACTION_KINDS];
}

/**
 * The conditions a rule offers: the usual ones and, when AI Triage is available, its own.
 * A rule that already uses one keeps it shown, so it can still be read and changed.
 */
export function ruleConditionKinds(event: string, triage: boolean, current: Item[]): KindSpec[] {
  const base = automationConditionKinds(event);
  const used = new Set(current.map((c) => c.kind));
  return [
    ...base,
    ...TRIAGE_CONDITION_KINDS.filter(
      (k) => !(k.ai && event === "created") && (triage || used.has(k.kind)),
    ),
    ...TRIAGE2_CONDITION_KINDS.filter((k) =>
      k.aiTriagedOnly
        ? (triage && event === "ai_triaged") || used.has(k.kind)
        : // SLA risk is CeDesk's own: any event, with or without AI.
          true,
    ),
  ];
}

/**
 * Conditions a rule can use for its event. A new ticket has no SLA state to check yet,
 * so `sla_in` is only offered on the other events.
 */
export function conditionKindsFor(event: string): KindSpec[] {
  return event === "created" ? CONDITION_KINDS.filter((k) => k.kind !== "sla_in") : CONDITION_KINDS;
}

export const RULE_ACTION_KINDS: KindSpec[] = [
  {
    kind: "set_type",
    label: "Set ticket type",
    fields: [
      { key: "type_id", label: "Type", type: "types" },
      { key: "only_if_empty", label: "Only if the ticket has no type yet", type: "bool" },
    ],
    initial: { type_id: "", only_if_empty: false },
  },
  {
    kind: "set_team",
    label: "Set team",
    fields: [{ key: "team_id", label: "Team", type: "teams" }],
    initial: { team_id: "" },
  },
  {
    kind: "set_priority",
    label: "Set priority",
    fields: [
      { key: "priority", label: "Priority", type: "select", options: PRIORITY_OPTS },
      { key: "keep_urgent", label: "Don't lower an urgent ticket", type: "bool" },
    ],
    initial: { priority: "high", keep_urgent: true },
  },
  {
    kind: "set_status",
    label: "Set status",
    fields: [{ key: "status", label: "Status", type: "select", options: STATUS_OPTS }],
    initial: { status: "open" },
  },
  {
    kind: "add_tag",
    label: "Add tag",
    fields: [{ key: "tag", label: "Tag", type: "text" }],
    initial: { tag: "" },
  },
];

/** Every condition rules and workflows know about. */
export const AUTOMATION_CONDITION_KINDS: KindSpec[] = [
  ...CONDITION_KINDS,
  ...NEW_CONDITION_KINDS,
  ...TIMER_CONDITION_KINDS,
];
/** Every action rules and workflows know about. */
export const AUTOMATION_ACTION_KINDS: KindSpec[] = [...RULE_ACTION_KINDS, ...NEW_ACTION_KINDS];

/**
 * Conditions for a trigger. A new ticket has no SLA state to check yet, so `sla_in` is left out.
 * `rule_ran` only makes sense on a time-passed rule.
 */
export function automationConditionKinds(event: string): KindSpec[] {
  return AUTOMATION_CONDITION_KINDS.filter(
    (k) =>
      !(event === "created" && k.kind === "sla_in") &&
      !(event !== "time_passed" && k.kind === "rule_ran"),
  );
}

/** Actions someone may pick. Calling a webhook is an Admin thing, so it is hidden from others. */
export function automationActionKinds(canCallWebhook: boolean): KindSpec[] {
  return canCallWebhook
    ? AUTOMATION_ACTION_KINDS
    : AUTOMATION_ACTION_KINDS.filter((k) => k.kind !== "call_webhook");
}

export const MACRO_STEP_KINDS: KindSpec[] = [
  {
    kind: "reply",
    label: "Send a reply",
    single: true,
    fields: [
      { key: "text", label: "Reply (placeholders like {{customer.first_name}})", type: "textarea" },
    ],
    initial: { text: "" },
  },
  {
    kind: "note",
    label: "Add a private note",
    single: true,
    fields: [{ key: "text", label: "Note", type: "textarea" }],
    initial: { text: "" },
  },
  {
    kind: "set_status",
    label: "Set status",
    fields: [{ key: "status", label: "Status", type: "select", options: STATUS_OPTS }],
    initial: { status: "resolved" },
  },
  {
    kind: "set_priority",
    label: "Set priority",
    fields: [{ key: "priority", label: "Priority", type: "select", options: PRIORITY_OPTS }],
    initial: { priority: "low" },
  },
  {
    kind: "set_team",
    label: "Move to team (re-routes)",
    fields: [{ key: "team_id", label: "Team", type: "teams" }],
    initial: { team_id: "" },
  },
  {
    kind: "add_tag",
    label: "Add tag",
    fields: [{ key: "tag", label: "Tag", type: "text" }],
    initial: { tag: "" },
  },
];

/** Keeps what the user typed (commas and spaces included); the list is parsed as they type. */
function WordsInput({
  label,
  value,
  onChange,
}: {
  label: string;
  value: unknown;
  onChange: (v: unknown) => void;
}) {
  const [text, setText] = useState(Array.isArray(value) ? value.join(", ") : "");
  return (
    <Input
      aria-label={label}
      value={text}
      placeholder="refund, chargeback"
      onChange={(e) => {
        setText(e.target.value);
        onChange(
          e.target.value
            .split(",")
            .map((w) => w.trim())
            .filter(Boolean),
        );
      }}
    />
  );
}

const checkbox = "size-4 accent-[var(--primary)]";

/** A select whose choices the server catalog may refine (it knows the exact allowed values). */
function CatalogSelect({
  spec,
  value,
  label,
  onChange,
}: {
  spec: Extract<FieldSpec, { type: "select" | "multi" }>;
  value: unknown;
  label: string;
  onChange: (v: unknown) => void;
}) {
  const allowed = useCatalogEnum(spec.catalog);
  const options = allowed
    ? allowed.map((v) => ({
        value: v,
        label:
          spec.options.find((o) => o.value === v)?.label ?? OP_LABEL[v] ?? v.replaceAll("_", " "),
      }))
    : spec.options;
  return (
    <Select
      aria-label={label}
      value={String(value ?? "")}
      options={options}
      onChange={(e) => onChange(e.target.value)}
    />
  );
}

/** What the rule being edited is, so the `rule_ran` picker can leave out rules that don't fit. */
export interface RuleScope {
  ruleId?: string;
  since?: TimerSince;
}

function TimerRulePicker({
  label,
  value,
  onChange,
  scope,
}: {
  label: string;
  value: unknown;
  onChange: (v: unknown) => void;
  scope?: RuleScope;
}) {
  const rules = useRules();
  const current = typeof value === "string" ? value : "";
  const fits = (rules.data ?? []).filter(
    (r) => r.event === "time_passed" && r.id !== scope?.ruleId && r.timer?.since === scope?.since,
  );
  // A rule picked earlier that no longer fits stays visible, so it can be seen and changed.
  const stale = current && !fits.some((r) => r.id === current);
  const options = [
    ...fits.map((r) => ({ value: r.id, label: r.name })),
    ...(stale
      ? [
          {
            value: current,
            label: `${rules.data?.find((r) => r.id === current)?.name ?? "A deleted rule"} (doesn't fit)`,
          },
        ]
      : []),
  ];
  return (
    <div className="space-y-1">
      <Select
        aria-label={label}
        placeholder="Choose a timer rule…"
        value={current}
        options={options}
        onChange={(e) => onChange(e.target.value)}
      />
      {!rules.isPending && fits.length === 0 && (
        <p className="text-xs text-muted-foreground">
          No other timer rule counts from the same moment yet.
        </p>
      )}
    </div>
  );
}

/** Checkboxes for picking several of `options`; the value is the list of picked values. */
function MultiChecks({
  id,
  label,
  options,
  value,
  onChange,
}: {
  id: string;
  label: string;
  options: { value: string; label: string }[];
  value: unknown;
  onChange: (v: unknown) => void;
}) {
  const current = Array.isArray(value) ? (value as string[]) : [];
  return (
    <div role="group" aria-labelledby={id} className="flex flex-wrap gap-x-4 gap-y-1.5">
      <span id={id} className="sr-only">
        {label}
      </span>
      {options.map((o) => (
        <label key={o.value} className="flex items-center gap-1.5 text-sm">
          <input
            type="checkbox"
            className={checkbox}
            checked={current.includes(o.value)}
            onChange={(e) =>
              onChange(
                e.target.checked ? [...current, o.value] : current.filter((v) => v !== o.value),
              )
            }
          />
          {o.label}
        </label>
      ))}
      {options.length === 0 && <span className="text-xs text-muted-foreground">None yet.</span>}
    </div>
  );
}

/** Shown as a whole percent, kept as a fraction: 80 in the box is 0.8 in the rule. */
function PercentInput({
  label,
  value,
  required,
  onChange,
}: {
  label: string;
  value: unknown;
  required?: boolean;
  onChange: (v: unknown) => void;
}) {
  const [text, setText] = useState(
    typeof value === "number" ? String(Math.round(value * 100)) : "",
  );
  return (
    <div className="flex items-center gap-2">
      <Input
        type="number"
        inputMode="numeric"
        min={0}
        max={100}
        aria-label={label}
        className="w-28"
        value={text}
        onChange={(e) => {
          const raw = e.target.value;
          setText(raw);
          const n = Number(raw);
          if (raw.trim() === "" || !Number.isFinite(n)) onChange(required ? 0 : undefined);
          else onChange(Math.min(100, Math.max(0, n)) / 100);
        }}
      />
      <span className="text-sm text-muted-foreground">%</span>
    </div>
  );
}

function FieldEditor({
  spec,
  item,
  patch,
  label,
  scope,
}: {
  spec: FieldSpec;
  item: Item;
  patch: (p: Record<string, unknown>) => void;
  label: string;
  scope?: RuleScope;
}) {
  const types = useTicketTypes();
  const teams = useTeams();
  const intents = useTriageIntents(spec.type === "intents");
  const id = useId();
  const value = item[spec.key];
  const onChange = (v: unknown) => patch({ [spec.key]: v });

  switch (spec.type) {
    case "text":
      return (
        <Input
          aria-label={label}
          value={String(value ?? "")}
          onChange={(e) => onChange(e.target.value)}
        />
      );
    case "textarea":
      return (
        <Textarea
          aria-label={label}
          rows={4}
          value={String(value ?? "")}
          onChange={(e) => onChange(e.target.value)}
        />
      );
    case "words":
      return <WordsInput label={label} value={value} onChange={onChange} />;
    case "bool":
      return (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            className={checkbox}
            checked={value === true}
            onChange={(e) => onChange(e.target.checked)}
          />
          {spec.label}
        </label>
      );
    case "select":
      return <CatalogSelect spec={spec} value={value} label={label} onChange={onChange} />;
    case "yesno":
      return (
        <YesNo
          label={label}
          value={value}
          yes={spec.yes}
          no={spec.no}
          onChange={(v) => onChange(v)}
        />
      );
    case "duration":
      return (
        <DurationInput
          label={label}
          minutes={value}
          min={spec.min}
          max={spec.max}
          onChange={(m) => onChange(m)}
        />
      );
    case "members":
      return <MemberSelect label={label} value={value} onChange={onChange} />;
    case "webhooks":
      return <WebhookSelect label={label} value={value} onChange={onChange} />;
    case "segments":
      return <SegmentsPicker label={label} value={value} onChange={onChange} />;
    case "rules":
      return <TimerRulePicker label={label} value={value} onChange={onChange} scope={scope} />;
    case "emailbody":
      return <EmailBodyField label={label} value={value} onChange={onChange} />;
    case "contactField":
      return <ContactFieldEditor item={item} patch={patch} />;
    case "multi":
      return (
        <MultiChecks
          id={id}
          label={label}
          options={spec.options}
          value={value}
          onChange={onChange}
        />
      );
    case "intents": {
      // Inactive intents stay listed while a rule still names them.
      const picked = Array.isArray(value) ? (value as string[]) : [];
      const options = (intents.data ?? [])
        .filter((i) => i.active || picked.includes(i.key))
        .map((i) => ({ value: i.key, label: i.label }));
      return options.length ? (
        <MultiChecks id={id} label={label} options={options} value={value} onChange={onChange} />
      ) : (
        <WordsInput label={label} value={value} onChange={onChange} />
      );
    }
    case "typesMulti":
      return (
        <MultiChecks
          id={id}
          label={label}
          options={(types.data ?? []).map((t) => ({ value: t.id, label: t.name }))}
          value={value}
          onChange={onChange}
        />
      );
    case "teamsMulti":
      return (
        <MultiChecks
          id={id}
          label={label}
          options={(teams.data ?? []).map((t) => ({ value: t.id, label: t.name }))}
          value={value}
          onChange={onChange}
        />
      );
    case "percent":
      return (
        <PercentInput
          label={spec.label}
          value={value}
          required={spec.required}
          onChange={onChange}
        />
      );
    case "types":
      return (
        <Select
          aria-label={label}
          placeholder="Choose a type…"
          value={String(value ?? "")}
          options={(types.data ?? []).map((t) => ({ value: t.id, label: t.name }))}
          onChange={(e) => onChange(e.target.value)}
        />
      );
    case "teams":
      return (
        <Select
          aria-label={label}
          placeholder="Choose a team…"
          value={String(value ?? "")}
          options={(teams.data ?? []).map((t) => ({ value: t.id, label: t.name }))}
          onChange={(e) => onChange(e.target.value)}
        />
      );
  }
}

export function ItemBuilder({
  title,
  addLabel,
  items,
  onChange,
  kinds,
  minItems = 0,
  maxItems,
  scope,
}: {
  title: string;
  addLabel: string;
  items: Item[];
  onChange: (items: Item[]) => void;
  kinds: KindSpec[];
  minItems?: number;
  maxItems?: number;
  /** Lets the `rule_ran` picker leave out rules that don't fit this one. */
  scope?: RuleScope;
}) {
  const used = new Set(items.map((i) => i.kind));
  const available = kinds.filter((k) => !(k.single && used.has(k.kind)));

  const patch = (i: number, p: Record<string, unknown>) =>
    onChange(items.map((it, n) => (n === i ? { ...it, ...p } : it)));

  return (
    <fieldset className="space-y-2">
      <legend className="mb-1.5 text-[13px] font-medium text-foreground-2">{title}</legend>
      {items.map((it, i) => {
        const spec = kinds.find((k) => k.kind === it.kind);
        return (
          <div key={i} className="space-y-2 rounded-lg border border-border p-3">
            <div className="flex items-center gap-2">
              <div className="min-w-0 flex-1">
                <Select
                  aria-label={`${title} ${i + 1} type`}
                  value={it.kind}
                  options={kinds
                    .filter((k) => k.kind === it.kind || !(k.single && used.has(k.kind)))
                    .map((k) => ({ value: k.kind, label: k.label }))}
                  onChange={(e) => {
                    const next = kinds.find((k) => k.kind === e.target.value);
                    if (next)
                      onChange(
                        items.map((x, n) => (n === i ? { kind: next.kind, ...next.initial } : x)),
                      );
                  }}
                />
              </div>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Remove ${title.toLowerCase()} ${i + 1}`}
                disabled={items.length <= minItems}
                onClick={() => onChange(items.filter((_, n) => n !== i))}
              >
                <Trash2 className="size-4" />
              </Button>
            </div>
            {spec?.fields.map((f) => (
              <FieldEditor
                key={f.key}
                spec={f}
                label={f.label}
                item={it}
                patch={(p) => patch(i, p)}
                scope={scope}
              />
            ))}
            {!spec && (
              <p className="text-xs text-muted-foreground">
                Unknown step “{it.kind}”. It is kept as is.
              </p>
            )}
          </div>
        );
      })}
      <Button
        size="sm"
        variant="outline"
        disabled={available.length === 0 || (maxItems !== undefined && items.length >= maxItems)}
        onClick={() => {
          const k = available[0];
          if (k) onChange([...items, { kind: k.kind, ...k.initial }]);
        }}
      >
        <Plus className="size-3.5" /> {addLabel}
      </Button>
    </fieldset>
  );
}

/** Names for the contact fields, so a `contact_field` condition can say which field. */
export type FieldNames = { key: string; label: string }[];

const labelOf = (opts: { value: string; label: string }[], v: unknown) =>
  opts.find((o) => o.value === v)?.label;

/** One-line summary of an item, for lists. */
export function summarize(it: Item, kinds: KindSpec[], contactFields?: FieldNames): string {
  const spec = kinds.find((k) => k.kind === it.kind);
  const label = spec?.label ?? it.kind;

  if (it.kind === "time_since") {
    const of = labelOf(TIME_OF_OPTS, it.of) ?? "the last reply";
    const op = labelOf(TIME_OP_OPTS, it.op) ?? "";
    const mins = typeof it.minutes === "number" && it.minutes > 0 ? formatMinutes(it.minutes) : "";
    return `Time since ${of} ${op} ${mins}`.replace(/\s+/g, " ").trim();
  }
  if (it.kind === "rule_ran") {
    return it.negate === true ? "Another timer rule has not run" : label;
  }
  if (it.kind === "last_reply_by") {
    const by = Array.isArray(it.by) ? it.by.map((x) => labelOf(REPLY_BY_OPTS, x) ?? String(x)) : [];
    return by.length ? `${label}: ${by.join(", ")}` : label;
  }
  if (it.kind === "ai_confidence") {
    const op = labelOf(CONFIDENCE_OP_OPTS, it.op) ?? "";
    const pct = typeof it.value === "number" ? `${Math.round(it.value * 100)}%` : "";
    return `Confidence in ${String(it.field ?? "the answer")} ${op} ${pct}`
      .replace(/\s+/g, " ")
      .trim();
  }
  if (it.kind === "contact_field") {
    const key = typeof it.key === "string" ? it.key : "";
    if (!key) return label;
    const name = contactFields?.find((f) => f.key === key)?.label ?? key;
    const op = OP_LABEL[String(it.op ?? "equals")] ?? String(it.op);
    const noValue = it.op === "is_set" || it.op === "is_not_set";
    const value = noValue || it.value == null || it.value === "" ? "" : String(it.value);
    return `${name} ${op} ${value}`.trim();
  }

  const bits = (spec?.fields ?? [])
    .filter((f) =>
      ["text", "textarea", "words", "multi", "select", "duration", "intents"].includes(f.type),
    )
    .map((f) => {
      const v = it[f.key];
      if (f.type === "duration") return typeof v === "number" && v > 0 ? formatMinutes(v) : "";
      const options = "options" in f ? f.options : [];
      if (Array.isArray(v)) return v.map((x) => labelOf(options, x) ?? String(x)).join(", ");
      return typeof v === "string" ? (labelOf(options, v) ?? v) : "";
    })
    .filter(Boolean);
  const not = it.negate === true && TRIAGE_CONDITION_KINDS.some((k) => k.kind === it.kind);
  if (it.kind === "ai_escalation" && Array.isArray(it.reasons) && it.reasons.length === 0) {
    return `${label}: any`;
  }
  const head = not ? `${label} (not)` : label;
  return bits.length ? `${head}: ${bits.join(", ")}` : head;
}
