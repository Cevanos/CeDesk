import type {
  TriageCapability,
  TriageEmotion,
  TriageIntent,
  TriageMode,
  TriageProposal,
  TriageRunStatus,
  TriageSettings,
} from "@/lib/api/triage-types";
import type { Me } from "@/lib/api/types";

export const MODE_LABEL: Record<TriageMode, { label: string; hint: string }> = {
  off: { label: "Off", hint: "AI Triage does nothing." },
  observe: {
    label: "Observe",
    hint: "The AI runs and keeps its results. Only Admins see them, unless you let agents.",
  },
  suggest: {
    label: "Suggest",
    hint: "The AI fills in intent, urgency, emotion and more. Priority, team, type and tags wait for a person to approve.",
  },
  automatic: {
    label: "Automatic",
    hint: "Changes above the threshold are applied by themselves, with Undo.",
  },
};

export const CAPABILITY_LABEL: Record<TriageCapability, string> = {
  intent: "Intent",
  category: "Category",
  urgency: "Urgency",
  sentiment: "Sentiment",
  emotion: "Emotion",
  team: "Team",
  tags: "Tags",
  type: "Type",
  language: "Language",
  summary: "Summary",
  entities: "Entities (order id, invoice number…)",
  history_signals: "Repeat-issue signal",
  no_reply_needed: "No reply needed",
  fields: "Custom field values",
  escalation: "Escalation (legal, chargeback, safety…)",
  spam: "Spam and phishing",
  missing_info: "Missing information",
  complexity: "Complexity",
  required_skills: "Required skills",
  sensitive: "Sensitive data",
  next_action: "Next best action",
  macro_suggestions: "Suggested macros",
  article_suggestions: "Suggested help articles",
  ai_resolvable: "AI can resolve it",
};

export const ESCALATION_LABEL: Record<string, string> = {
  legal: "Legal threat",
  churn: "May leave",
  chargeback: "Chargeback",
  safety: "Safety",
  press: "Press / public",
  repeated_failure: "Repeated failure",
  abuse: "Abuse",
};
export const escalationLabel = (r: string) => ESCALATION_LABEL[r] ?? r;

export const SPAM_KIND_LABEL: Record<string, string> = {
  marketing: "Marketing",
  phishing: "Phishing",
  abuse: "Abusive",
  irrelevant: "Not a request",
};
export const spamKindLabel = (k: string | null | undefined) =>
  k ? (SPAM_KIND_LABEL[k] ?? k) : "Spam";

export const SENSITIVE_LABEL: Record<string, string> = {
  password: "Password",
  government_id: "ID number",
  bank_account: "Bank account",
  health: "Health details",
  other: "Personal data",
};
export const sensitiveLabel = (k: string) => SENSITIVE_LABEL[k] ?? k;

export const COMPLEXITY_LABEL: Record<string, string> = {
  simple: "Simple",
  standard: "Standard",
  complex: "Complex",
};

export const SLA_RISK_LABEL: Record<string, string> = {
  low: "Low",
  medium: "Medium",
  high: "High",
};

/** `order_id` → "Order id". */
export const humanizeKey = (k: string) => {
  const s = k.replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
};

export const TRIGGER_LABEL: Record<string, string> = {
  created: "Created",
  reply: "Reply",
  reopen: "Reopened",
  manual: "Manual",
};

/** Which people-facing parts of a ticket need attention (for the list and the card). */
export const isEscalated = (t: { escalated_at?: string | null }) => Boolean(t.escalated_at);

export const EMOTION_LABEL: Record<TriageEmotion, string> = {
  frustrated: "Frustrated",
  angry: "Angry",
  anxious: "Anxious",
  confused: "Confused",
  disappointed: "Disappointed",
  sad: "Sad",
  happy: "Happy",
  grateful: "Grateful",
  calm: "Calm",
};

export const emotionLabel = (e: string) => EMOTION_LABEL[e as TriageEmotion] ?? e;

/** Shown beside an emotion on a ticket row when it is at least this strong. */
export const EMOTION_CHIP_MIN = 0.6;

export const RUN_STATUS_LABEL: Record<TriageRunStatus, string> = {
  applied: "Used",
  stored_only: "Stored only",
  stale: "Out of date: a newer message arrived",
  invalid: "The answer failed the checks",
  failed: "The call failed",
  failed_apply: "Saving to the ticket failed",
  skipped_credits: "Skipped: no AI credits",
  skipped_cap: "Skipped: daily limit for this ticket",
  skipped_gone: "Skipped: ticket deleted or merged",
};

export const PROPOSAL_STATE_LABEL: Record<TriageProposal["state"], string> = {
  suggested: "Waiting for you",
  awaiting_approval: "Waiting for you",
  executing: "Applying…",
  done: "Applied",
  rejected: "Rejected",
  undone: "Undone",
  failed: "Failed",
  expired: "Expired",
};

/** 0.834 → "83%". */
export const percent = (v: number | null | undefined) =>
  typeof v === "number" && Number.isFinite(v) ? `${Math.round(v * 100)}%` : "—";

/** The intent's label for its key, or the key itself when the list doesn't have it. */
export function intentLabel(key: string, intents: TriageIntent[] | undefined): string {
  return intents?.find((i) => i.key === key)?.label ?? key;
}

/** Same rule the server applies to an intent key. */
export const INTENT_KEY = /^[a-z0-9_]{2,40}$/;

/** Triage is shown only when GET /me says the feature is available. */
export const triageAvailable = (me: Me | undefined) =>
  me?.ai_features?.triage?.state === "available";

export const THRESHOLD_MIN = 0.5;
export const THRESHOLD_MAX = 0.99;
/** The server never treats a ticket as "AI can resolve it" below this, whatever is saved. */
export const RESOLVABLE_MIN = 0.9;
export const thresholdMin = (capability: string) =>
  capability === "ai_resolvable" ? RESOLVABLE_MIN : THRESHOLD_MIN;

export const NEXT_ACTION_LABEL: Record<string, string> = {
  ask_info: "Ask the customer for information",
  apply_macro: "Run a macro",
  reply: "Reply",
  escalate: "Escalate",
  wait: "Wait for the customer",
  resolve: "Resolve",
};
export const nextActionLabel = (k: string) => NEXT_ACTION_LABEL[k] ?? humanizeKey(k);

export const BLOCKER_LABEL: Record<string, string> = {
  needs_account_change: "account change",
  needs_refund: "refund",
  needs_investigation: "investigation",
  needs_human_judgement: "a person's judgement",
  missing_info: "missing information",
  policy_exception: "policy exception",
  upset_customer: "upset customer",
  other: "other",
};
export const blockerLabel = (b: string) => BLOCKER_LABEL[b] ?? humanizeKey(b);

/** "Needs a person: refund, investigation". Empty when there is nothing to say. */
export const blockersText = (blockers: string[] | undefined) =>
  blockers?.length ? `Needs a person: ${blockers.map(blockerLabel).join(", ")}` : "";

/** Tooltip for a suggested macro chip. */
export function macroTip(m: { source: string; uses?: number | null; reason?: string | null }) {
  const history = `Used ${m.uses ?? "several"} times for this kind of ticket`;
  const ai = "Suggested by AI";
  const base = m.source === "history" ? history : m.source === "ai" ? ai : `${history}. ${ai}`;
  return m.reason && m.source !== "history" ? `${base}: ${m.reason}` : base;
}

/** Sentence for a suggested rule: "When AI Triage says Refund request, set team to Billing." */
export function ruleSuggestionText(
  s: { field: string; label: string; share: number; tickets: number },
  intent: string,
) {
  return {
    when: `When AI Triage says ${intent}, set ${s.field} to ${s.label}.`,
    evidence: `People did this on ${Math.round(s.share * 100)}% of ${s.tickets} tickets.`,
  };
}

/** The keys of `next` whose value differs from `base`, for a PUT that sends only changes. */
export function changedSettings(
  base: TriageSettings,
  next: TriageSettings,
): Partial<TriageSettings> {
  const out: Record<string, unknown> = {};
  for (const k of Object.keys(next) as (keyof TriageSettings)[]) {
    if (JSON.stringify(base[k]) !== JSON.stringify(next[k])) out[k] = next[k];
  }
  return out as Partial<TriageSettings>;
}

/* ---------- settings text helpers (Phase 2) ---------- */

/** `{legal: ["lawyer","court"]}` → "legal: lawyer, court" one line per reason. */
export function keywordsToText(k: Record<string, string[]> | undefined): string {
  return Object.entries(k ?? {})
    .map(([r, words]) => `${r}: ${words.join(", ")}`)
    .join("\n");
}

/** The reverse. Lines that don't start with a known reason are returned in `bad`. */
export function textToKeywords(
  text: string,
  reasons: readonly string[],
): { value: Record<string, string[]>; bad: string[] } {
  const value: Record<string, string[]> = {};
  const bad: string[] = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const i = line.indexOf(":");
    const reason = line.slice(0, i).trim();
    if (i < 0 || !reasons.includes(reason)) {
      bad.push(line.trim());
      continue;
    }
    const words = line
      .slice(i + 1)
      .split(",")
      .map((w) => w.trim())
      .filter(Boolean);
    if (words.length) value[reason] = [...(value[reason] ?? []), ...words];
  }
  return { value, bad };
}

/** `{de: "german"}` → "de = german, fr = french". */
export function skillsToText(m: Record<string, string> | undefined): string {
  return Object.entries(m ?? {})
    .map(([k, v]) => `${k} = ${v}`)
    .join(", ");
}

export function textToSkills(text: string): { value: Record<string, string>; bad: string[] } {
  const value: Record<string, string> = {};
  const bad: string[] = [];
  for (const part of text.split(",")) {
    if (!part.trim()) continue;
    const [k, v, ...rest] = part.split("=").map((x) => x.trim());
    if (!k || !v || rest.length) bad.push(part.trim());
    else value[k] = v;
  }
  return { value, bad };
}
