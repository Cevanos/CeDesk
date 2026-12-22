/** AI Triage (refDoc/CEDESK_FRONTEND_AI_TRIAGE.md). Fields are tolerant: the API may add more. */

export type TriageMode = "off" | "observe" | "suggest" | "automatic";

export const TRIAGE_CAPABILITIES = [
  "intent",
  "category",
  "urgency",
  "sentiment",
  "emotion",
  "team",
  "tags",
  "type",
  "language",
  "summary",
  "entities",
  "history_signals",
  "no_reply_needed",
  // Phase 2 ("Also look for")
  "fields",
  "escalation",
  "spam",
  "missing_info",
  "complexity",
  "required_skills",
  "sensitive",
  // Phase 3 ("Next steps")
  "next_action",
  "macro_suggestions",
  "article_suggestions",
  "ai_resolvable",
] as const;
export type TriageCapability = (typeof TRIAGE_CAPABILITIES)[number];

export const TRIAGE_CHANNELS = ["email", "web", "portal", "api", "chat", "phone"] as const;
export type TriageChannel = (typeof TRIAGE_CHANNELS)[number];

export const TRIAGE_EMOTIONS = [
  "frustrated",
  "angry",
  "anxious",
  "confused",
  "disappointed",
  "sad",
  "happy",
  "grateful",
  "calm",
] as const;
export type TriageEmotion = (typeof TRIAGE_EMOTIONS)[number];

export const TRIAGE_URGENCIES = ["low", "medium", "high", "urgent"] as const;
export type TriageUrgency = (typeof TRIAGE_URGENCIES)[number];

export const TRIAGE_SENTIMENTS = ["negative", "neutral", "positive"] as const;
export type TriageSentiment = (typeof TRIAGE_SENTIMENTS)[number];

/** AI state of the workspace as the triage settings report it. */
export type TriageAiState = "ok" | "not_connected" | "key_unreadable" | "off" | (string & {});

/** Capabilities that arrived with Phase 2: shown as the "Also look for" group. */
export const TRIAGE_PHASE2_CAPABILITIES: readonly TriageCapability[] = [
  "fields",
  "escalation",
  "spam",
  "missing_info",
  "complexity",
  "required_skills",
  "sensitive",
];

/** Capabilities that arrived with Phase 3: shown as the "Next steps" group. */
export const TRIAGE_PHASE3_CAPABILITIES: readonly TriageCapability[] = [
  "next_action",
  "macro_suggestions",
  "article_suggestions",
  "ai_resolvable",
];

export const ESCALATION_REASONS = [
  "legal",
  "churn",
  "chargeback",
  "safety",
  "press",
  "repeated_failure",
  "abuse",
] as const;
export type EscalationReason = (typeof ESCALATION_REASONS)[number];

export type SpamState = "none" | "suspected" | "confirmed" | "cleared";
export type SpamKind = "marketing" | "phishing" | "abuse" | "irrelevant";
export type Complexity = "simple" | "standard" | "complex";
export type SlaRisk = "low" | "medium" | "high";
export type SensitiveKind = "password" | "government_id" | "bank_account" | "health" | "other";

export interface TriageSettings {
  mode: TriageMode;
  capabilities: TriageCapability[];
  thresholds: Partial<Record<TriageCapability, number>>;
  channels: TriageChannel[];
  send_history: boolean;
  store_summary: boolean;
  retention_days: number;
  debounce_seconds: number;
  max_runs_per_ticket_day: number;
  retriage_on_reply: boolean;
  rules_in_suggest: boolean;
  observe_visible_to_agents: boolean;
  /** Phase 2 */
  retriage_on_reopen?: boolean;
  escalation_notify?: boolean;
  escalation_keywords?: Record<string, string[]>;
  language_skills?: Record<string, string>;
  auto_translate?: boolean;
  learn_from_corrections?: boolean;
  /** Phase 3 (both off until an Admin turns them on). */
  similar_index?: boolean;
  agent_suggestions?: boolean;
}

/** What AI Triage runs on (own-key Phase 2). Older servers omit it: treat as `cevanos`. */
export type TriageEngine = "cevanos" | "own_key";

/** GET and PUT /ai/triage/settings. */
export interface TriageSettingsResponse {
  settings: TriageSettings;
  automatic_allowed: boolean;
  /** With `engine: own_key`, this is the key's state (`daily_cap` = the key's daily limit). */
  ai_state: TriageAiState;
  engine?: TriageEngine;
  updated_at: string | null;
}

/** PUT body: only the keys that changed. */
export type TriageSettingsPatch = Partial<TriageSettings>;

export interface TriageStats {
  runs: number | null;
  applied: number | null;
  stored_only: number | null;
  stale: number | null;
  invalid: number | null;
  failed: number | null;
  skipped_credits: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  credits: number | null;
  created_to_stored_p50_s: number | null;
  created_to_stored_p95_s: number | null;
}

export interface TriageIntent {
  id: string;
  key: string;
  label: string;
  description: string;
  category: string | null;
  team_id: string | null;
  active: boolean;
  position: number;
  /** Phase 2: what this kind of request needs (`order_id`...). */
  required_info?: string[];
  created_at: string;
  updated_at: string;
}

export interface TriageIntentInput {
  key: string;
  label: string;
  description?: string;
  category?: string | null;
  active?: boolean;
  position?: number;
  required_info?: string[];
}

export type TriageState = "none" | "pending" | "done" | "failed" | "held";

export type TriageRunStatus =
  | "applied"
  | "stored_only"
  | "stale"
  | "invalid"
  | "failed"
  | "failed_apply"
  | "skipped_credits"
  | "skipped_cap"
  | "skipped_gone";

export interface TriageTag {
  value: string;
  confidence: number;
  reason?: string | null;
}
export interface TriageEntity {
  kind: string;
  value: string;
  confidence: number;
}

export interface TriageMissingInfo {
  item: string;
  why?: string | null;
  confidence?: number | null;
  /** `rule`: "usual for this request"; `ai`: show `why`. */
  source: "rule" | "ai" | (string & {});
}

export interface TriageSensitive {
  kind: SensitiveKind | (string & {});
  message_id: string;
  confidence?: number | null;
  /** Only `pattern` finds can be removed: CeDesk knows where the words are. */
  source: "pattern" | "ai" | (string & {});
}

export interface TriageRun {
  id: string;
  seq: number;
  trigger: "created" | "reply" | "reopen" | "manual";
  status: TriageRunStatus;
  mode: TriageMode;
  intent?: string | null;
  category?: string | null;
  urgency?: TriageUrgency | null;
  sentiment?: TriageSentiment | null;
  emotion?: TriageEmotion | null;
  emotion_intensity?: number | null;
  language?: string | null;
  type_id?: string | null;
  suggested_team_id?: string | null;
  tags?: TriageTag[];
  summary?: string | null;
  entities?: TriageEntity[];
  no_reply_needed?: boolean | null;
  no_reply_kind?: "thanks" | "acknowledgement" | "auto_reply" | "closing" | "other" | null;
  /** Phase 2. Each is null/absent when there is nothing. */
  fields?: Record<string, { value: unknown; confidence?: number; evidence?: string[] }> | null;
  escalation?: { reasons: string[]; confidence?: number; evidence?: string[] } | null;
  spam?: { kind: SpamKind | (string & {}); confidence?: number; reason?: string | null } | null;
  missing_info?: TriageMissingInfo[] | null;
  complexity?: Complexity | null;
  required_skills?: { value: string; confidence?: number }[] | null;
  sensitive?: TriageSensitive[] | null;
  examples_used?: number | null;
  history_signals?: { repeat_issue?: boolean | null; confidence?: number | null } | null;
  confidences?: Record<string, number>;
  reasons?: Record<string, string>;
  evidence?: Record<string, string[]>;
  /** Fields whose answer failed a check: never show them. */
  dropped?: string[];
  changed?: string[];
  applied?: {
    data?: string[];
    /** Fields that kept their value because a person or a rule had set it. */
    /** Ticket column name -> why it was kept (`{ ai_urgency: "set by a person" }`). */
    kept?: Record<string, string>;
    rules?: unknown;
    proposals?: unknown;
  } | null;
  credits?: number | null;
  latency_ms?: number | null;
  error?: string | null;
  created_at: string;
}

export type TriageProposalState =
  | "suggested"
  | "awaiting_approval"
  | "executing"
  | "done"
  | "rejected"
  | "undone"
  | "failed"
  | "expired";

export interface TriageProposal {
  id: string;
  kind: string;
  state: TriageProposalState;
  autonomy?: string | null;
  confidence?: number | null;
  reason?: string | null;
  proposed?: { changes?: Record<string, unknown> } | null;
  before?: Record<string, unknown> | null;
  after?: Record<string, unknown> | null;
  created_at: string;
}

export type TriageFeedbackField =
  | "intent"
  | "category"
  | "urgency"
  | "sentiment"
  | "emotion"
  | "language"
  | "priority"
  | "type"
  | "team"
  | "tags"
  | "summary"
  | "entities"
  | "no_reply_needed";

/** What the request body sends. */
export type TriageVerdict = "accept" | "reject" | "correct";

/** What saved feedback carries: the past tense of `TriageVerdict`. */
export type TriageSavedVerdict = "accepted" | "rejected" | "corrected";

/** Saved feedback on GET /tickets/{id}/triage, newest first. */
export interface TriageFeedback {
  id?: string;
  field: TriageFeedbackField;
  verdict: TriageSavedVerdict;
  /** The run this feedback is about. */
  run_id: string;
  /** With `corrected`: the person's value, as the raw value (key, id, "true"/"false"). */
  correct_value?: string | null;
  value?: unknown;
  note?: string | null;
  action_id?: string | null;
  created_at?: string;
}

export interface TriageFeedbackInput {
  field: TriageFeedbackField;
  verdict: TriageVerdict;
  value?: unknown;
  note?: string;
  action_id?: string | null;
}

export interface SetByEntry {
  src: "ai" | "person" | "rule" | (string & {});
  at?: string;
  by?: string | null;
}

export interface TicketTriage {
  state: TriageState;
  mode: TriageMode;
  /** False: Observe mode and this person may not see it. Hide the card. */
  visible: boolean;
  feature: string;
  latest: TriageRun | null;
  runs: TriageRun[];
  proposals: TriageProposal[];
  feedback: TriageFeedback[];
  set_by: Record<string, SetByEntry>;
  /** Phase 3. Always there once the server ships it; older servers omit it. */
  assist?: TriageAssist;
}

/** GET /ai/triage/accuracy */
export interface TriageAccuracyRow {
  field: string;
  accepted: number;
  rejected: number;
  corrected: number;
  edited_after: number;
  accuracy: number | null;
}
export interface TriageAccuracy {
  days: number;
  runs_applied: number;
  fields: TriageAccuracyRow[];
}

/** POST /ai/triage/undo-bulk */
export interface BulkUndoInput {
  since: string;
  until: string;
  kinds?: string[];
  team_id?: string | null;
  confirm?: boolean;
}
export interface BulkUndoResult {
  found: { action_id: string; kind: string; ticket_id: string; number?: number; at: string }[];
  undone: string[];
  skipped: { action_id: string; reason: string }[];
  confirmed: boolean;
}

/* ---------- Phase 3 (refDoc/CEDESK_FRONTEND_AI_TRIAGE_PHASE3.md) ---------- */

export type NextActionKind = "ask_info" | "apply_macro" | "reply" | "escalate" | "wait" | "resolve";

export interface NextAction {
  kind: NextActionKind | (string & {});
  /** Only when `kind` is `apply_macro`. */
  macro_id?: string;
  macro_name?: string;
  steps?: string[];
  reason?: string | null;
  confidence?: number | null;
}

export interface SuggestedMacro {
  macro_id: string;
  name: string;
  /** `history`: people ran it for this kind of ticket. `ai`: Cevanos picked it. */
  source: "history" | "ai" | "both" | (string & {});
  uses?: number | null;
  reason?: string | null;
  confidence?: number | null;
}

export interface SuggestedArticle {
  article_id: string;
  title: string;
  slug: string;
  confidence?: number | null;
}

export type ResolveBlocker =
  | "needs_account_change"
  | "needs_refund"
  | "needs_investigation"
  | "needs_human_judgement"
  | "missing_info"
  | "policy_exception"
  | "upset_customer"
  | "other";

export interface AiResolvable {
  value: boolean;
  confidence?: number | null;
  blockers?: (ResolveBlocker | (string & {}))[];
  eligible: boolean;
}

/** `assist` on GET /tickets/{id}/triage. Always present; its parts are empty or null. */
export interface TriageAssist {
  next_action: NextAction | null;
  macros: SuggestedMacro[];
  articles: SuggestedArticle[];
  ai_resolvable: AiResolvable | null;
}

export interface SimilarTicket {
  ticket_id: string;
  number: number;
  subject: string;
  status: string;
  resolved_at?: string | null;
  /** Null for `fallback`. */
  score: number | null;
}
export interface SimilarTickets {
  source: "index" | "fallback" | "none";
  tickets: SimilarTicket[];
}

export interface AgentSuggestion {
  member_id: string;
  name: string;
  score: number;
  reasons: string[];
}
export interface AgentSuggestions {
  enabled: boolean;
  recommended: AgentSuggestion[];
}

export interface RuleSuggestion {
  id: string;
  intent: string;
  field: "team" | "priority" | "type" | (string & {});
  value: string;
  label: string;
  share: number;
  tickets: number;
  mined_at: string;
  rule: {
    name: string;
    event: string;
    conditions: Record<string, unknown>[];
    actions: Record<string, unknown>[];
  };
}

export type BackfillState = "running" | "stopped" | "done" | "failed" | (string & {});

export interface BackfillRange {
  start: string;
  end: string;
  include_imported: boolean;
}
export interface BackfillEstimate {
  tickets: number;
  /** `own_key`: show tokens and days, not credits. Older servers omit it. */
  engine?: TriageEngine;
  /** Null: no live runs to learn from yet (always null on an own key). */
  credits: number | null;
  per_ticket?: number | null;
  /** Own key: estimated from the key's last 30 days; null until the key has made a call. */
  tokens?: number | null;
  tokens_per_ticket?: number | null;
  /** Own key: days needed at most 80% of the key's daily limit. */
  days?: number | null;
  basis_runs?: number;
  hours?: number | null;
  is_estimate: boolean;
  too_many: boolean;
}
export interface Backfill extends BackfillRange {
  id: string;
  state: BackfillState;
  total: number;
  queued: number;
  runs: number;
  stored: number;
  estimate_credits?: number | null;
  estimate_basis?: number | null;
  engine?: TriageEngine;
  estimate_tokens?: number | null;
  created_at: string;
  finished_at: string | null;
}

/* ---------- Own AI key (refDoc/CEDESK_FRONTEND_AI_TRIAGE_OWN_KEY 1.md) ---------- */

export type AiProviderId = "bedrock" | "openai" | "google" | "anthropic" | (string & {});

/** One entry of GET /ai/triage/provider/models. */
export interface AiProviderModel {
  provider: AiProviderId;
  provider_name: string;
  id: string;
  name: string;
}

export interface AiKeyUsage {
  calls: number;
  failed: number;
  input_tokens: number;
  output_tokens: number;
}

/** GET / PUT /ai/triage/provider. Never carries the key itself. */
export interface AiProviderConfig {
  configured: boolean;
  /** False: the server's secret changed and the saved key can't be opened. */
  readable: boolean;
  provider: AiProviderId | null;
  provider_name: string | null;
  model: string | null;
  /** Null when the saved model is no longer offered. */
  model_name: string | null;
  region: string | null;
  key_hint: string | null;
  daily_limit: number;
  tested_at: string | null;
  /** Null: not tested since the last change. */
  test_ok: boolean | null;
  test_message: string | null;
  updated_by_name: string | null;
  updated_at: string | null;
  cevanos_connected: boolean;
  in_use: "cevanos" | "own_key" | "none" | (string & {});
  usage_today?: AiKeyUsage | null;
  usage_30_days?: AiKeyUsage | null;
}

/** PUT body. Leave the key fields out to keep the saved key. */
export interface AiProviderInput {
  provider: AiProviderId;
  model: string;
  region?: string;
  api_key?: string;
  access_key_id?: string;
  secret_access_key?: string;
  daily_limit?: number;
}

export interface AiProviderTest {
  ok: boolean;
  message: string;
  tested_at: string;
}
